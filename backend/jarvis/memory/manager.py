"""MemoryManager — the façade used by the orchestrator.

Responsibilities:
  * policy-gate everything before persistence (scrub / drop),
  * build short-term context strings for the LLM prompt,
  * expose search / deletion / preferences,
  * publish memory.* events for the UI and logs.

Retrieval lives here, *not* in the LLM module: the orchestrator asks for
``recent_context()`` / ``search()`` and injects the text into the prompt.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from jarvis.config import Settings
from jarvis.events.bus import EventBus
from jarvis.events.types import Topics
from jarvis.logging_setup import get_logger
from jarvis.memory.base import Fact, MemoryStore, Message, SearchResult
from jarvis.memory.policy import MemoryPolicy

log = get_logger("memory")


class MemoryManager:
    def __init__(self, store: MemoryStore, policy: MemoryPolicy,
                 settings: Settings, bus: EventBus) -> None:
        self.store = store
        self.policy = policy
        self.settings = settings
        self.bus = bus

    # ------------------------------------------------------------------ life
    async def startup(self) -> None:
        await self.store.initialize()
        cutoff = time.time() - self.settings.memory.retention_days * 86400
        purged = await self.store.purge_older_than(cutoff)
        stats = await self.store.stats()
        log.info("memory ready", extra={"stats": stats, "purged": purged})

    async def shutdown(self) -> None:
        await self.store.close()

    # -------------------------------------------------- conversation history
    async def remember_turn(self, role: str, content: str, *,
                            session_id: str = "default",
                            metadata: dict[str, Any] | None = None) -> str | None:
        """Store one conversation turn if the privacy policy allows it."""
        decision = self.policy.decide(content)
        if not decision.store:
            log.info("turn not stored by policy", extra={"role": role,
                                                          "reasons": decision.reasons})
            return None
        message = Message(role=role, content=decision.text, session_id=session_id,
                          metadata={**(metadata or {}),
                                   "redacted": decision.redacted,
                                   "policy_reasons": decision.reasons})
        message_id = await self.store.append_message(message)
        await self.bus.publish(Topics.MEMORY_SAVED, {
            "kind": "message", "id": message_id, "role": role,
            "redacted": decision.redacted,
        }, source="memory")
        return message_id

    async def recent_context(self, max_turns: int | None = None,
                             session_id: str | None = None) -> list[dict[str, str]]:
        """Short-term context as ``[{"role":..., "content":...}]`` for the LLM."""
        limit = max_turns or self.settings.memory.short_term_turns
        messages = await self.store.recent_messages(limit, session_id)
        return [{"role": m.role, "content": m.content} for m in messages
                if m.role in {"user", "assistant"}]

    async def context_text(self, max_turns: int | None = None,
                           session_id: str | None = None) -> str:
        turns = await self.recent_context(max_turns, session_id)
        if not turns:
            return ""
        lines = [f"{t['role']}: {t['content']}" for t in turns]
        return "Recent conversation:\n" + "\n".join(lines)

    # ----------------------------------------------------- explicit long-term
    async def save_fact(self, content: str, tags: list[str] | None = None,
                        source: str = "user") -> Fact:
        """Persist an explicitly remembered fact ('remember that …')."""
        scrubbed, reasons = self.policy.scan(content)
        fact = Fact(content=scrubbed, tags=tags or [], id=uuid.uuid4().hex,
                    ts=time.time(), source=source)
        await self.store.add_fact(fact)
        await self.bus.publish(Topics.MEMORY_SAVED, {
            "kind": "fact", "id": fact.id, "redacted": bool(reasons),
        }, source="memory")
        log.info("fact saved", extra={"id": fact.id, "redacted": bool(reasons)})
        return fact

    async def facts_text(self, limit: int = 50) -> str:
        facts = await self.store.list_facts(limit)
        if not facts:
            return ""
        return "Known facts about the user:\n" + "\n".join(f"- {f.content}" for f in facts)

    async def set_preference(self, key: str, value: str) -> None:
        safe_value, _ = self.policy.scan(value)
        await self.store.set_preference(key, safe_value)
        await self.bus.publish(Topics.MEMORY_SAVED, {"kind": "preference", "key": key},
                               source="memory")

    async def get_preferences(self) -> dict[str, str]:
        return await self.store.get_preferences()

    # --------------------------------------------------------------- search
    async def search(self, query: str, limit: int | None = None) -> list[SearchResult]:
        limit = limit or self.settings.memory.search_limit
        results = [*await self.store.search_messages(query, limit),
                   *await self.store.search_facts(query, limit)]
        results.sort(key=lambda r: r.ts, reverse=True)
        await self.bus.publish(Topics.MEMORY_SEARCHED, {
            "query": query, "count": len(results),
        }, source="memory")
        return results[:limit]

    async def search_text(self, query: str, limit: int | None = None) -> str:
        results = await self.search(query, limit)
        if not results:
            return "No memories matched."
        return "\n".join(f"[{r.kind}] {r.content}" for r in results)

    # -------------------------------------------------------------- deletion
    async def forget_message(self, message_id: str) -> bool:
        ok = await self.store.delete_message(message_id)
        if ok:
            await self.bus.publish(Topics.MEMORY_DELETED, {"kind": "message", "id": message_id},
                                   source="memory")
        return ok

    async def forget_conversation(self, session_id: str) -> int:
        count = await self.store.delete_conversation(session_id)
        await self.bus.publish(Topics.MEMORY_DELETED, {"kind": "conversation",
                                                       "session_id": session_id,
                                                       "count": count}, source="memory")
        return count

    async def forget_fact(self, fact_id: str) -> bool:
        ok = await self.store.delete_fact(fact_id)
        if ok:
            await self.bus.publish(Topics.MEMORY_DELETED, {"kind": "fact", "id": fact_id},
                                   source="memory")
        return ok

    async def forget_preference(self, key: str) -> bool:
        ok = await self.store.delete_preference(key)
        if ok:
            await self.bus.publish(Topics.MEMORY_DELETED, {"kind": "preference", "key": key},
                                   source="memory")
        return ok
