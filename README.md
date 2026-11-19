# Piper Local TTS Controller

A small local HTTP server and Chromium-based browser extension for reading selected text aloud with Piper. The extension sends highlighted text to the server on your own machine; Piper generates speech and `aplay` plays it through ALSA.

## Requirements

- Linux with working ALSA audio and `aplay`
- Python 3.10 or newer
- Piper executable and an ONNX voice model installed locally
- A Chromium-based browser with Manifest V3 support, such as Vivaldi, Google Chrome, or Brave
- `systemd --user` (only needed for the optional user service setup below)

Piper and voice models are separate components and are not included in this repository. Check their own licenses and usage terms before downloading or redistributing them.

## Setup

### 1. Prepare Piper and the voice model

This example expects the following layout under `/home/yoga/piper` (change the paths in the commands and service file if your setup differs):

```text
/home/yoga/piper/
├── piper_reader.py
├── piper/piper
└── voices/
    └── pl_PL-jarvis_wg_glos-medium.onnx
```

Create the directory and copy the server script there:

```bash
mkdir -p /home/yoga/piper
cp server/piper_reader.py /home/yoga/piper/piper_reader.py
```

Install or place the Piper executable and model at the paths shown above. The Piper executable must be executable. The server uses the system `aplay` command to play generated WAV files.

### 2. Run the server as a systemd user service

The example unit is configured for `/home/yoga/piper`. If that is not your home directory or installation path, edit the paths in `examples/piper-tts.service` before installing it.

```bash
mkdir -p ~/.config/systemd/user
cp examples/piper-tts.service ~/.config/systemd/user/piper-tts.service
systemctl --user daemon-reload
systemctl --user enable --now piper-tts.service
systemctl --user status piper-tts.service
```

To view logs:

```bash
journalctl --user -u piper-tts.service -f
```

To run the server directly instead of using systemd:

```bash
python3 server/piper_reader.py
```

If Piper or the model is not at the default location, configure `PIPER_BASE_DIR`, `PIPER_BIN`, and/or `PIPER_MODEL_PATH` in the environment before starting the server. See [Configuration](#configuration).

### 3. Load the browser extension

1. Open `vivaldi://extensions` or `chrome://extensions` (use the corresponding extensions page in your browser).
2. Enable **Developer mode**.
3. Choose **Load unpacked** and select this repository's `extension/` directory.
4. Select text on a webpage, right-click, and choose **Read** to queue speech. Choose **Stop** to interrupt playback.

The extension connects to `http://127.0.0.1:5050`. Its context menu labels are in `extension/background.js` and can be changed there.

## HTTP API

The server listens on `http://127.0.0.1:5050` by default.

Queue text for speech:

```bash
curl -X POST http://127.0.0.1:5050/speak \
  -H 'Content-Type: application/json' \
  -d '{"text":"Hello! This is a test of the local Piper TTS server."}'
```

Stop playback and clear queued text:

```bash
curl -X POST http://127.0.0.1:5050/stop
```

`POST /` is also accepted for queueing text. The request body must be a JSON object with a string `text` property.

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `PIPER_BASE_DIR` | `/home/yoga/piper` | Base Piper directory; used to form default binary and model paths |
| `PIPER_BIN` | `$PIPER_BASE_DIR/piper/piper` | Path to the Piper executable |
| `PIPER_MODEL_PATH` | `$PIPER_BASE_DIR/voices/pl_PL-jarvis_wg_glos-medium.onnx` | Path to the ONNX voice model |
| `PIPER_TEMP_DIR` | System temporary directory | Directory for temporary WAV chunks |
| `PIPER_HOST` | `127.0.0.1` | HTTP bind address |
| `PIPER_PORT` | `5050` | HTTP port |
| `PIPER_MAX_BODY_BYTES` | `524288` | Maximum HTTP request body size |
| `PIPER_MAX_TEXT_CHARS` | `40000` | Maximum text characters per request |
| `PIPER_MIN_CHUNK_CHARS` | `380` | Minimum target chunk length |
| `PIPER_MAX_CHUNK_CHARS` | `480` | Maximum chunk length |
| `PIPER_MAX_CHUNKS_PER_REQUEST` | `200` | Maximum chunks queued per request |
| `PIPER_TIMEOUT_SEC` | `30` | Piper subprocess timeout in seconds |
| `APLAY_TIMEOUT_SEC` | `60` | `aplay` subprocess timeout in seconds |
| `PIPER_AUTH_TOKEN` | Empty | Optional token required in the `X-TTS-Token` request header |
| `PIPER_LOG_TEXT_PREVIEW` | `0` | Set to `1` to include text previews in server logs |
| `PIPER_DEBUG` | `0` | Set to `1` to enable debug logs |

When `PIPER_BASE_DIR` is set, the default binary and model paths are formed from it. Explicit `PIPER_BIN` or `PIPER_MODEL_PATH` values override those defaults.

## Security and privacy

The server defaults to listening only on the local loopback address (`127.0.0.1`). Keep it there unless you understand the risks of exposing an HTTP service to other devices. An optional `PIPER_AUTH_TOKEN` protects API requests with the `X-TTS-Token` header, but the included browser extension does not currently send that header; leave the token unset when using the extension unless you update it to support authentication. Text selected in the browser is sent to the local server for speech synthesis.

## License

The original code in this repository is licensed under the MIT License; see [LICENSE](LICENSE). Piper, voice models, and other separately installed software are not covered by this repository's license. Check their individual license terms.
