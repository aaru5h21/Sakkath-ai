"""SQLite implementation of :class:`jarvis.memory.base.MemoryStore`.

* WAL journal for concurrent readers during writes.
* FTS5 full-text index when available, LIKE fallback otherwise.
* All sqlite3 work runs in worker threads via ``asyncio.to_thread`` so the
  event loop is never blocked.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from jarvis.errors import MemoryError_
from jarvis.logging_setup import get_logger
from jarvis.memory.base import Fact, Message, MemoryStore, SearchResult

log = get_logger("memory.sqlite")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          TEXT PRIMARY KEY,
    ts          REAL NOT NULL,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    metadata    TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_messages_session_ts ON messages(session_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(ts);

CREATE TABLE IF NOT EXISTS facts (
    id      TEXT PRIMARY KEY,
    ts      REAL NOT NULL,
    content TEXT NOT NULL,
    tags    TEXT NOT NULL DEFAULT '[]',
    source  TEXT NOT NULL DEFAULT 'user'
);

CREATE TABLE IF NOT EXISTS preferences (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL,
    ts      REAL NOT NULL
);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, content='messages', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.rowid, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content)
    VALUES ('delete', old.rowid, old.content);
END;
"""


class SQLiteMemoryStore(MemoryStore):
    name = "sqlite"

    def __init__(self, path: str) -> None:
        self.path = str(path)
        self._conn: sqlite3.Connection | None = None
        self._fts = False
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ life
    async def initialize(self) -> None:
        def work() -> tuple[sqlite3.Connection, bool]:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_SCHEMA)
            fts = True
            try:
                conn.executescript(_FTS_SCHEMA)
            except sqlite3.OperationalError as exc:
                fts = False
                log.warning("FTS5 unavailable, using LIKE search", extra={"error": str(exc)})
            conn.commit()
            return conn, fts

        self._conn, self._fts = await asyncio.to_thread(work)
        log.info("memory store ready", extra={"path": self.path, "fts5": self._fts})

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            await asyncio.to_thread(conn.close)

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise MemoryError_("memory store is not initialized")
        return self._conn

    # -------------------------------------------------------------- messages
    async def append_message(self, message: Message) -> str:
        def _run() -> None:
            self.conn.execute(
                "INSERT INTO messages (id, ts, session_id, role, content, metadata) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (message.id, message.ts, message.session_id, message.role,
                 message.content, json.dumps(message.metadata, ensure_ascii=False)),
            )
            self.conn.commit()
        await asyncio.to_thread(_run)
        return message.id

    async def recent_messages(self, limit: int, session_id: str | None = None) -> list[Message]:
        def _run() -> list[Message]:
            if session_id:
                rows = self.conn.execute(
                    "SELECT * FROM messages WHERE session_id = ? ORDER BY ts DESC LIMIT ?",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM messages ORDER BY ts DESC LIMIT ?", (limit,)
                ).fetchall()
            return [_row_to_message(r) for r in reversed(rows)]
        return await asyncio.to_thread(_run)

    async def search_messages(self, query: str, limit: int = 8) -> list[SearchResult]:
        def _run() -> list[SearchResult]:
            if self._fts:
                try:
                    rows = self.conn.execute(
                        "SELECT m.id, m.ts, m.session_id, m.content, bm25(messages_fts) AS score "
                        "FROM messages_fts JOIN messages m ON m.rowid = messages_fts.rowid "
                        "WHERE messages_fts MATCH ? ORDER BY score LIMIT ?",
                        (_fts_query(query), limit),
                    ).fetchall()
                    return [SearchResult("message", r["content"], r["ts"], float(r["score"]),
                                         r["id"], r["session_id"]) for r in rows]
                except sqlite3.OperationalError:
                    pass  # fall through to LIKE
            like = f"%{query}%"
            rows = self.conn.execute(
                "SELECT id, ts, session_id, content FROM messages "
                "WHERE content LIKE ? ORDER BY ts DESC LIMIT ?",
                (like, limit),
            ).fetchall()
            return [SearchResult("message", r["content"], r["ts"], 0.0,
                                 r["id"], r["session_id"]) for r in rows]
        return await asyncio.to_thread(_run)

    async def delete_message(self, message_id: str) -> bool:
        def _run() -> bool:
            cur = self.conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            self.conn.commit()
            return cur.rowcount > 0
        return await asyncio.to_thread(_run)

    async def delete_conversation(self, session_id: str) -> int:
        def _run() -> int:
            cur = self.conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
            self.conn.commit()
            return cur.rowcount
        return await asyncio.to_thread(_run)

    # ----------------------------------------------------------------- facts
    async def add_fact(self, fact: Fact) -> str:
        def _run() -> None:
            self.conn.execute(
                "INSERT OR REPLACE INTO facts (id, ts, content, tags, source) VALUES (?, ?, ?, ?, ?)",
                (fact.id, fact.ts, fact.content, json.dumps(fact.tags), fact.source),
            )
            self.conn.commit()
        await asyncio.to_thread(_run)
        return fact.id

    async def list_facts(self, limit: int = 100) -> list[Fact]:
        def _run() -> list[Fact]:
            rows = self.conn.execute(
                "SELECT * FROM facts ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
            return [Fact(r["content"], json.loads(r["tags"]), r["id"], r["ts"], r["source"])
                    for r in rows]
        return await asyncio.to_thread(_run)

    async def delete_fact(self, fact_id: str) -> bool:
        def _run() -> bool:
            cur = self.conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
            self.conn.commit()
            return cur.rowcount > 0
        return await asyncio.to_thread(_run)

    async def search_facts(self, query: str, limit: int = 8) -> list[SearchResult]:
        def _run() -> list[SearchResult]:
            rows = self.conn.execute(
                "SELECT id, ts, content FROM facts WHERE content LIKE ? "
                "ORDER BY ts DESC LIMIT ?", (f"%{query}%", limit)).fetchall()
            return [SearchResult("fact", r["content"], r["ts"], 0.0, r["id"]) for r in rows]
        return await asyncio.to_thread(_run)

    # ----------------------------------------------------------- preferences
    async def set_preference(self, key: str, value: str) -> None:
        def _run() -> None:
            self.conn.execute(
                "INSERT INTO preferences (key, value, ts) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, ts = excluded.ts",
                (key, value, time.time()),
            )
            self.conn.commit()
        await asyncio.to_thread(_run)

    async def get_preferences(self) -> dict[str, str]:
        def _run() -> dict[str, str]:
            rows = self.conn.execute("SELECT key, value FROM preferences").fetchall()
            return {r["key"]: r["value"] for r in rows}
        return await asyncio.to_thread(_run)

    async def delete_preference(self, key: str) -> bool:
        def _run() -> bool:
            cur = self.conn.execute("DELETE FROM preferences WHERE key = ?", (key,))
            self.conn.commit()
            return cur.rowcount > 0
        return await asyncio.to_thread(_run)

    # ----------------------------------------------------------- maintenance
    async def purge_older_than(self, cutoff_ts: float) -> int:
        def _run() -> int:
            cur = self.conn.execute("DELETE FROM messages WHERE ts < ?", (cutoff_ts,))
            self.conn.commit()
            return cur.rowcount
        return await asyncio.to_thread(_run)

    async def stats(self) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            cur = self.conn
            messages = cur.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
            facts = cur.execute("SELECT COUNT(*) c FROM facts").fetchone()["c"]
            prefs = cur.execute("SELECT COUNT(*) c FROM preferences").fetchone()["c"]
            oldest = cur.execute("SELECT MIN(ts) t FROM messages").fetchone()["t"]
            return {"messages": messages, "facts": facts, "preferences": prefs,
                    "oldest_ts": oldest, "fts5": self._fts, "backend": self.name}
        return await asyncio.to_thread(_run)


def _row_to_message(row: sqlite3.Row) -> Message:
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except json.JSONDecodeError:  # pragma: no cover
        metadata = {}
    return Message(role=row["role"], content=row["content"], session_id=row["session_id"],
                   id=row["id"], ts=row["ts"], metadata=metadata)


def _fts_query(query: str) -> str:
    """Turn free text into a safe FTS5 prefix query."""
    tokens = ["".join(ch for ch in tok if ch.isalnum()) for tok in query.split()]
    tokens = [t for t in tokens if t]
    if not tokens:
        return '""'
    return " ".join(f'"{t}"*' for t in tokens)
