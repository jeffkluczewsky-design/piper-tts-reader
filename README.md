# Piper Local TTS Server & Browser Extension (v2)

A fast, lightweight, 100% local text-to-speech setup powered by [Piper](https://github.com/rhasspy/piper) and Python's standard library, paired with a Manifest V3 extension for Vivaldi, Google Chrome, Brave, Edge, and other Chromium-based browsers.

Select text on a webpage, press **Alt+R** (or right-click and choose **Read**), and listen. Text is sent to the Piper server running on your own machine; no cloud service is used.

## Features

- **Fast start and smooth playback:** Text is split at sentence and newline boundaries into approximately 380–480 character chunks. The next chunk is synthesized while the current chunk is playing.
- **Immediate interruption:** **Stop** clears queued text and buffered audio, removes temporary WAV files, and terminates active Piper and `aplay` processes.
- **Automatic voice discovery:** `.onnx` models in `~/piper/voices/` are discovered automatically. The first available model is selected by default; when multiple models are installed, the context menu offers a **Read with model** submenu.
- **Zero external Python dependencies:** The server uses only Python's standard library.

## 1. System prerequisites and audio check

On Debian, Ubuntu, Mint, or Pop!_OS:

```bash
sudo apt update
sudo apt install -y python3 curl tar alsa-utils
```

Fedora: `sudo dnf install -y python3 curl tar alsa-utils`. Arch: `sudo pacman -S python curl tar alsa-utils`.

Check that ALSA playback is available:

```bash
which aplay
aplay -l
speaker-test -t wav -c 2 -l 1
```

## 2. Install Piper and the server

Create the installation directories and copy the server script from this repository:

```bash
mkdir -p ~/piper/voices
cp server/piper_reader.py ~/piper/piper_reader.py
cd ~/piper
```

Download the latest Linux release archive from the [official Piper releases page](https://github.com/rhasspy/piper/releases) and extract it into `~/piper`. For Linux x86_64, for example:

```bash
cd ~/piper
curl -L -o piper_linux_x86_64.tar.gz \
  https://github.com/rhasspy/piper/releases/latest/download/piper_linux_x86_64.tar.gz
tar -xzf piper_linux_x86_64.tar.gz
rm piper_linux_x86_64.tar.gz
```

For ARM64 / Raspberry Pi, use `piper_linux_aarch64.tar.gz` instead. Verify the executable:

```bash
~/piper/piper/piper --version
```

## 3. Install at least one voice model

Voice models are not included in this repository. Each Piper voice requires a model file (`.onnx`) and its matching configuration file (`.onnx.json`). Browse the [Piper voice repository](https://huggingface.co/rhasspy/piper-voices/tree/main) or [voice samples](https://rhasspy.github.io/piper-samples/).

Choose a voice and replace `<LANG_PATH>/<VOICE_FILENAME>` below with its path and filename from the voice repository (for example, `en/en_US/lessac/medium/en_US-lessac-medium`):

```bash
cd ~/piper/voices
curl -L -O "https://huggingface.co/rhasspy/piper-voices/resolve/main/<LANG_PATH>/<VOICE_FILENAME>.onnx"
curl -L -O "https://huggingface.co/rhasspy/piper-voices/resolve/main/<LANG_PATH>/<VOICE_FILENAME>.onnx.json"
```

Test synthesis and playback directly:

```bash
echo "Hello! Local Piper text to speech is working properly." | \
  ~/piper/piper/piper \
  --model ~/piper/voices/<YOUR_DOWNLOADED_MODEL.onnx> \
  --output_file /tmp/piper_test.wav && \
  aplay /tmp/piper_test.wav && \
  rm -f /tmp/piper_test.wav
```

## 4. Run the server as a systemd user service

Check the script's syntax and install the example user service:

```bash
python3 -m py_compile ~/piper/piper_reader.py
mkdir -p ~/.config/systemd/user
cp examples/piper-tts.service ~/.config/systemd/user/piper-tts.service
systemctl --user daemon-reload
systemctl --user enable --now piper-tts.service
systemctl --user status piper-tts.service --no-pager
```

The example service expects the server script at `~/piper/piper_reader.py`, Piper at `~/piper/piper/piper`, and models in `~/piper/voices/`. Adjust its paths or environment variables if your installation differs. View logs with:

```bash
journalctl --user -u piper-tts.service -f
```

Verify the server endpoints:

```bash
curl -s http://127.0.0.1:5050/health
curl -s http://127.0.0.1:5050/models
```

## 5. Install the browser extension

1. Open the extensions page (`vivaldi://extensions`, `chrome://extensions`, `brave://extensions`, or `edge://extensions`).
2. Enable **Developer mode**.
3. Click **Load unpacked** and select this repository's `extension/` folder.
4. Select text on a webpage and press **Alt+R**, or right-click and choose **Read**. Choose **Stop** to interrupt playback.

The suggested shortcut can be changed on your browser's extensions shortcuts page. The extension connects to `http://127.0.0.1:5050`.

## Configuration

Set these environment variables in the systemd user service or in the environment used to launch the server:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `PIPER_BASE_DIR` | `~/piper` | Base directory for Piper and voice models |
| `PIPER_BIN` | `~/piper/piper/piper` | Path to the Piper executable |
| `PIPER_VOICES_DIR` | `~/piper/voices` | Directory scanned for `.onnx` voice models |
| `PIPER_MODEL_PATH` | *(auto-resolved)* | Optional explicit default `.onnx` model path |
| `PIPER_TEMP_DIR` | System temporary directory + `piper_tts_buffer` | Directory for temporary WAV chunks |
| `PIPER_HOST` | `127.0.0.1` | HTTP bind address |
| `PIPER_PORT` | `5050` | HTTP port |
| `PIPER_MIN_CHUNK_CHARS` | `380` | Minimum target chunk length |
| `PIPER_MAX_CHUNK_CHARS` | `480` | Maximum chunk length before splitting |
| `PIPER_MAX_CHUNKS_PER_REQUEST` | `400` | Maximum chunks queued per request |
| `PIPER_TIMEOUT_SEC` | `60` | Timeout per chunk synthesis, in seconds |
| `APLAY_TIMEOUT_SEC` | `120` | Timeout per chunk playback, in seconds |

## HTTP API

- `POST /speak` (also `POST /`) queues text for speech. JSON body: `{"text":"Text to read"}`. An optional `model` can be provided in the body or as `?model=<filename.onnx>`; an explicit model becomes the default.
- `POST /stop` or `GET /stop` stops active playback and clears pending queues.
- `GET /models` lists discovered models, whether each has a matching config file, and the current default.
- `GET /health` reports server status and queue sizes.

## Security and privacy

The server binds to `127.0.0.1` by default. Keep it bound to loopback unless you understand the risks of exposing an HTTP service to other devices. Piper and voice models are separate components and are not included in this repository; check their licenses and terms before downloading or redistributing them.

## License

The code in this repository is licensed under the MIT License; see [LICENSE](LICENSE). Piper, voice models, and other separately installed software are not covered by this repository's license.
