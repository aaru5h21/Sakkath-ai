"""Tool abstractions: specification, permission levels, results.

A tool is a *hand-written* function with a closed argument set described by a
JSON Schema. There is no mechanism anywhere in JARVIS for executing arbitrary
generated Python or arbitrary shell strings.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable

TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


class PermissionLevel(IntEnum):
    """How much authority a tool exercises on the user's machine."""

    READ = 10        # observes state, changes nothing
    SYSTEM = 20      # launches apps, opens URLs, media keys
    DANGEROUS = 30   # destructive / irreversible: always needs confirmation

    @property
    def label(self) -> str:
        return self.name


class ToolResult:
    """Structured outcome of a tool run."""

    __slots__ = ("ok", "data", "error", "duration_s")

    def __init__(self, ok: bool, data: Any = None, error: str | None = None,
                 duration_s: float = 0.0) -> None:
        self.ok = ok
        self.data = data
        self.error = error
        self.duration_s = duration_s

    @classmethod
    def success(cls, data: Any, duration_s: float = 0.0) -> "ToolResult":
        return cls(True, data=data, duration_s=duration_s)

    @classmethod
    def failure(cls, error: str, duration_s: float = 0.0) -> "ToolResult":
        return cls(False, error=error, duration_s=duration_s)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": self.ok, "duration_s": round(self.duration_s, 4)}
        if self.ok:
            payload["data"] = self.data
        else:
            payload["error"] = self.error
        return payload

    def as_text(self) -> str:
        """Compact form handed back to the LLM."""
        if self.ok:
            return f"OK: {self.data!r}"
        return f"FAILED: {self.error}"


@dataclass(slots=True)
class ToolContext:
    """Everything a tool handler may use (no bus access to arbitrary topics)."""

    correlation_id: str | None
    initiated_by: str
    settings: Any
    call_id: str
    # Tools must stay inside this root for any file they create.
    workspace_root: str | None = None


ToolHandler = Callable[[dict[str, Any], ToolContext], Awaitable[ToolResult]]


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler
    permission: PermissionLevel = PermissionLevel.READ
    risk: int = 10                      # 0..100
    requires_confirmation: bool | None = None   # None → derive from permission/risk
    timeout_s: float | None = None      # None → executor default
    tags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not TOOL_NAME_RE.match(self.name):
            raise ValueError(f"invalid tool name: {self.name!r}")
        if not 0 <= self.risk <= 100:
            raise ValueError("risk must be within 0..100")
        if not isinstance(self.parameters, dict) or self.parameters.get("type") != "object":
            raise ValueError(f"tool {self.name}: parameters must be a JSON Schema of type object")

    @property
    def needs_confirmation_by_default(self) -> bool:
        if self.requires_confirmation is not None:
            return self.requires_confirmation
        return self.permission >= PermissionLevel.DANGEROUS

    def to_llm_schema(self) -> dict[str, Any]:
        """OpenAI-compatible function-calling schema."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def public_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            "permission": self.permission.label,
            "risk": self.risk,
            "requires_confirmation": self.needs_confirmation_by_default,
            "timeout_s": self.timeout_s,
            "tags": self.tags,
        }


def now() -> float:
    return time.monotonic()
