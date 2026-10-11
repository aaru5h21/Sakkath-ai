"""Memory-related tools.

These are ordinary ToolSpecs whose handlers are closed over the
:class:`~jarvis.memory.manager.MemoryManager` — registration happens in the
composition root, so the tools package itself never imports the memory package.
"""

from __future__ import annotations

from typing import Any

from jarvis.errors import ToolExecutionError
from jarvis.memory.manager import MemoryManager
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec


def register_memory_tools(registry: ToolRegistry, manager: MemoryManager) -> None:
    async def remember_fact(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        content = str(args.get("content", "")).strip()
        if not content:
            raise ToolExecutionError("content is empty")
        if len(content) > 1000:
            raise ToolExecutionError("content too long (max 1000 chars)")
        tags = [str(t)[:40] for t in args.get("tags", [])][:8]
        fact = await manager.save_fact(content, tags, source=ctx.initiated_by)
        return ToolResult.success({"id": fact.id, "content": fact.content, "tags": fact.tags})

    async def forget_conversation(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        session_id = str(args.get("session_id", "default"))
        count = await manager.forget_conversation(session_id)
        return ToolResult.success({"session_id": session_id, "deleted": count})

    registry.register(ToolSpec(
        name="remember_fact",
        description=(
            "Save an explicit, durable fact about the user or their preferences "
            "for future conversations. Use only when the user asks to remember "
            "something."
        ),
        parameters={
            "type": "object",
            "properties": {
                "content": {"type": "string", "minLength": 2, "maxLength": 1000,
                            "description": "The fact to remember."},
                "tags": {"type": "array", "maxItems": 8,
                         "items": {"type": "string", "maxLength": 40},
                         "description": "Optional topic tags."},
            },
            "required": ["content"],
            "additionalProperties": False,
        },
        handler=remember_fact,
        permission=PermissionLevel.SYSTEM,
        risk=20,
        requires_confirmation=False,
        timeout_s=10.0,
        tags=["memory"],
    ))

    registry.register(ToolSpec(
        name="forget_conversation",
        description="Delete the stored conversation history for a session. Destructive.",
        parameters={
            "type": "object",
            "properties": {
                "session_id": {"type": "string", "maxLength": 64,
                               "description": "Session to wipe (default 'default')."},
            },
            "required": [],
            "additionalProperties": False,
        },
        handler=forget_conversation,
        permission=PermissionLevel.DANGEROUS,
        risk=70,
        requires_confirmation=True,
        timeout_s=15.0,
        tags=["memory", "destructive"],
    ))
