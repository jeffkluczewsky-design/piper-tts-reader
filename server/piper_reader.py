import json
import os
import queue
import re
import signal
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DEFAULT_BASE_DIR = Path(
    os.environ.get("PIPER_BASE_DIR", "~/piper")
).expanduser()

PIPER_BIN = os.environ.get(
    "PIPER_BIN", str(DEFAULT_BASE_DIR / "piper" / "piper")
)
VOICES_DIR = Path(
    os.environ.get("PIPER_VOICES_DIR", str(DEFAULT_BASE_DIR / "voices"))
).expanduser()
TEMP_DIR = os.environ.get(
    "PIPER_TEMP_DIR", str(Path(tempfile.gettempdir()) / "piper_tts_buffer")
)

HOST = os.environ.get("PIPER_HOST", "127.0.0.1")
PORT = int(os.environ.get("PIPER_PORT", "5050"))
PIPER_TIMEOUT_SEC = float(os.environ.get("PIPER_TIMEOUT_SEC", "60"))
APLAY_TIMEOUT_SEC = float(os.environ.get("APLAY_TIMEOUT_SEC", "120"))

MIN_CHUNK_CHARS = int(os.environ.get("PIPER_MIN_CHUNK_CHARS", "380"))
MAX_CHUNK_CHARS = int(os.environ.get("PIPER_MAX_CHUNK_CHARS", "480"))
MAX_CHUNKS_PER_REQUEST = int(os.environ.get("PIPER_MAX_CHUNKS_PER_REQUEST", "400"))

text_queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
ready_audio_queue: queue.Queue[tuple[str, str, str] | None] = queue.Queue(maxsize=1)

state_lock = threading.Lock()
active_procs: set[subprocess.Popen] = set()
active_default_model: str | None = None
generation_id = 0
shutdown_event = threading.Event()


def discover_models(voices_dir: Path = VOICES_DIR) -> list[Path]:
    """Returns sorted .onnx voice models available in voices_dir."""
    if not voices_dir.is_dir():
        return []
    return sorted(
        p for p in voices_dir.iterdir()
        if p.is_file() and p.suffix == ".onnx"
    )


def _match_model_in_list(requested_model: str, models: list[Path]) -> Path | None:
    cleaned = requested_model.strip()
    if not cleaned:
        return None

    base_name = Path(cleaned).name
    candidates = {base_name}
    if not base_name.endswith(".onnx"):
        candidates.add(f"{base_name}.onnx")

    for model_path in models:
        if model_path.name in candidates:
            return model_path

    explicit = Path(cleaned).expanduser()
    if explicit.is_file() and explicit.suffix == ".onnx":
        return explicit

    return None


def resolve_model(
    requested_model: str | None = None,
    set_as_default: bool = False,
) -> str | None:
    global active_default_model

    models = discover_models(VOICES_DIR)

    with state_lock:
        if requested_model:
            matched = _match_model_in_list(requested_model, models)
            if not matched:
                return None
            resolved_str = str(matched)
            if set_as_default or active_default_model is None:
                active_default_model = resolved_str
            return resolved_str

        if active_default_model and os.path.isfile(active_default_model):
            return active_default_model

        env_model = os.environ.get("PIPER_MODEL_PATH", "").strip()
        if env_model and "REPLACE_ME" not in env_model:
            env_path = Path(env_model).expanduser()
            if env_path.is_file() and env_path.suffix == ".onnx":
                active_default_model = str(env_path)
                return active_default_model

        if models:
            active_default_model = str(models[0])
            return active_default_model

        return None


def get_models_payload() -> dict:
    models = discover_models(VOICES_DIR)
    current = resolve_model(requested_model=None, set_as_default=False)
    return {
        "voices_dir": str(VOICES_DIR),
        "count": len(models),
        "default_model": Path(current).name if current else None,
        "models": [
            {
                "id": p.stem,
                "filename": p.name,
                "path": str(p),
                "has_config": Path(f"{p}.json").is_file(),
                "is_default": (str(p) == current),
            }
            for p in models
        ],
    }


def _split_long_unit(unit: str, max_chars: int) -> list[str]:
    words = unit.split()
    if not words:
        return []

    parts: list[str] = []
    current = ""
    for word in words:
        if len(word) > max_chars:
            if current:
                parts.append(current)
                current = ""
            for i in range(0, len(word), max_chars):
                parts.append(word[i : i + max_chars])
            continue

        candidate = f"{current} {word}".strip() if current else word
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                parts.append(current)
            current = word

    if current:
        parts.append(current)
    return parts


def split_into_chunks(
    text: str,
    min_chunk_chars: int = MIN_CHUNK_CHARS,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
    max_chunks: int = MAX_CHUNKS_PER_REQUEST,
) -> list[str]:
    cleaned = text.strip()
    if not cleaned:
        return []

    effective_max = max(40, max_chunk_chars)
    effective_min = max(1, min(min_chunk_chars, effective_max))

    raw_units = re.split(r"(?<=[.!?;:…])\s+|\n+", cleaned)
    atomic_units: list[str] = []

    for raw in raw_units:
        unit = raw.strip()
        if not unit:
            continue
        if len(unit) > effective_max:
            atomic_units.extend(_split_long_unit(unit, effective_max))
        else:
            atomic_units.append(unit)

    chunks: list[str] = []
    current = ""

    for unit in atomic_units:
        if len(chunks) >= max_chunks:
            break

        if not current:
            current = unit
            continue

        candidate = f"{current} {unit}"
        if len(candidate) <= effective_max:
            current = candidate
        else:
            if len(current) >= effective_min or len(unit) > effective_max:
                chunks.append(current)
                current = unit
            else:
                chunks.append(current)
                current = unit

    if current and len(chunks) < max_chunks:
        chunks.append(current)

    return chunks


def _cleanup_file(path: str | None) -> None:
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _register_proc(proc: subprocess.Popen) -> None:
    with state_lock:
        active_procs.add(proc)


def _unregister_proc(proc: subprocess.Popen) -> None:
    with state_lock:
        active_procs.discard(proc)


def _terminate_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.terminate()
        except Exception:
            return

    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _run_cancellable(
    cmd: list[str],
    expected_gen: int,
    input_bytes: bytes | None = None,
    timeout_sec: float = 60.0,
) -> bool:
    with state_lock:
        if generation_id != expected_gen or shutdown_event.is_set():
            return False

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    _register_proc(proc)

    try:
        _, stderr_data = proc.communicate(input=input_bytes, timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        print(f"[WARN] Timeout ({timeout_sec}s) for command: {cmd[0]}", flush=True)
        _terminate_process(proc)
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        return False
    finally:
        _unregister_proc(proc)

    with state_lock:
        if generation_id != expected_gen or shutdown_event.is_set():
            return False

    if proc.returncode != 0:
        err_msg = (stderr_data or b"").decode("utf-8", errors="replace").strip()
        print(f"[WARN] {cmd[0]} exited with code {proc.returncode}. stderr: {err_msg[:300]}", flush=True)
        return False

    return True


def _synthesize_to_wav(text_chunk: str, model_path: str, expected_gen: int) -> str | None:
    os.makedirs(TEMP_DIR, exist_ok=True)
    tmp_file = tempfile.NamedTemporaryFile(
        prefix="piper_buf_",
        suffix=".wav",
        dir=TEMP_DIR,
        delete=False,
    )
    wav_path = tmp_file.name
    tmp_file.close()

    piper_cmd = [PIPER_BIN, "--model", model_path, "--output_file", wav_path]
    ok = _run_cancellable(
        piper_cmd,
        expected_gen=expected_gen,
        input_bytes=(text_chunk.encode("utf-8") + b"\n"),
        timeout_sec=PIPER_TIMEOUT_SEC,
    )
    if not ok:
        _cleanup_file(wav_path)
        return None

    wav_size = os.path.getsize(wav_path) if os.path.isfile(wav_path) else 0
    if wav_size <= 44:
        print(f"[WARN] Synthesized WAV is empty or invalid ({wav_size} B): {wav_path}", flush=True)
        _cleanup_file(wav_path)
        return None

    return wav_path


def synthesis_worker() -> None:
    print("[INFO] Synthesis worker thread started.", flush=True)
    while not shutdown_event.is_set():
        item = text_queue.get()
        try:
            if item is None:
                while True:
                    try:
                        ready_audio_queue.put(None, timeout=0.2)
                        break
                    except queue.Full:
                        if shutdown_event.is_set():
                            break
                return

            chunk_text, chunk_model = item
            with state_lock:
                current_gen = generation_id

            wav_path = _synthesize_to_wav(chunk_text, chunk_model, current_gen)
            if not wav_path:
                continue

            while not shutdown_event.is_set():
                with state_lock:
                    if generation_id != current_gen:
                        _cleanup_file(wav_path)
                        wav_path = None
                        break
                try:
                    ready_audio_queue.put((wav_path, chunk_text, chunk_model), timeout=0.2)
                    break
                except queue.Full:
                    continue

            if wav_path:
                with state_lock:
                    if generation_id != current_gen:
                        _cleanup_file(wav_path)
        finally:
            text_queue.task_done()


def playback_worker() -> None:
    print("[INFO] Playback worker thread started.", flush=True)
    while not shutdown_event.is_set():
        item = ready_audio_queue.get()
        try:
            if item is None:
                return

            wav_path, _text, _model = item
            with state_lock:
                current_gen = generation_id

            try:
                _run_cancellable(
                    ["aplay", "-q", wav_path],
                    expected_gen=current_gen,
                    timeout_sec=APLAY_TIMEOUT_SEC,
                )
            finally:
                _cleanup_file(wav_path)
        finally:
            ready_audio_queue.task_done()


def stop_playback() -> None:
    global generation_id

    with state_lock:
        generation_id += 1
        procs_snapshot = list(active_procs)

    while True:
        try:
            text_queue.get_nowait()
            text_queue.task_done()
        except queue.Empty:
            break

    while True:
        try:
            buffered = ready_audio_queue.get_nowait()
            if buffered is not None:
                wav_path, _text, _model = buffered
                _cleanup_file(wav_path)
            ready_audio_queue.task_done()
        except queue.Empty:
            break

    for proc in procs_snapshot:
        _terminate_process(proc)


class TTSRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        print(f"[HTTP] {self.address_string()} - {format % args}", flush=True)

    def _send_json(self, status_code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        parsed_url = urlparse(self.path)
        query_params = parse_qs(parsed_url.query)
        query_model = query_params.get("model", [None])[0]

        if parsed_url.path in ("/speak", "/"):
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)

            try:
                data = json.loads(body.decode("utf-8"))
                if not isinstance(data, dict):
                    self._send_json(400, {"error": "JSON body must be an object"})
                    return

                text = data.get("text", "")
                if not isinstance(text, str) or not text.strip():
                    self._send_json(400, {"error": "Missing or empty 'text' field"})
                    return

                body_model = data.get("model")
                explicit_model = query_model or (body_model if isinstance(body_model, str) and body_model.strip() else None)
                set_as_default = bool(data.get("set_default", False) or explicit_model)

                resolved_model = resolve_model(
                    requested_model=explicit_model,
                    set_as_default=set_as_default,
                )
                if not resolved_model:
                    self._send_json(400, {
                        "error": "Model not found or no .onnx models available in voices directory",
                        "voices_dir": str(VOICES_DIR),
                    })
                    return

                chunks = split_into_chunks(text.strip())
                for chunk in chunks:
                    text_queue.put((chunk, resolved_model))

                self._send_json(200, {
                    "status": "queued",
                    "chunks": len(chunks),
                    "model": Path(resolved_model).name,
                })
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})

        elif parsed_url.path == "/stop":
            stop_playback()
            self._send_json(200, {"status": "stopped"})

        else:
            self._send_json(404, {"error": "Not found"})

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        if parsed_url.path == "/stop":
            stop_playback()
            self._send_json(200, {"status": "stopped"})
        elif parsed_url.path == "/models":
            self._send_json(200, get_models_payload())
        elif parsed_url.path == "/health":
            current = resolve_model(requested_model=None, set_as_default=False)
            self._send_json(200, {
                "status": "ok",
                "model": current,
                "buffered_ahead": ready_audio_queue.qsize(),
                "pending_text": text_queue.qsize(),
            })
        else:
            self._send_json(404, {"error": "Not found"})


def run_server(host: str = HOST, port: int = PORT) -> None:
    synth_thread = threading.Thread(target=synthesis_worker, daemon=True)
    play_thread = threading.Thread(target=playback_worker, daemon=True)
    synth_thread.start()
    play_thread.start()

    httpd = HTTPServer((host, port), TTSRequestHandler)
    print(f"[INFO] Piper TTS server listening on http://{host}:{port} (voices: {VOICES_DIR})", flush=True)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[INFO] Shutting down server...", flush=True)
    finally:
        shutdown_event.set()
        stop_playback()
        httpd.server_close()


if __name__ == "__main__":
    run_server()
