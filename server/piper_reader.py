import glob
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.environ.get("PIPER_BASE_DIR", "/home/yoga/piper")
MODEL_PATH = os.environ.get(
    "PIPER_MODEL_PATH",
    os.path.join(BASE_DIR, "voices", "pl_PL-jarvis_wg_glos-medium.onnx"),
)
PIPER_BIN = os.environ.get("PIPER_BIN", os.path.join(BASE_DIR, "piper", "piper"))
TEMP_DIR = os.environ.get("PIPER_TEMP_DIR", tempfile.gettempdir())

HOST = os.environ.get("PIPER_HOST", "127.0.0.1")
PORT = int(os.environ.get("PIPER_PORT", "5050"))

MAX_BODY_BYTES = int(os.environ.get("PIPER_MAX_BODY_BYTES", str(512 * 1024)))
MAX_TEXT_CHARS = int(os.environ.get("PIPER_MAX_TEXT_CHARS", "40000"))
MIN_CHUNK_CHARS = int(os.environ.get("PIPER_MIN_CHUNK_CHARS", "380"))
MAX_CHUNK_CHARS = int(os.environ.get("PIPER_MAX_CHUNK_CHARS", "480"))
MAX_CHUNKS_PER_REQUEST = int(os.environ.get("PIPER_MAX_CHUNKS_PER_REQUEST", "200"))
LOG_TEXT_PREVIEW = os.environ.get("PIPER_LOG_TEXT_PREVIEW", "0") == "1"
DEBUG_MODE = os.environ.get("PIPER_DEBUG", "0") == "1"

PIPER_TIMEOUT_SEC = int(os.environ.get("PIPER_TIMEOUT_SEC", "30"))
APLAY_TIMEOUT_SEC = int(os.environ.get("APLAY_TIMEOUT_SEC", "60"))

AUTH_TOKEN = os.environ.get("PIPER_AUTH_TOKEN", "").strip()

speech_queue: queue.Queue[str] = queue.Queue()
state_lock = threading.Lock()
active_processes: list[subprocess.Popen] = []
stop_requested = False


def dbg(msg: str) -> None:
    if DEBUG_MODE:
        print(f"[DEBUG] {msg}", flush=True)


def _register_process(proc: subprocess.Popen) -> None:
    with state_lock:
        active_processes.append(proc)
    dbg(f"Registered process PID={proc.pid} (active: {len(active_processes)})")


def _unregister_process(proc: subprocess.Popen) -> None:
    with state_lock:
        if proc in active_processes:
            active_processes.remove(proc)
    dbg(f"Unregistered process PID={proc.pid} (active: {len(active_processes)})")


def _kill_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        dbg(f"_kill_process: PID={proc.pid} already exited (rc={proc.returncode})")
        return
    try:
        dbg(f"_kill_process: sending kill() to PID={proc.pid}")
        proc.kill()
    except ProcessLookupError:
        dbg(f"_kill_process: ProcessLookupError for PID={proc.pid}")
    except Exception as exc:
        dbg(f"_kill_process: proc.kill() error for PID={proc.pid}: {exc}")


def cleanup_temp_wavs() -> None:
    if not os.path.isdir(TEMP_DIR):
        return
    pattern = os.path.join(TEMP_DIR, "piper_chunk_*.wav")
    for path in glob.glob(pattern):
        try:
            os.remove(path)
            dbg(f"Removed stale temporary file: {path}")
        except OSError as exc:
            dbg(f"Failed to remove {path}: {exc}")


def stop_speaking() -> None:
    global stop_requested

    with state_lock:
        stop_requested = True
        procs_to_kill = list(active_processes)
        active_processes.clear()

    removed_from_queue = 0
    while not speech_queue.empty():
        try:
            speech_queue.get_nowait()
            speech_queue.task_done()
            removed_from_queue += 1
        except queue.Empty:
            break

    for proc in procs_to_kill:
        _kill_process(proc)

    cleanup_temp_wavs()
    print(
        f"[INFO] Received STOP: cleared queue ({removed_from_queue}) and terminated processes ({len(procs_to_kill)}).",
        flush=True,
    )


def sanitize_text(raw_text: str) -> str:
    cleaned = "".join(ch for ch in raw_text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{2,}", "\n", cleaned)
    return cleaned.strip()


def _split_long_unit(unit: str, max_chars: int) -> list[str]:
    words = unit.split()
    if not words:
        return []

    parts: list[str] = []
    buf = ""

    for word in words:
        if len(word) > max_chars:
            if buf:
                parts.append(buf)
                buf = ""
            for i in range(0, len(word), max_chars):
                parts.append(word[i : i + max_chars])
            continue

        candidate = f"{buf} {word}".strip() if buf else word
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            if buf:
                parts.append(buf)
            buf = word

    if buf:
        parts.append(buf)

    return parts


def split_into_chunks(
    text: str,
    min_chunk_chars: int = MIN_CHUNK_CHARS,
    max_chunk_chars: int = MAX_CHUNK_CHARS,
    max_chunks: int = MAX_CHUNKS_PER_REQUEST,
) -> list[str]:
    effective_max = max(40, max_chunk_chars)
    effective_min = max(1, min(min_chunk_chars, effective_max))

    raw_units = re.split(r"\n+", text)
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

        combined = f"{current} {unit}"
        if len(combined) <= effective_max:
            current = combined
        else:
            chunks.append(current)
            if len(chunks) >= max_chunks:
                current = ""
                break
            current = unit

        if len(current) >= effective_min:
            chunks.append(current)
            current = ""

    if current and len(chunks) < max_chunks:
        chunks.append(current)

    dbg(f"split_into_chunks: input={len(text)} chars -> {len(chunks)} chunk(s)")
    return chunks


def _run_cancellable(
    cmd: list[str],
    input_bytes: bytes | None = None,
    timeout_sec: int = 30,
) -> bool:
    with state_lock:
        if stop_requested:
            dbg("_run_cancellable: aborted before start (stop_requested=True)")
            return False

    dbg(
        f"Starting Popen: bin={cmd[0]}, args={cmd[1:]}, "
        f"input_bytes={len(input_bytes) if input_bytes is not None else 0}, timeout={timeout_sec}s"
    )
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _register_process(proc)

    start_ts = time.monotonic()
    try:
        if input_bytes is not None:
            proc.communicate(input=input_bytes, timeout=timeout_sec)
        else:
            proc.communicate(timeout=timeout_sec)
        elapsed = time.monotonic() - start_ts
        dbg(f"communicate() finished for PID={proc.pid} in {elapsed:.2f}s, rc={proc.returncode}")
    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - start_ts
        print(
            f"[WARN] Timeout ({timeout_sec}s, elapsed {elapsed:.2f}s) for command: {cmd[0]} (PID={proc.pid})",
            flush=True,
        )
        _kill_process(proc)
        try:
            proc.communicate(timeout=2)
        except Exception as exc:
            dbg(f"Error reaping process after kill for PID={proc.pid}: {exc}")
        return False
    finally:
        _unregister_process(proc)

    with state_lock:
        if stop_requested:
            dbg(f"_run_cancellable: stop_requested=True after PID={proc.pid} finished")
            return False

    if proc.returncode != 0:
        print(f"[WARN] {cmd[0]} exited with code {proc.returncode}.", flush=True)
        return False

    return True


def speak_chunk(text_chunk: str) -> None:
    with state_lock:
        if stop_requested:
            dbg("speak_chunk: skipped (stop_requested=True)")
            return

    os.makedirs(TEMP_DIR, exist_ok=True)
    tmp_file = tempfile.NamedTemporaryFile(
        prefix="piper_chunk_",
        suffix=".wav",
        dir=TEMP_DIR,
        delete=False,
    )
    wav_path = tmp_file.name
    tmp_file.close()
    dbg(f"Created temporary file: {wav_path}")

    try:
        piper_cmd = [PIPER_BIN, "--model", MODEL_PATH, "--output_file", wav_path]
        payload = text_chunk.encode("utf-8") + b"\n"
        dbg(f"Invoking Piper for chunk ({len(text_chunk)} chars) -> {wav_path}")
        ok = _run_cancellable(piper_cmd, input_bytes=payload, timeout_sec=PIPER_TIMEOUT_SEC)
        if not ok:
            dbg(f"Piper failed (ok=False) for {wav_path}")
            return

        with state_lock:
            if stop_requested:
                dbg("speak_chunk: aborted after synthesis (stop_requested=True)")
                return

        wav_size = os.path.getsize(wav_path) if os.path.isfile(wav_path) else -1
        dbg(f"File size of {wav_path}: {wav_size} B")
        if wav_size > 44:
            dbg(f"Invoking aplay for {wav_path}")
            _run_cancellable(["aplay", "-q", wav_path], timeout_sec=APLAY_TIMEOUT_SEC)
        else:
            print(f"[WARN] WAV file is empty or too small ({wav_size} B): {wav_path}", flush=True)
    finally:
        try:
            if os.path.exists(wav_path):
                os.remove(wav_path)
                dbg(f"Removed temporary file: {wav_path}")
        except OSError as exc:
            dbg(f"Failed to remove {wav_path}: {exc}")


def worker_loop() -> None:
    print("[INFO] TTS queue worker thread started.", flush=True)
    while True:
        chunk = speech_queue.get()
        try:
            with state_lock:
                is_stopped = stop_requested

            dbg(f"worker_loop dequeued chunk (len={len(chunk) if chunk else 0}, is_stopped={is_stopped})")
            if chunk and not is_stopped:
                if LOG_TEXT_PREVIEW:
                    print(f"[SPEAK] Chunk ({len(chunk)} chars): {chunk!r}", flush=True)
                else:
                    print(f"[SPEAK] Chunk ({len(chunk)} chars).", flush=True)
                speak_chunk(chunk)
        except Exception as exc:
            print(f"[ERROR] Chunk processing failed: {exc}", flush=True)
        finally:
            speech_queue.task_done()
            dbg("worker_loop completed task_done() for chunk")


class TTSRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        return

    def _is_authorized(self) -> bool:
        if not AUTH_TOKEN:
            return True
        return self.headers.get("X-TTS-Token", "") == AUTH_TOKEN

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if not self._is_authorized():
            self._send_json(401, {"status": "error", "message": "Unauthorized"})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"status": "error", "message": "Invalid Content-Length"})
            return

        if content_length < 0:
            self._send_json(400, {"status": "error", "message": "Negative Content-Length"})
            return

        if content_length > MAX_BODY_BYTES:
            self._send_json(413, {"status": "error", "message": "Payload too large"})
            return

        raw_body = (
            self.rfile.read(content_length).decode("utf-8", errors="replace")
            if content_length > 0
            else ""
        )

        path = self.path.split("?", 1)[0]
        dbg(f"Received POST {path} (Content-Length={content_length})")

        if path == "/stop":
            stop_speaking()
            self._send_json(200, {"status": "stopped"})
            return

        if path in ("/", "/speak"):
            text = ""
            if raw_body.strip():
                try:
                    data = json.loads(raw_body)
                    if isinstance(data, dict):
                        raw_val = data.get("text", "")
                        if not isinstance(raw_val, str):
                            self._send_json(400, {"status": "error", "message": "Field 'text' must be a string"})
                            return
                        text = raw_val
                    else:
                        self._send_json(400, {"status": "error", "message": "JSON body must be an object"})
                        return
                except json.JSONDecodeError:
                    self._send_json(400, {"status": "error", "message": "Invalid JSON"})
                    return

            cleaned = sanitize_text(text)
            if not cleaned:
                self._send_json(400, {"status": "error", "message": "Empty text"})
                return

            if len(cleaned) > MAX_TEXT_CHARS:
                self._send_json(
                    413,
                    {"status": "error", "message": f"Text exceeds limit of {MAX_TEXT_CHARS} characters"},
                )
                return

            chunks = split_into_chunks(cleaned)
            if not chunks:
                self._send_json(400, {"status": "error", "message": "No valid chunks"})
                return

            global stop_requested
            with state_lock:
                stop_requested = False
                for chunk in chunks:
                    speech_queue.put(chunk)
                q_size = speech_queue.qsize()

            print(
                f"[QUEUE] Added {len(chunks)} chunk(s) (~{MIN_CHUNK_CHARS}–{MAX_CHUNK_CHARS} chars, queue: {q_size}).",
                flush=True,
            )
            self._send_json(
                200,
                {"status": "queued", "chunks_added": len(chunks), "queue_size": q_size},
            )
            return

        self._send_json(404, {"status": "error", "message": "Not found"})


def validate_runtime_environment() -> None:
    if HOST not in ("127.0.0.1", "localhost", "::1"):
        print(f"[WARN] Server is listening on {HOST}. Binding to 127.0.0.1 is recommended.", flush=True)
    if not os.path.isfile(PIPER_BIN) or not os.access(PIPER_BIN, os.X_OK):
        raise FileNotFoundError(f"Missing executable Piper binary: {PIPER_BIN}")
    if not os.path.isfile(MODEL_PATH):
        raise FileNotFoundError(f"Missing ONNX model file: {MODEL_PATH}")
    dbg(f"Validation OK: PIPER_BIN={PIPER_BIN}, MODEL_PATH={MODEL_PATH}, TEMP_DIR={TEMP_DIR}")


def main() -> None:
    validate_runtime_environment()
    cleanup_temp_wavs()

    worker = threading.Thread(target=worker_loop, daemon=True)
    worker.start()

    server = ThreadingHTTPServer((HOST, PORT), TTSRequestHandler)
    server.daemon_threads = True
    print(f"[INFO] Piper TTS v0.0.1 listening on http://{HOST}:{PORT}", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[INFO] Shutting down server...", flush=True)
    finally:
        stop_speaking()
        server.server_close()


if __name__ == "__main__":
    main()
