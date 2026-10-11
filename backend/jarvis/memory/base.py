"""MemoryStore abstraction — swap SQLite for anything else by implementing this.

The LLM never touches the database: the orchestrator fetches context through
:class:`jarvis.memory.manager.MemoryManager` and injects it into the prompt.
"""

from __future__ import annotations

import abc
import time
import uuid
from dataclasses import dataclass, field
from typing import Any


def new_id() -> str:
    return uuid.uuid4().hex


@dataclass(slots=True)
class Message:
    role: str                      # user | assistant | system | tool
    content: str
    session_id: str = "default"
    id: str = field(default_factory=new_id)
    ts: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Fact:
    content: str
    tags: list[str]
    id: str
    ts: float
    source: str = "user"


@dataclass(slots=True)
class SearchResult:
    kind: str                      # message | fact | preference
    content: str
    ts: float
    score: float
    id: str
    session_id: str | None = None


class MemoryStore(abc.ABC):
    """Persistence contract. All methods are async-friendly."""

    name: str = "abstract"

    @abc.abstractmethod
    async def initialize(self) -> None: ...

    @abc.abstractmethod
    async def close(self) -> None: ...

    # conversation history
    @abc.abstractmethod
    async def append_message(self, message: Message) -> str: ...

    @abc.abstractmethod
    async def recent_messages(self, limit: int, session_id: str | None = None) -> list[Message]: ...

    @abc.abstractmethod
    async def search_messages(self, query: str, limit: int = 8) -> list[SearchResult]: ...

    @abc.abstractmethod
    async def delete_message(self, message_id: str) -> bool: ...

    @abc.abstractmethod
    async def delete_conversation(self, session_id: str) -> int: ...

    # explicit facts
    @abc.abstractmethod
    async def add_fact(self, fact: Fact) -> str: ...

    @abc.abstractmethod
    async def list_facts(self, limit: int = 100) -> list[Fact]: ...

    @abc.abstractmethod
    async def delete_fact(self, fact_id: str) -> bool: ...

    @abc.abstractmethod
    async def search_facts(self, query: str, limit: int = 8) -> list[SearchResult]: ...

    # preferences
    @abc.abstractmethod
    async def set_preference(self, key: str, value: str) -> None: ...

    @abc.abstractmethod
    async def get_preferences(self) -> dict[str, str]: ...

    @abc.abstractmethod
    async def delete_preference(self, key: str) -> bool: ...

    # maintenance
    @abc.abstractmethod
    async def purge_older_than(self, cutoff_ts: float) -> int: ...

    @abc.abstractmethod
    async def stats(self) -> dict[str, Any]: ...
