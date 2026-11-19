# Piper Local TTS Controller (HTTP Server + Browser Extension)

A lightweight local HTTP server written in Python (`127.0.0.1:5050`) that queues text for speech synthesis using the **Piper** TTS engine and plays it back via `aplay`, paired with a Manifest V3 browser extension (compatible with Vivaldi, Chrome, and other Chromium-based browsers) adding **Read** and **Stop** context menu actions.

## Features

- **Smart Text Chunking & Queuing (`POST /speak` or `POST /`)** – Splits incoming text into chunks of ~380–480 characters (~3–4 sentences) along newline and word boundaries without splitting on every punctuation mark, preventing playback stutters and overly long pauses.
- **Instant Cancellation (`POST /stop`)** – Clears pending queue items, terminates active `piper` / `aplay` subprocesses, and cleans up temporary `.wav` files immediately.
- **Browser Context Menu Integration (Manifest V3)** – Highlight any text on a webpage, right-click, and trigger speech synthesis or stop playback directly from the browser.
- **Zero External Python Dependencies** – Uses only the Python 3.10+ standard library.
- **Configurable via Environment Variables** – Customize paths, bind address, port, chunk sizes, timeouts, and an optional `X-TTS-Token` authentication header.

## Repository Structure

```text
piper-tts-reader/
├── .gitignore
├── README.md
├── examples/
│   └── piper-tts.service
├── extension/
│   ├── background.js
│   └── manifest.json
└── server/
    └── piper_reader.py
```
