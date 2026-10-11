"""LLM provider abstraction.

The orchestrator depends only on this interface, so the model backend can be
swapped (OpenAI, Ollama, LM Studio, vLLM, a local model) without touching the
rest of JARVIS. Memory retrieval never happens here — the orchestrator injects
context into ``messages``.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Provider-specific opaque metadata that must be echoed back verbatim when
    # the tool result is returned (e.g. Gemini's google.thought_signature).
    extra: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        import json

        payload: dict[str, Any] = {
            "id": self.id, "type": "function",
            "function": {"name": self.name,
                         "arguments": json.dumps(self.arguments, ensure_ascii=False)},
        }
        if self.extra:
            payload["extra_content"] = self.extra
        return payload


@dataclass(slots=True)
class ChatMessage:
    role: str                       # system | user | assistant | tool
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None

    def to_api(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role}
        if self.content is not None:
            payload["content"] = self.content
        if self.tool_calls:
            payload["tool_calls"] = [tc.to_dict() for tc in self.tool_calls]
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        if self.name:
            payload["name"] = self.name
        if not self.content and not self.tool_calls:
            payload["content"] = ""
        return payload


@dataclass(slots=True)
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = "stop"
    usage: dict[str, Any] = field(default_factory=dict)
    model: str = ""

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


class LLMProvider(abc.ABC):
    """Chat + tool calling."""

    name: str = "abstract"

    async def start(self) -> None:  # optional lifecycle hook
        return None

    async def close(self) -> None:
        return None

    @abc.abstractmethod
    async def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse: ...

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name}
