# JARVIS — System Architecture

Python async backend + Three.js/WebGL frontend. Every subsystem is an isolated module
that talks only through a typed **event bus** and a **WebSocket protocol**. Any module can
be replaced (different STT engine, different DB, different renderer) without touching
the others.

---

## 1. Folder structure

```
Jarvis/
├── ARCHITECTURE.md                 # this document
├── README.md                       # how to run
├── backend/
│   ├── requirements.txt
│   ├── .env.example                # secrets template (never committed)
│   ├── config/
│   │   └── jarvis.yaml             # non-secret configuration
│   ├── jarvis/
│   │   ├── __main__.py             # python -m jarvis
│   │   ├── app.py                  # composition root: builds & wires everything
│   │   ├── config.py               # layered config (yaml < env < cli)
│   │   ├── logging_setup.py        # structured JSON logs
│   │   ├── errors.py               # exception hierarchy
│   │   ├── events/
│   │   │   ├── bus.py              # async pub/sub event bus
│   │   │   └── types.py            # Event envelope + topic constants
│   │   ├── transport/
│   │   │   ├── protocol.py         # WS message schema, encode/decode
│   │   │   └── server.py           # websockets server, client registry, auth
│   │   ├── tools/
│   │   │   ├── types.py            # ToolSpec, PermissionLevel, ToolResult
│   │   │   ├── registry.py         # registration, lookup, schema export
│   │   │   ├── executor.py         # validation, permission gate, confirmation, timeout
│   │   │   └── builtin/            # explicit, argument-validated tools
│   │   ├── llm/
│   │   │   ├── base.py             # LLMProvider ABC, ToolCall, ChatMessage
│   │   │   └── openai_compat.py    # OpenAI-compatible API (OpenAI/Ollama/LM Studio)
│   │   ├── memory/
│   │   │   ├── base.py             # MemoryStore ABC (replaceable backend)
│   │   │   ├── sqlite_store.py     # SQLite implementation
│   │   │   ├── policy.py           # what may be stored (redaction rules)
│   │   │   └── manager.py          # MemoryManager: context, search, save, delete
│   │   ├── voice/
│   │   │   ├── audio.py            # frame types, ring buffer, device I/O (optional deps)
│   │   │   ├── vad.py              # energy VAD (always) + webrtcvad (optional)
│   │   │   ├── wake.py             # wake-word detection
│   │   │   ├── stt.py              # STTProvider interface + implementations
│   │   │   ├── tts.py              # TTSProvider interface + implementations
│   │   │   ├── analysis.py         # real FFT amplitude/band analysis for visualization
│   │   │   └── pipeline.py         # microphone→VAD→STT→agent→TTS state machine
│   │   ├── vision/
│   │   │   ├── camera.py           # camera capture (lazy OpenCV import)
│   │   │   └── gestures/
│   │   │       ├── landmarks.py    # geometry helpers over 21-point hands
│   │   │       ├── classifier.py   # landmarks → high-level gesture (pure, testable)
│   │   │       ├── smoothing.py    # EMA filters + debounce windows
│   │   │       └── controller.py   # capture loop → gesture events on the bus
│   │   └── agent/
│   │       └── orchestrator.py     # the reasoning loop (transcript→LLM→tool→reply)
│   └── tests/                      # unit tests (pytest)
└── frontend/
    ├── index.html
    ├── package.json                # three via npm, served statically
    └── src/
        ├── main.js                 # bootstrap
        ├── core/                   # ws client, event bus, state machine, protocol
        ├── scene/                  # SceneManager, CoreSphere, rings, particles, panels, HUD, bloom
        ├── shaders/                # GLSL as JS template strings
        ├── audio/                  # AudioReactiveController
        └── hand/                   # cursor smoothing + gesture→UI bridge
```

---

## 2. Module responsibilities

| Module | Responsibility | Depends on |
|---|---|---|
| `config` | Load yaml + env + defaults into a validated `Settings` object. Secrets **only** from env. | — |
| `logging_setup` | JSON structured logs, per-module loggers, correlation ids. | config |
| `events.bus` | Async topic pub/sub, wildcards, sync+async handlers, error isolation. | — |
| `transport` | WebSocket server, client registry, token auth, encode/decode of protocol frames, broadcasts bus events to clients. | events, config |
| `tools` | Tool registration, JSON-schema arg validation, permission levels, confirmation flow, timeouts, sandboxed execution. | events, config |
| `llm` | Abstract provider. Chat + tool-calling. No memory access — memory is injected as context by the orchestrator. | config |
| `memory` | Persistence of conversations, preferences, explicit facts. Search + deletion. Privacy policy decides what is stored. | config |
| `voice` | Capture, VAD, wake word, STT, TTS, playback, audio analysis, state transitions. | events, agent |
| `vision` | Camera frames → MediaPipe landmarks → smoothed gesture events. Never acts on system directly. | events |
| `agent.orchestrator` | Single reasoning loop: transcript → memory context → LLM → tool calls → confirmation → execution → response → TTS + frontend. | llm, memory, tools, events |
| `scene` (frontend) | Rendering only. Reads state/audio/hand inputs, never decides logic. | core |
| `audio/AudioReactiveController` | Normalized audio → smoothed visual parameters. | core |
| `hand/` | Backend landmarks → NDC cursor → smoothed screen cursor → drag/swipe/panel logic. | core |

**Loose coupling rule:** modules expose an ABC or a small façade and communicate via
`EventBus.publish(...)`. No module imports another module's internals; the composition
root (`app.py`) is the only place that knows everyone.

---

## 3. Frontend ↔ backend communication protocol

Transport: **JSON over WebSocket**, one connection per device, `ws://host:8765/ws`.

### Envelope

```json
{
  "v": 1,
  "type": "event | command | result | error | hello | ping | pong",
  "id": "uuid",              // correlates command → result/error
  "topic": "assistant.state", // for event/result
  "ts": 1726000000.123,
  "data": { }
}
```

### Server → client (event topics)

| Topic | Payload |
|---|---|
| `hello` | `{server, protocol_version, capabilities[], token_required}` |
| `assistant.state` | `{state: IDLE\|LISTENING\|THINKING\|SPEAKING\|EXECUTING\|ERROR}` |
| `assistant.transcript` | `{role: user\|assistant, text, final: bool}` |
| `tool.pending` | `{call_id, tool, args, risk, description}` — needs confirmation |
| `tool.status` | `{call_id, status: running\|ok\|failed\|timeout\|denied, result?, error?}` |
| `audio.frame` | `{rms, bands[8], beat, volume}` normalized 0..1 (TTS/mic analysis) |
| `hand.gesture` | `{name, data}` e.g. `PINCH_START`, `SWIPE_LEFT`, `FIST` |
| `hand.cursor` | `{x, y, z, confidence}` — NDC coords −1..1, smoothed server-side |
| `panel.command` | `{action: switch\|open\|close, target}` |
| `log` | `{level, message, fields}` (dev mirror) |
| `error` | `{code, message, detail?}` |

### Client → server (commands)

| Topic | Payload | Reply |
|---|---|---|
| `auth` | `{token}` | `result: {ok}` |
| `chat.submit` | `{text, source: text\|voice}` | `assistant.state` → transcript → tool status → reply |
| `tool.confirm` | `{call_id, approved: bool}` | `tool.status` |
| `ui.cursor` | `{x, y}` (fallback pointer) | — |
| `audio.subscribe` | `{on: bool}` | controls `audio.frame` stream |
| `shutdown` | `{}` (local only, token required) | graceful shutdown |

### Auth
`JARVIS_API_TOKEN` env var. If set, first message must be `auth`. Same token may be
passed as `?token=` for browser convenience. Without a token configured the server
binds to `127.0.0.1` only.

---

## 4. Data flow

### Text: "open Chrome"
```
browser ──chat.submit──▶ WS server ──event: chat.request──▶ Orchestrator
  Orchestrator: memory.recent_context()
  Orchestrator: state THINKING  ──assistant.state──▶ frontend (sphere = THINKING)
  Orchestrator: LLM.chat(messages, tools=schemas)
  LLM returns tool_call(open_application, {app:"chrome"})
  Orchestrator: registry.validate → executor.permission_gate
      risk HIGH → publish tool.pending → wait tool.confirm(approved)
  executor.run(timeout) → ToolResult
  Orchestrator: memory.append(user/assistant/tool turns)
  Orchestrator: state SPEAKING → TTS synth → playback
        └── audio.analysis frames ──audio.frame──▶ AudioReactiveController
  Orchestrator: state IDLE
```

### Voice
```
mic ─▶ VAD(speech segments) ─▶ wake-word gate ─▶ STT ─▶ [same as above]
                                        └ barge-in: user speech while SPEAKING → cancel TTS, state LISTENING
```

### Gestures
```
camera ─▶ MediaPipe ─▶ landmarks ─▶ classifier(pure) ─▶ smoothing/debounce
   ──hand.gesture / hand.cursor──▶ WS ─▶ GestureUIBridge (cursor/pinch/drag/swipe/panels)
```

---

## 5. Event system

- `EventBus.publish(topic, data, source)` — fire and forget, schedules handlers.
- `subscribe("tool.*", handler)` — glob wildcards; exact matches win ordering.
- Handlers may be sync or async; exceptions are caught, logged, never break the bus.
- `request(topic, data, timeout)` for request/reply over the bus (used for confirmations).
- Every module receives the bus at construction — it is the *only* cross-module channel
  besides the orchestrator's direct façade calls.

Topics are namespaced: `chat.*`, `assistant.*`, `tool.*`, `memory.*`, `voice.*`,
`gesture.*`, `hand.*`, `system.*`, `audio.*`, `ui.*`.

---

## 6. Tool / plugin architecture

```python
ToolSpec(
  name="open_application",
  description="...",
  parameters={JSON Schema},          # strict, additionalProperties: false
  permission=PermissionLevel.SYSTEM, # NONE | READ | SYSTEM | DANGEROUS
  requires_confirmation=None,        # None | "always" | "when risk >= X"
  timeout_s=15.0,
  handler=async fn(args, ctx) -> ToolResult,
)
```

Execution pipeline: `schema validation → permission gate → confirmation gate →
timeout-wrapped run → structured ToolResult(ok/data/error) → event log`.

**Hard rules**
- No `eval`, no `exec`, no generated Python, no arbitrary shell. Every tool is a
  hand-written function with a closed argument set.
- `PermissionLevel.DANGEROUS` tools always require explicit confirmation.
- Confirmation is a bus `request()` answered by the frontend (`tool.confirm`) or a
  CLI prompt; it expires after N seconds (fail-closed → denied).
- Adding a tool = one file in `tools/builtin/` + `register(registry)` call.

Included tools: `open_application`, `open_website`, `search_web`, `take_screenshot`,
`get_system_information`, `control_media`.

---

## 7. Security model

1. **No shell/eval.** Fixed tool set with validated args only.
2. **Secrets in env** (`.env`), never in yaml, never logged (config redacts keys).
3. **Network binding**: localhost by default; non-loopback requires `JARVIS_API_TOKEN`.
4. **Confirmation**: `SYSTEM` tools run after policy check, `DANGEROUS` always need
   user confirmation through the UI/CLI.
5. **URL allow/deny** for `open_website` (scheme `http/https` only, optional blocklist).
6. **Path confinement** for file-adjacent tools under a configured workspace root.
7. **Memory privacy**: `policy.py` filters secrets (cards, keys, emails patterns)
   before persistence; sensitive turns are stored only if `memory.store_sensitive`
   is explicitly enabled.
8. **Graceful failure**: tool errors return structured messages; internals never leak
   stack traces to the frontend (full detail goes to logs).

---

## 8. Memory architecture

`MemoryManager` (façade) → `MemoryStore` (ABC) → `SQLiteMemoryStore` today.

Tables: `messages` (role, content, session, ts), `facts` (explicitly saved),
`preferences` (key/value), `tags`. FTS5 index for `search()`.

- **Short-term**: last N turns fetched for prompt context (`recent_context()`).
- **Long-term**: explicit facts/preferences only — nothing is auto-promoted.
- **Retention**: `memory.retention_days`; `purge()` and `delete_conversation()`.
- Retrieval is a plain function returning text blocks; the LLM module never touches
  the database — the orchestrator injects retrieved context into the prompt.

---

## 9. Configuration system

Layered (later overrides earlier): built-in defaults → `config/jarvis.yaml` →
environment variables (`JARVIS_*`, secrets like `OPENAI_API_KEY`) → CLI flags.
Validated by pydantic; startup fails fast on invalid config.

Sections: `server`, `llm`, `memory`, `tools`, `voice`, `vision`, `ui`, `logging`, `security`.

---

## 10. Logging system

- `logging_setup.configure()` → JSON lines to `logs/jarvis.jsonl` + colored console.
- Fields: `ts, level, logger, msg, module, correlation_id, extra`.
- Correlation id per user request (`chat.submit` id) propagated through the whole flow
  so one utterance can be traced end to end.
- `system.log` events mirror WARNING+ to the frontend HUD in dev mode.
- Never log secrets or raw audio.

---

## 11. Testing strategy

- **Unit** (fast, no network/device): event bus, protocol encode/decode, schema
  validation, permission/confirmation gates, gesture classifier + debounce, memory
  store (tmp SQLite), audio smoothing, config layering.
- **Fakes in tests only**: `FakeLLM` returning scripted tool calls; in-memory `MemoryStore`.
- **Integration**: orchestrator end-to-end with FakeLLM + temp store + recording tools
  asserting the whole "open Chrome" sequence of events.
- **Frontend**: pure-logic modules (smoothing, protocol, AudioReactiveController math)
  are dependency-light and testable in Node (`node --test`); rendering verified manually.
- **Optional hardware tests** (mic/camera) are marked `@pytest.mark.device` and skipped
  by default.
- Run: `python -m pytest backend/tests -q`.
