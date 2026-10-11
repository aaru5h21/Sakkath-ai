"""WebSocket wire protocol: JSON envelopes shared with the Three.js frontend.

Envelope::

    {"v":1, "type":"event|command|result|error|hello|ping|pong",
     "id":"<uuid>", "topic":"assistant.state", "ts":1726000000.1, "data":{...}}

``type`` semantics:
  * ``command``  client → server (expects a ``result``/``error`` with same id)
  * ``result``   server → client answer to a command
  * ``event``    server → client notification (topic-driven)
  * ``hello``    server → client, sent once on connect
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from jarvis.errors import ProtocolError
from jarvis.events.types import PROTOCOL_VERSION

MAX_MESSAGE_BYTES = 256 * 1024

VALID_TYPES = {"event", "command", "result", "error", "hello", "ping", "pong"}


@dataclass(slots=True)
class Message:
    type: str
    topic: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    v: int = PROTOCOL_VERSION
    ts: float = field(default_factory=time.time)

    def to_json(self) -> str:
        return json.dumps(
            {"v": self.v, "type": self.type, "id": self.id, "topic": self.topic,
             "ts": self.ts, "data": self.data},
            ensure_ascii=False, separators=(",", ":"),
        )


def decode(raw: str | bytes) -> Message:
    """Parse an incoming frame, validating shape. Raises :class:`ProtocolError`."""
    if isinstance(raw, bytes):
        if len(raw) > MAX_MESSAGE_BYTES:
            raise ProtocolError("message too large")
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ProtocolError("message is not valid UTF-8") from exc
    if len(raw) > MAX_MESSAGE_BYTES:
        raise ProtocolError("message too large")

    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise ProtocolError("frame must be a JSON object")

    msg_type = obj.get("type")
    if msg_type not in VALID_TYPES:
        raise ProtocolError(f"unknown frame type: {msg_type!r}")

    topic = obj.get("topic", "")
    if not isinstance(topic, str):
        raise ProtocolError("topic must be a string")

    data = obj.get("data", {})
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ProtocolError("data must be an object")

    version = obj.get("v", PROTOCOL_VERSION)
    if not isinstance(version, int) or version > PROTOCOL_VERSION:
        raise ProtocolError(f"unsupported protocol version: {version}")

    return Message(
        type=msg_type,
        topic=topic,
        data=data,
        id=str(obj.get("id") or uuid.uuid4().hex),
        v=version,
        ts=float(obj.get("ts") or time.time()),
    )


def command(topic: str, data: dict[str, Any] | None = None, msg_id: str | None = None) -> Message:
    return Message(type="command", topic=topic, data=data or {}, id=msg_id or uuid.uuid4().hex)


def result(in_reply_to: str, topic: str, data: dict[str, Any] | None = None) -> Message:
    return Message(type="result", topic=topic, data=data or {}, id=in_reply_to)


def error_message(in_reply_to: str, code: str, message: str,
                  detail: Any = None) -> Message:
    payload: dict[str, Any] = {"code": code, "message": message}
    if detail is not None:
        payload["detail"] = detail
    return Message(type="error", topic="error", data=payload, id=in_reply_to)


def event(topic: str, data: dict[str, Any], correlation_id: str | None = None) -> Message:
    payload = dict(data)
    if correlation_id:
        payload["correlation_id"] = correlation_id
    return Message(type="event", topic=topic, data=payload)


def hello(data: dict[str, Any]) -> Message:
    """Initial server → client frame sent immediately after connect."""
    return Message(type="hello", topic="hello", data=data)


def ping(msg_id: str | None = None) -> Message:
    return Message(type="ping", id=msg_id or uuid.uuid4().hex)
