"""Wire-protocol envelope tests (shared with frontend/src/core/protocol.js)."""

import json

import pytest

from jarvis.errors import ProtocolError
from jarvis.transport import protocol


def test_command_roundtrip():
    msg = protocol.command("chat.submit", {"text": "hi"}, msg_id="abc")
    assert msg.type == "command"
    assert msg.topic == "chat.submit"
    assert msg.v == protocol.PROTOCOL_VERSION

    decoded = protocol.decode(msg.to_json())
    assert decoded.id == "abc"
    assert decoded.topic == "chat.submit"
    assert decoded.data == {"text": "hi"}
    assert decoded.type == "command"


def test_hello_frame_shape():
    msg = protocol.hello({"server": "jarvis"})
    decoded = protocol.decode(msg.to_json())
    assert decoded.type == "hello"
    assert decoded.data["server"] == "jarvis"


def test_event_and_error_helpers():
    ev = protocol.event("assistant.state", {"state": "IDLE"}, correlation_id="c1")
    assert ev.type == "event"
    assert ev.data["correlation_id"] == "c1"

    err = protocol.error_message("x", "boom", "it broke", detail={"k": 1})
    assert err.type == "error"
    assert err.data["code"] == "boom"
    assert err.data["detail"] == {"k": 1}


@pytest.mark.parametrize("raw", [
    "not json",
    "[]",
    json.dumps({"type": "nope"}),
    json.dumps({"type": "command", "topic": 5}),
    json.dumps({"type": "command", "data": []}),
    json.dumps({"type": "command", "v": 999}),
])
def test_invalid_frames_rejected(raw):
    with pytest.raises(ProtocolError):
        protocol.decode(raw)


def test_oversized_frame_rejected():
    huge = json.dumps({"type": "command", "topic": "x", "data": {"p": "a" * (protocol.MAX_MESSAGE_BYTES + 10)}})
    with pytest.raises(ProtocolError):
        protocol.decode(huge)
