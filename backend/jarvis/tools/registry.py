"""Tool registry: registration, lookup, schema export, duplicate prevention.

The registry is intentionally dumb — policy (permissions, confirmation,
timeouts) lives in :class:`jarvis.tools.executor.ToolExecutor`.
"""

from __future__ import annotations

from typing import Any, Iterable

from jarvis.errors import ToolNotFoundError, ToolValidationError
from jarvis.logging_setup import get_logger
from jarvis.tools.types import ToolSpec

log = get_logger("tools.registry")


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    # ------------------------------------------------------------- mutation
    def register(self, spec: ToolSpec, *, replace: bool = False) -> ToolSpec:
        if spec.name in self._tools and not replace:
            raise ToolValidationError(f"tool already registered: {spec.name}")
        self._tools[spec.name] = spec
        log.info("tool registered", extra={
            "tool": spec.name, "permission": spec.permission.label,
            "risk": spec.risk, "confirm": spec.needs_confirmation_by_default,
        })
        return spec

    def register_many(self, specs: Iterable[ToolSpec]) -> None:
        for spec in specs:
            self.register(spec)

    def unregister(self, name: str) -> bool:
        return self._tools.pop(name, None) is not None

    # ---------------------------------------------------------------- read
    def get(self, name: str) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolNotFoundError(f"no such tool: {name}") from None

    def has(self, name: str) -> bool:
        return name in self._tools

    def all(self) -> list[ToolSpec]:
        return sorted(self._tools.values(), key=lambda s: s.name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    # ------------------------------------------------------------ LLM export
    def llm_schemas(self) -> list[dict[str, Any]]:
        """Tool definitions in OpenAI function-calling format."""
        return [spec.to_llm_schema() for spec in self.all()]

    def summary(self) -> list[dict[str, Any]]:
        return [spec.public_dict() for spec in self.all()]
