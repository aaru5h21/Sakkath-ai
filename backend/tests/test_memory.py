"""SQLite memory store + privacy policy."""

import time
import uuid

import pytest

from jarvis.memory.base import Fact, Message
from jarvis.memory.policy import MemoryPolicy
from jarvis.memory.sqlite_store import SQLiteMemoryStore


@pytest.fixture
async def store(tmp_path):
    s = SQLiteMemoryStore(str(tmp_path / "mem.db"))
    await s.initialize()
    yield s
    await s.close()


async def test_message_roundtrip_and_recent_order(store):
    for i in range(5):
        await store.append_message(Message(role="user", content=f"msg {i}"))
    recent = await store.recent_messages(3)
    assert [m.content for m in recent] == ["msg 2", "msg 3", "msg 4"]


async def test_session_filtering(store):
    await store.append_message(Message(role="user", content="alpha", session_id="a"))
    await store.append_message(Message(role="user", content="beta", session_id="b"))
    assert [m.content for m in await store.recent_messages(10, "a")] == ["alpha"]


async def test_search_messages(store):
    await store.append_message(Message(role="user", content="the quick brown fox"))
    await store.append_message(Message(role="user", content="unrelated content"))
    hits = await store.search_messages("brown")
    assert any("fox" in h.content for h in hits)


async def test_facts_and_preferences(store):
    fact = Fact(content="likes tea", tags=["pref"], id=uuid.uuid4().hex, ts=time.time())
    await store.add_fact(fact)
    facts = await store.list_facts()
    assert facts and facts[0].content == "likes tea"
    assert await store.search_facts("tea")

    await store.set_preference("theme", "dark")
    assert (await store.get_preferences())["theme"] == "dark"
    await store.set_preference("theme", "light")
    assert (await store.get_preferences())["theme"] == "light"


async def test_delete_and_purge(store):
    msg = Message(role="user", content="delete me")
    await store.append_message(msg)
    assert await store.delete_message(msg.id)

    old = Message(role="user", content="ancient", ts=time.time() - 10_000_000)
    await store.append_message(old)
    purged = await store.purge_older_than(time.time() - 1_000_000)
    assert purged >= 1

    await store.append_message(Message(role="user", content="c", session_id="convo"))
    assert await store.delete_conversation("convo") == 1


async def test_stats(store):
    await store.append_message(Message(role="user", content="x"))
    stats = await store.stats()
    assert stats["messages"] >= 1 and stats["backend"] == "sqlite"


def test_policy_redacts_secrets():
    policy = MemoryPolicy(store_sensitive=False)
    scrubbed, reasons = policy.scan("my key is sk-abcdefghijklmnop1234 ok")
    assert "api_key" in reasons
    assert "sk-abcdefghijklmnop1234" not in scrubbed
    assert "[REDACTED]" in scrubbed


def test_policy_drops_credential_turns():
    policy = MemoryPolicy(store_sensitive=False)
    decision = policy.decide("password: hunter2")
    assert decision.store is False
    assert decision.redacted is True


def test_policy_allows_when_sensitive_enabled():
    policy = MemoryPolicy(store_sensitive=True)
    decision = policy.decide("password: hunter2")
    assert decision.store is True
    assert decision.text == "password: hunter2"


def test_policy_empty_is_not_stored():
    decision = MemoryPolicy().decide("   ")
    assert decision.store is False
