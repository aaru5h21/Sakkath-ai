"""Async publish/subscribe event bus.

Design goals:
  * the ONLY cross-module channel (besides the orchestrator's façades),
  * sync and async handlers supported,
  * a crashing handler never breaks the bus or other handlers,
  * glob wildcards for topic subscription,
  * ``request()`` for request/reply over the bus (tool confirmations).

Deliberately dependency-free so it can be unit tested in isolation.
"""

from __future__ import annotations

import asyncio
import fnmatch
import inspect
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from jarvis.errors import JarvisError
from jarvis.events.types import Event, Topics
from jarvis.logging_setup import get_logger

log = get_logger("events")

Handler = Callable[[Event], Any]


class EventBusError(JarvisError):
    code = "event_bus_error"


@dataclass(slots=True)
class _Subscription:
    sub_id: str
    pattern: str
    handler: Handler
    source: str
    once: bool = False
    priority: int = 0  # higher runs first


class EventBus:
    """In-process async event bus with wildcards and request/reply."""

    def __init__(self) -> None:
        self._subs: list[_Subscription] = []
        self._lock = asyncio.Lock()
        self._history: list[Event] = []
        self._history_limit = 256
        self._pending: dict[str, asyncio.Future[Event]] = {}
        self._tasks: set[asyncio.Task[Any]] = set()

    # -------------------------------------------------------------- subscribe
    def subscribe(
        self,
        pattern: str,
        handler: Handler,
        *,
        source: str = "unknown",
        once: bool = False,
        priority: int = 0,
    ) -> str:
        """Register ``handler`` for topics matching ``pattern`` (e.g. ``tool.*``)."""
        sub = _Subscription(uuid.uuid4().hex, pattern, handler, source, once, priority)
        # keep list ordered: exact before wildcard, higher priority first
        self._subs.append(sub)
        self._subs.sort(key=lambda s: (0 if "*" not in s.pattern else 1, -s.priority))
        return sub.sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        before = len(self._subs)
        self._subs = [s for s in self._subs if s.sub_id != sub_id]
        return len(self._subs) != before

    def clear(self, source: str | None = None) -> None:
        if source is None:
            self._subs.clear()
        else:
            self._subs = [s for s in self._subs if s.source != source]

    # ---------------------------------------------------------------- publish
    async def publish(
        self,
        topic: str,
        data: dict[str, Any] | None = None,
        *,
        source: str = "unknown",
        correlation_id: str | None = None,
        resolve_pending: bool = True,
    ) -> Event:
        event = Event(topic=topic, data=data or {}, source=source,
                      correlation_id=correlation_id)
        self._remember(event)

        # resolve any pending request() waiting on this exact topic. The
        # initiating publish of a request() passes resolve_pending=False so it
        # never resolves its own future (matters when reply_topic == topic).
        if resolve_pending:
            future = self._pending.pop(topic, None)
            if future is not None and not future.done():
                future.set_result(event)

        for sub in [s for s in self._subs if _matches(s.pattern, topic)]:
            if sub.once:
                self._subs.remove(sub)
            try:
                result = sub.handler(event)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - isolation by design
                log.error(
                    "event handler failed",
                    extra={"topic": topic, "handler": getattr(sub.handler, "__qualname__", str(sub.handler)),
                           "source": sub.source, "error": str(exc)},
                    exc_info=True,
                )
        return event

    def publish_soon(self, topic: str, data: dict[str, Any] | None = None, *,
                     source: str = "unknown", correlation_id: str | None = None) -> None:
        """Fire-and-forget variant usable from sync callbacks."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.publish(topic, data, source=source, correlation_id=correlation_id))
            return
        task = loop.create_task(
            self.publish(topic, data, source=source, correlation_id=correlation_id))
        # keep a strong reference so the task isn't garbage-collected mid-flight
        self._tasks.add(task)
        task.add_done_callback(self._on_soon_done)

    def _on_soon_done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("fire-and-forget publish failed", exc_info=task.exception())

    # ------------------------------------------------------- request / reply
    async def request(
        self,
        topic: str,
        data: dict[str, Any] | None = None,
        *,
        source: str = "unknown",
        reply_topic: str | None = None,
        timeout: float = 30.0,
    ) -> Event:
        """Publish and wait for a reply event on ``reply_topic`` (default: same topic).

        The responder simply publishes to ``reply_topic``; a matching correlation
        id is included in ``data['reply_to']`` by the responder if it wants to be
        exact, but we accept the first reply within the window.
        """
        reply = reply_topic or topic
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Event] = loop.create_future()
        request_id = uuid.uuid4().hex
        self._pending[reply] = future
        payload = dict(data or {})
        payload["request_id"] = request_id
        try:
            await self.publish(topic, payload, source=source,
                               correlation_id=request_id, resolve_pending=False)
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise EventBusError(
                f"No reply to '{topic}' within {timeout:.0f}s", detail={"topic": reply}
            ) from exc
        finally:
            self._pending.pop(reply, None)

    # --------------------------------------------------------------- helpers
    def _remember(self, event: Event) -> None:
        self._history.append(event)
        if len(self._history) > self._history_limit:
            del self._history[: len(self._history) - self._history_limit]

    def history(self, topic: str | None = None, limit: int = 50) -> list[Event]:
        items = self._history if topic is None else [e for e in self._history if _matches(topic, e.topic)]
        return items[-limit:]

    def subscriber_count(self) -> int:
        return len(self._subs)


def _matches(pattern: str, topic: str) -> bool:
    if pattern == topic or pattern == "*":
        return True
    if "*" in pattern:
        return fnmatch.fnmatchcase(topic, pattern)
    return False
