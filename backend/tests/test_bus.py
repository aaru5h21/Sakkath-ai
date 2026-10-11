"""Event bus: pub/sub, wildcards, request/reply, error isolation."""

import asyncio

import pytest

from jarvis.errors import JarvisError
from jarvis.events.bus import EventBus, EventBusError


async def test_publish_subscribe_exact_and_wildcard(bus):
    seen = []
    bus.subscribe("tool.status", lambda e: seen.append(("exact", e.data)))
    bus.subscribe("tool.*", lambda e: seen.append(("wild", e.data)))
    bus.subscribe("*", lambda e: seen.append(("all", e.data)))

    await bus.publish("tool.status", {"call_id": "1"})
    kinds = [k for k, _ in seen]
    assert kinds.count("exact") == 1
    assert kinds.count("wild") == 1
    assert kinds.count("all") == 1


async def test_sync_and_async_handlers_both_run(bus):
    out = []

    async def ahandler(event):
        out.append("async")

    bus.subscribe("x", ahandler)
    bus.subscribe("x", lambda e: out.append("sync"))
    await bus.publish("x", {})
    assert sorted(out) == ["async", "sync"]


async def test_failing_handler_is_isolated(bus):
    out = []

    def boom(event):
        raise RuntimeError("nope")

    bus.subscribe("x", boom)
    bus.subscribe("x", lambda e: out.append("ok"))
    await bus.publish("x", {})           # must not raise
    assert out == ["ok"]


async def test_request_reply(bus):
    async def responder(event):
        await bus.publish("answer", {"answer": 42, "echo": event.data["request_id"]})

    bus.subscribe("ask", responder)
    event = await bus.request("ask", {}, reply_topic="answer", timeout=2)
    assert event.data["answer"] == 42


async def test_request_reply_same_topic(bus):
    async def responder(event):
        await bus.publish("ping.pong", {"seen": True})

    bus.subscribe("ping.pong", responder)
    event = await bus.request("ping.pong", {}, timeout=2)
    assert event.data["seen"] is True


async def test_request_timeout(bus):
    with pytest.raises(EventBusError):
        await bus.request("nobody", {}, timeout=0.1)


async def test_once_subscription(bus):
    seen = []
    bus.subscribe("pulse", lambda e: seen.append(e), once=True)
    await bus.publish("pulse", {})
    await bus.publish("pulse", {})
    assert len(seen) == 1


async def test_history_and_stats(bus):
    await bus.publish("a.b", {"n": 1})
    await bus.publish("a.c", {"n": 2})
    assert len(bus.history("a.*")) == 2
    assert len(bus.history()) == 2
    assert bus.subscriber_count() == 0
