# JARVIS

A locally-run personal AI assistant with a holographic WebGL interface. Talk or type
to it, and it reasons through an LLM, calls tools to act on your machine, speaks back,
and reacts on screen to your voice and hand gestures.

The backend is a Python asyncio service; the frontend is a Three.js scene served
straight from the backend. Every subsystem talks only through a typed event bus and a
WebSocket protocol, so any piece (STT engine, database, renderer) can be swapped
without touching the rest. See [`ARCHITECTURE.md`](ARCHITECTURE.md) for the full design.

---

## Features

- **Chat reasoning loop** — transcript → memory context → LLM → tool calls →
  confirmation → execution → spoken + on-screen reply.
- **Tool calling with a safety gate** — a closed set of hand-written, argument-validated
  tools. Risk-based permission levels; dangerous actions always require explicit
  confirmation and fail closed on timeout.
- **Voice pipeline** — mic capture → energy/WebRTC VAD → wake word → local STT
  (`faster-whisper`) → reply → TTS (`pyttsx3` / `edge-tts`), with barge-in.
- **Hand tracking** — camera → MediaPipe landmarks → smoothed gesture classification
  (`pinch`, `swipe`, `fist`, …) that drives an on-screen cursor and the 3D panels.
- **Holographic UI** — WebGL core sphere, orbital rings, particle field, bloom, and an
  audio-reactive visualizer; HUD state is driven entirely by backend events.
- **Persistent memory** — SQLite store (with FTS search) for conversation history,
  facts, and preferences, filtered by a privacy policy before anything is saved.
- **Graceful degradation** — optional capabilities (voice, vision, search, neural TTS)
  are imported lazily; if a dependency or device is missing, the rest still runs.

## Tech stack

| Layer | Technology |
|---|---|
| Backend runtime | Python 3.12, asyncio, `websockets` |
| LLM | Any OpenAI-compatible API (NVIDIA NIM by default; also OpenAI, Gemini, OpenRouter, Ollama, LM Studio, …) |
| Memory | SQLite (`sqlite3`) with FTS5 |
| Voice | `sounddevice`, `faster-whisper`, `webrtcvad`, `pyttsx3` / `edge-tts` |
| Vision | OpenCV + MediaPipe Tasks (hand landmarks) |
| Frontend | Vanilla ES modules + Three.js (WebGL) |
| Protocol | JSON over WebSocket (versioned envelopes) |

## Project layout

```
Jarvis/
├── ARCHITECTURE.md        # full system design
├── backend/
│   ├── requirements.txt
│   ├── .env.example       # secrets template (copy to .env — never commit)
│   ├── config/jarvis.yaml # non-secret configuration
│   ├── jarvis/            # the package (see ARCHITECTURE.md for the module map)
│   └── tests/             # pytest unit + integration tests
└── frontend/
    ├── index.html
    ├── package.json       # three via npm; served statically by the backend
    └── src/               # ws client, event bus, scene/, shaders/, audio/, hand/
```

## Requirements

- **Python 3.11+** (developed on 3.12)
- **Node.js 18+** — only to install Three.js locally and to run the frontend tests
- A microphone and/or webcam are optional; the app runs without them

## Quick start

```bash
# 1. Backend: create a virtual environment and install dependencies
cd backend
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt

# 2. Configure secrets
copy .env.example .env        # Windows  (cp on macOS/Linux)
#   then edit .env and set API_KEY_NVIDIA (or point llm.base_url at OpenAI/Gemini/Ollama/LM Studio)

# 3. Run
python -m jarvis
```

Then open **http://127.0.0.1:8765/** in your browser. The backend serves the frontend
and the WebSocket endpoint (`/ws`) on the same port.

Frontend dependencies (Three.js) are vendored by npm for tests/development only:

```bash
cd frontend
npm install
npm test          # node --test
```

## Using the interface

- **Send** — type a message and press Enter (or click send). The core shows
  `Processing.` while thinking and the reply under the status line.
- **MIC** — toggles the voice pipeline (push-to-talk while armed). First activation may
  take a while as speech models load; the button shows `MIC …` until ready.
- **CAM** — toggles the camera and hand tracking. Show a hand to move the cursor;
  pinch to click, swipe to switch panels.
- **Confirmations** — high-risk tool calls pop a confirmation card; approve or deny.

## Configuration

Configuration is layered, later sources winning:

```
built-in defaults  →  backend/config/jarvis.yaml  →  JARVIS_* env vars  →  CLI flags
```

Secrets are **only** read from the environment (`.env` is loaded automatically and must
never be committed). Common settings:

| Variable | Purpose |
|---|---|
| `API_KEY_NVIDIA` | LLM key (default provider is NVIDIA NIM, OpenAI-compatible) |
| `OPENAI_API_KEY` / `GEMINI_API_KEY` / `OPENROUTER_API_KEY` | Alternate LLM keys — set `llm.base_url` + `llm.api_key_env` in `config/jarvis.yaml` to match |
| `JARVIS_API_TOKEN` | Required when binding to a non-loopback host |
| `BRAVE_SEARCH_API_KEY` | Optional — only if `tools.search_provider` is `brave` |
| `JARVIS_SERVER__PORT` | e.g. override the port (double underscore = nested key) |

CLI flags:

```
python -m jarvis --help
python -m jarvis --port 9000 --log-level DEBUG
python -m jarvis --no-voice --no-vision
python -m jarvis --print-config     # resolved config, secrets redacted
python -m jarvis --list-tools
```

## Tools

Tools are opt-in, hand-written functions — no `eval`, no `exec`, no arbitrary shell.
Execution is `schema validation → permission gate → confirmation gate → timeout-wrapped
run → structured result`.

Included: `open_application`, `open_website`, `search_web`, `take_screenshot`,
`get_system_information`, `control_media`. Adding one is a single file in
`backend/jarvis/tools/builtin/` plus a `register(registry)` call.

## Testing

```bash
# Backend (unit + integration)
cd backend
python -m pytest -q

# Frontend (pure logic: smoothing, protocol, audio-reactive math)
cd frontend
npm test
```

Hardware-dependent tests (mic/camera) are marked `@pytest.mark.device` and skipped by
default.

## Security model

1. No `eval`/`exec`/generated code — a fixed tool set with validated arguments only.
2. Secrets live in the environment and are redacted from logs and `--print-config`.
3. Loopback binding by default; a non-local host requires `JARVIS_API_TOKEN`.
4. Confirmation required for `DANGEROUS` tools; confirmations fail closed on timeout.
5. URL schemes restricted to `http`/`https`; optional domain blocklist.
6. File-adjacent tools are confined to a configured workspace root.
7. Memory policy filters secrets before persistence; internals never leak to the client.

## License

[MIT](LICENSE) © 2026 aaru5h21
