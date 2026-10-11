"""WebSocket + static-file server.

One TCP port serves both:
  * ``/`` … static frontend files (Three.js app),
  * ``/ws`` … the JSON protocol connection.

Responsibilities
  * client registry, per-connection auth handshake,
  * inbound command dispatch → event bus,
  * outbound broadcast of selected bus topics to all connected clients,
  * graceful shutdown (drain + close frames).

The server knows nothing about voice/tools/memory — it only shuttles messages.
"""

from __future__ import annotations

import asyncio
import mimetypes
import secrets
import urllib.parse
from pathlib import Path
from typing import Any

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from jarvis.config import Settings
from jarvis.errors import AuthenticationError, ProtocolError
from jarvis.events.bus import EventBus
from jarvis.events.types import Topics
from jarvis.logging_setup import get_logger
from jarvis.transport import protocol
from jarvis.transport.protocol import Message

log = get_logger("transport")

# Bus topics forwarded to clients (transport internals and raw requests excluded).
BROADCAST_TOPICS: tuple[str, ...] = (
    "assistant.*",
    "tool.*",
    "voice.*",
    "audio.*",
    "gesture.*",
    "hand.*",
    "camera.*",
    "ui.*",
    "chat.response",
    "memory.*",
    "system.error",
    Topics.CLIENT_LOG,
)

_INDEX_CACHE: dict[str, tuple[float, bytes]] = {}

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".wasm": "application/wasm",
    ".map": "application/json",
    ".glsl": "text/plain; charset=utf-8",
}


class Client:
    """One connected frontend/device."""

    __slots__ = ("conn", "id", "authed", "audio_subscribed", "name")

    def __init__(self, conn: ServerConnection, client_id: str) -> None:
        self.conn = conn
        self.id = client_id
        self.authed = False
        self.audio_subscribed = False
        self.name = "unnamed"

    async def send(self, message: Message) -> None:
        try:
            await self.conn.send(message.to_json())
        except Exception as exc:  # noqa: BLE001 - connection may drop mid-send
            log.debug("send failed", extra={"client": self.id, "error": str(exc)})


class WSServer:
    """Owns the listening socket, clients, and bus bridging."""

    def __init__(self, settings: Settings, bus: EventBus) -> None:
        self.settings = settings
        self.bus = bus
        self.clients: dict[str, Client] = {}
        self.token: str | None = None
        self._server: Any = None
        self._subs: list[str] = []
        self._frontend_root = Path(settings.server.frontend_dir).resolve()
        self.assistant_state: str = "IDLE"

    # ------------------------------------------------------------------ life
    async def start(self) -> None:
        from jarvis.config import resolve_secret

        self.token = resolve_secret(self.settings.security.api_token_env)
        loopback = self.settings.server.host in {"127.0.0.1", "localhost", "::1"}
        if not self.token and not (loopback and self.settings.security.allow_unauthenticated_localhost):
            raise AuthenticationError(
                f"Set ${self.settings.security.api_token_env} to start a non-local server."
            )

        for pattern in BROADCAST_TOPICS:
            self._subs.append(self.bus.subscribe(pattern, self._on_bus_event, source="ws_server"))

        self._server = await serve(
            self._connection_handler,
            self.settings.server.host,
            self.settings.server.port,
            process_request=self._process_request,
            ping_interval=20,
            ping_timeout=20,
            max_size=protocol.MAX_MESSAGE_BYTES,
            compression=None,
        )
        log.info(
            "websocket server listening",
            extra={"host": self.settings.server.host, "port": self.settings.server.port,
                   "frontend": str(self._frontend_root) if self.settings.server.serve_frontend else None},
        )

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:  # pragma: no cover
                pass
            self._server = None
        for client in list(self.clients.values()):
            try:
                await client.conn.close(1001, "server shutting down")
            except Exception:  # pragma: no cover
                pass
        self.clients.clear()
        for sub_id in self._subs:
            self.bus.unsubscribe(sub_id)
        self._subs.clear()
        log.info("websocket server stopped")

    # ----------------------------------------------------------- http (static)
    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        parsed = urllib.parse.urlparse(request.path)
        if parsed.path == "/ws":
            # Pre-authorise via ?token= so browsers don't need a manual auth step.
            supplied = urllib.parse.parse_qs(parsed.query).get("token", [None])[0]
            if self.token and supplied and secrets.compare_digest(str(supplied), self.token):
                connection._jarvis_preauth = True  # type: ignore[attr-defined]
            return None  # proceed with the WebSocket handshake
        if not self.settings.server.serve_frontend:
            return _response(404, "not found")
        if request.method not in {"GET", "HEAD"}:
            return _response(405, "method not allowed")
        path = parsed.path
        if path in {"/", "/index.html"}:
            path = "/index.html"
        return self._serve_static(path)

    def _serve_static(self, url_path: str) -> Response:
        root = self._frontend_root
        candidate = (root / url_path.lstrip("/")).resolve()
        try:
            candidate.relative_to(root)  # path traversal guard
        except ValueError:
            return _response(403, "forbidden")

        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.is_file():
            return _response(404, "not found")

        ctype = _CONTENT_TYPES.get(candidate.suffix) \
            or mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        try:
            body = candidate.read_bytes()
        except OSError:
            return _response(500, "Internal Server Error", "read error")
        headers = Headers()
        headers["Content-Type"] = ctype
        headers["Content-Length"] = str(len(body))
        headers["Cache-Control"] = "no-cache"
        return Response(200, "OK", headers, body)

    # -------------------------------------------------------------- websocket
    async def _connection_handler(self, conn: ServerConnection) -> None:
        client_id = f"c{len(self.clients):03d}{secrets.token_hex(2)}"
        client = Client(conn, client_id)

        if self.token is None or getattr(conn, "_jarvis_preauth", False):
            client.authed = True

        if self.clients.__len__() >= self.settings.server.max_clients:
            await conn.close(1013, "too many clients")
            return

        self.clients[client_id] = client
        await client.send(protocol.hello({
            "server": "jarvis",
            "protocol_version": 1,
            "client_id": client_id,
            "authed": client.authed or self.token is None,
            "token_required": self.token is not None,
            "capabilities": ["chat", "tools", "audio", "hand", "voice", "panels"],
        }))
        await self.bus.publish(Topics.CLIENT_CONNECTED, {"client_id": client_id}, source="ws_server")
        log.info("client connected", extra={"client": client_id, "authed": client.authed})

        auth_deadline = asyncio.get_event_loop().time() + self.settings.server.auth_timeout_s
        try:
            async for raw in conn:
                try:
                    message = protocol.decode(raw)
                except ProtocolError as exc:
                    await client.send(protocol.error_message("0", exc.code, exc.message))
                    continue

                if not client.authed and message.type in {"command", "ping"}:
                    if message.type == "ping":
                        await client.send(Message(type="pong", id=message.id))
                        continue
                    if not await self._try_auth(client, message):
                        if asyncio.get_event_loop().time() > auth_deadline:
                            await conn.close(1008, "authentication timeout")
                            return
                        continue

                await self._dispatch(client, message)
                if client.authed:
                    auth_deadline = float("inf")
        except Exception as exc:  # noqa: BLE001
            if "1001" not in str(type(exc).__name__):
                log.debug("connection ended", extra={"client": client_id, "error": str(exc)})
        finally:
            self.clients.pop(client_id, None)
            await self.bus.publish(Topics.CLIENT_DISCONNECTED, {"client": client_id},
                                   source="ws_server")
            log.info("client disconnected", extra={"client": client_id})

    # ------------------------------------------------------------------ auth
    async def _try_auth(self, client: Client, message: Message) -> bool:
        if message.type != "command" or message.topic != "auth":
            await client.send(protocol.error_message(
                message.id, "auth_error", "send {type:'command', topic:'auth'} first"))
            return False
        supplied = str(message.data.get("token", ""))
        if self.token is None or secrets.compare_digest(supplied, self.token):
            client.authed = True
            await client.send(protocol.result(message.id, "auth", {"ok": True}))
            log.info("client authenticated", extra={"client": client.id})
            return True
        await client.send(protocol.error_message(message.id, "auth_error", "invalid token"))
        log.warning("auth failed", extra={"client": client.id})
        return False

    # -------------------------------------------------------------- dispatch
    async def _dispatch(self, client: Client, message: Message) -> None:
        if message.type == "ping":
            await client.send(Message(type="pong", id=message.id))
            return
        if message.type != "command":
            return

        handler = _COMMANDS.get(message.topic)
        if handler is None:
            await client.send(protocol.error_message(
                message.id, "unknown_command", f"unknown command: {message.topic}"))
            return
        try:
            data = await handler(self, client, message)
            await client.send(protocol.result(message.id, message.topic, data or {}))
        except Exception as exc:  # noqa: BLE001
            code = getattr(exc, "code", "command_failed")
            await client.send(protocol.error_message(
                message.id, str(code), str(getattr(exc, "message", exc))))
            log.warning("command failed",
                        extra={"client": client.id, "command": message.topic, "error": str(exc)})

    async def _on_bus_event(self, event: Any) -> None:
        if event.topic == Topics.ASSISTANT_STATE:
            self.assistant_state = str(event.data.get("state", self.assistant_state))
        message = protocol.event(event.topic, event.data, event.correlation_id)
        # unauthenticated clients never receive bus traffic
        targets = [c for c in self.clients.values() if c.authed or self.token is None]
        if event.topic == Topics.AUDIO_FRAME:
            targets = [c for c in targets if c.audio_subscribed]
        if not targets:
            return
        await asyncio.gather(*(c.send(message) for c in targets),
                             return_exceptions=True)

    # ---------------------------------------------------------------- helpers
    async def broadcast_event(self, topic: str, data: dict[str, Any]) -> None:
        message = protocol.event(topic, data)
        targets = [c for c in self.clients.values() if c.authed or self.token is None]
        await asyncio.gather(*(c.send(message) for c in targets),
                             return_exceptions=True)

    def connected(self) -> list[Client]:
        return list(self.clients.values())


def _response(status: int, reason: str, body: str = "",
              content_type: str = "text/plain; charset=utf-8") -> Response:
    payload = body.encode()
    headers = Headers()
    headers["Content-Type"] = content_type
    headers["Content-Length"] = str(len(payload))
    headers["Cache-Control"] = "no-cache"
    return Response(status, reason, headers, payload)


# --------------------------------------------------------------------------- #
# Command handlers (topic → coroutine(server, client, message) -> dict|None)
# --------------------------------------------------------------------------- #
async def _cmd_auth(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    ok = await server._try_auth(client, message)
    if not ok:
        raise AuthenticationError("invalid token")
    return {"ok": True}


async def _cmd_chat_submit(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    text = str(message.data.get("text", "")).strip()
    if not text:
        raise ProtocolError("text is required")
    source = str(message.data.get("source", "text"))
    # Fire-and-forget: a turn can take many seconds and may await a tool
    # confirmation the user sends back over this same connection. Awaiting the
    # publish here would block this connection's read loop and deadlock.
    server.bus.publish_soon(
        Topics.CHAT_REQUEST,
        {"text": text, "source": source, "client_id": client.id},
        source="websocket", correlation_id=message.id,
    )
    return {"accepted": True, "correlation_id": message.id}


async def _cmd_tool_confirm(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    call_id = str(message.data.get("call_id", ""))
    approved = bool(message.data.get("approved", False))
    if not call_id:
        raise ProtocolError("call_id is required")
    await server.bus.publish(
        Topics.TOOL_CONFIRMED,
        {"call_id": call_id, "approved": approved, "decided_by": client.id},
        source="websocket",
    )
    return {"call_id": call_id, "approved": approved}


async def _cmd_audio_subscribe(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    client.audio_subscribed = bool(message.data.get("on", True))
    return {"on": client.audio_subscribed}


async def _cmd_ui_cursor(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    await server.bus.publish(
        Topics.UI_CURSOR,
        {"x": float(message.data.get("x", 0.0)), "y": float(message.data.get("y", 0.0)),
         "client_id": client.id},
        source="websocket",
    )
    return None


async def _cmd_subscribe_state(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    """Client asks for a snapshot of current state after connecting."""
    return {"assistant_state": server.assistant_state}


async def _cmd_tool_invoke(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    """Frontend helper: run a READ-ONLY tool directly (HUD telemetry).

    Anything above READ must go through the assistant (LLM → validation →
    confirmation), so this path can never be used to launch apps or capture
    the screen.
    """
    executor = getattr(server, "tool_executor", None)
    if executor is None:
        raise ProtocolError("tool executor not available")
    name = str(message.data.get("name", ""))
    args = message.data.get("args") or {}
    if not isinstance(args, dict):
        raise ProtocolError("args must be an object")
    from jarvis.tools.executor import ACTOR_SYSTEM
    from jarvis.tools.types import PermissionLevel

    spec = executor.registry.get(name)
    if spec.permission > PermissionLevel.READ:
        raise PermissionError(
            f"'{name}' is not READ-only; ask JARVIS instead of invoking it directly")
    result = await executor.execute(name, args, initiated_by=ACTOR_SYSTEM,
                                    correlation_id=message.id)
    return result.to_dict()


async def _cmd_tools_list(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    registry = getattr(server, "tool_registry", None)
    if registry is None:
        return {"tools": []}
    return {"tools": registry.summary()}


async def _cmd_voice_toggle(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    # Non-blocking: enabling the pipeline loads the STT model and opens the
    # mic (seconds), which must not stall the connection or the request
    # would time out on the client. State arrives via `voice.state` events.
    server.bus.publish_soon(
        Topics.VOICE_TOGGLE,
        {"on": bool(message.data.get("on", True)), "requested_by": client.id},
        source="websocket",
    )
    return {"accepted": True}


async def _cmd_vision_toggle(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    # Non-blocking for the same reason as the voice toggle (camera/model start).
    server.bus.publish_soon(
        Topics.VISION_TOGGLE,
        {"on": bool(message.data.get("on", True)), "requested_by": client.id},
        source="websocket",
    )
    return {"accepted": True}


async def _cmd_shutdown(server: WSServer, client: Client, message: Message) -> dict[str, Any]:
    log.warning("shutdown requested via websocket", extra={"client": client.id})
    await server.bus.publish(Topics.SYSTEM_SHUTDOWN, {"reason": "websocket command",
                                                      "client": client.id}, source="ws_server")
    return {"ok": True}


_COMMANDS = {
    "auth": _cmd_auth,
    "chat.submit": _cmd_chat_submit,
    "tool.confirm": _cmd_tool_confirm,
    "tool.invoke": _cmd_tool_invoke,
    "tools.list": _cmd_tools_list,
    "voice.toggle": _cmd_voice_toggle,
    "vision.toggle": _cmd_vision_toggle,
    "audio.subscribe": _cmd_audio_subscribe,
    "ui.cursor": _cmd_ui_cursor,
    "state.get": _cmd_subscribe_state,
    "shutdown": _cmd_shutdown,
}
