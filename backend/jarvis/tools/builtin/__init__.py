"""Built-in tool pack.

Adding a new tool
------------------
1. create ``tools/builtin/my_tool.py`` with a ``SPEC = ToolSpec(...)``
   and a handler ``(args, ctx) -> ToolResult``,
2. add ``from . import my_tool`` and call ``my_tool.register(registry)``
   in :func:`register_builtin_tools`,
3. nothing else changes — the registry exports it to the LLM automatically
   and the executor applies validation/permissions/confirmation.
"""

from __future__ import annotations

from jarvis.logging_setup import get_logger
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.builtin import (
    media,
    open_application,
    open_website,
    screenshot,
    search_web,
    system_info,
)

log = get_logger("tools.builtin")

_MODULES = (
    open_application,
    open_website,
    search_web,
    screenshot,
    system_info,
    media,
)


def register_builtin_tools(registry: ToolRegistry) -> list[str]:
    for module in _MODULES:
        module.register(registry)
    names = registry.names()
    log.info("built-in tools registered", extra={"count": len(names), "tools": ",".join(names)})
    return names
