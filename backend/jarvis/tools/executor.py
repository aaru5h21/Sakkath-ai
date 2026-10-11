"""Tool execution pipeline.

    schema validation → permission gate → confirmation gate →
    timeout-wrapped execution → structured ToolResult + events

Confirmation: the executor publishes ``tool.pending`` and waits for a
``tool.confirmed`` event (published by the WebSocket server when the user clicks
approve/deny in the UI, or by the CLI prompt). If nobody answers within the
window the call is **denied** (fail-closed).
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonSchemaError

from jarvis.config import Settings
from jarvis.errors import (
    ConfirmationDeniedError,
    ConfirmationRequiredError,
    JarvisError,
    PermissionDeniedError,
    ToolExecutionError,
    ToolTimeoutError,
    ToolValidationError,
)
from jarvis.events.bus import EventBus
from jarvis.events.types import Topics
from jarvis.logging_setup import get_logger
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec

log = get_logger("tools.executor")

# Who is asking — drives the permission gate.
ACTOR_ASSISTANT = "assistant"   # LLM-initiated (least trusted)
ACTOR_USER = "user"             # explicit user voice/text request
ACTOR_SYSTEM = "system"         # internal scheduled tasks

_TRUST = {ACTOR_ASSISTANT: 0, ACTOR_USER: 1, ACTOR_SYSTEM: 2}
_MIN_ACTOR_FOR_PERMISSION = {
    PermissionLevel.READ: ACTOR_ASSISTANT,
    PermissionLevel.SYSTEM: ACTOR_USER,
    PermissionLevel.DANGEROUS: ACTOR_USER,
}


class ConfirmationBroker:
    """Resolves pending tool confirmations published on the event bus."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._sub_id = bus.subscribe(Topics.TOOL_CONFIRMED, self._on_confirm, source="executor")

    async def _on_confirm(self, event: Any) -> None:
        call_id = str(event.data.get("call_id", ""))
        future = self._pending.get(call_id)
        if future is not None and not future.done():
            future.set_result(bool(event.data.get("approved", False)))

    async def ask(self, call_id: str, pending_event: dict[str, Any],
                  timeout: float) -> bool:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[bool] = loop.create_future()
        self._pending[call_id] = future
        await self._bus.publish(Topics.TOOL_PENDING, pending_event, source="executor")
        try:
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            self._pending.pop(call_id, None)

    def deny_all(self) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_result(False)
        self._pending.clear()

    def close(self) -> None:
        self.deny_all()
        self._bus.unsubscribe(self._sub_id)


class ToolExecutor:
    def __init__(self, registry: ToolRegistry, bus: EventBus, settings: Settings) -> None:
        self.registry = registry
        self.bus = bus
        self.settings = settings
        self.broker = ConfirmationBroker(bus)
        self._validators: dict[str, Draft202012Validator] = {}

    # ------------------------------------------------------------------ api
    async def execute(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        *,
        initiated_by: str = ACTOR_ASSISTANT,
        correlation_id: str | None = None,
        force_confirmation: bool = False,
    ) -> ToolResult:
        """Run ``name`` with ``arguments`` through the full safety pipeline."""
        call_id = uuid.uuid4().hex[:12]
        spec = self.registry.get(name)
        started = asyncio.get_event_loop().time()

        async def publish_status(status: str, **extra: Any) -> None:
            await self.bus.publish(Topics.TOOL_STATUS, {
                "call_id": call_id, "tool": name, "status": status,
                "initiated_by": initiated_by, **extra,
            }, source="executor", correlation_id=correlation_id)

        try:
            args = self._validate(spec, arguments or {})
            self._check_permission(spec, initiated_by)

            needs_confirmation = force_confirmation or self._needs_confirmation(spec)
            if needs_confirmation:
                approved = await self.broker.ask(call_id, {
                    "call_id": call_id,
                    "tool": name,
                    "args": args,
                    "risk": spec.risk,
                    "permission": spec.permission.label,
                    "description": spec.description,
                    "initiated_by": initiated_by,
                }, timeout=self.settings.tools.confirmation_timeout_s)
                if not approved:
                    log.warning("tool confirmation denied/expired",
                                extra={"tool": name, "call_id": call_id,
                                       "correlation_id": correlation_id})
                    await publish_status("denied")
                    return ToolResult.failure(
                        ConfirmationDeniedError(
                            f"'{name}' was not confirmed by the user").message)

            await publish_status("running", args=args)
            result = await self._run(spec, args, call_id, initiated_by, correlation_id)
        except ConfirmationRequiredError as exc:
            await publish_status("denied")
            return ToolResult.failure(exc.message)
        except PermissionDeniedError as exc:
            await publish_status("denied")
            log.warning("tool permission denied", extra={"tool": name, "actor": initiated_by})
            return ToolResult.failure(exc.message)
        except ToolValidationError as exc:
            await publish_status("failed", error=exc.message)
            return ToolResult.failure(exc.message)
        except JarvisError as exc:
            await publish_status("failed", error=exc.message)
            log.warning("tool failed", extra={"tool": name, "error": exc.message})
            return ToolResult.failure(exc.message)
        except Exception as exc:  # noqa: BLE001 - never leak internals to the model
            await publish_status("failed", error="internal tool error")
            log.error("tool crashed", extra={"tool": name, "call_id": call_id}, exc_info=True)
            return ToolResult.failure(f"internal error in {name}: {type(exc).__name__}")

        duration = asyncio.get_event_loop().time() - started
        status = "ok" if result.ok else "failed"
        await publish_status(status, result=result.to_dict(),
                             duration_s=round(duration, 4))
        await self.bus.publish(Topics.TOOL_EXECUTED, {
            "call_id": call_id, "tool": name, "ok": result.ok,
            "duration_s": round(duration, 4),
        }, source="executor", correlation_id=correlation_id)
        log.info("tool executed", extra={
            "tool": name, "call_id": call_id, "ok": result.ok,
            "duration_s": round(duration, 4), "actor": initiated_by,
            "correlation_id": correlation_id,
        })
        return result

    # ------------------------------------------------------------- internals
    def _validate(self, spec: ToolSpec, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            raise ToolValidationError("tool arguments must be an object")
        validator = self._validators.get(spec.name)
        if validator is None:
            validator = Draft202012Validator(spec.parameters)
            self._validators[spec.name] = validator
        errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.path))
        if errors:
            problems = [
                f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
                for e in errors[:5]
            ]
            raise ToolValidationError(
                f"invalid arguments for {spec.name}: " + "; ".join(problems))
        return dict(arguments)

    def _check_permission(self, spec: ToolSpec, initiated_by: str) -> None:
        required_actor = _MIN_ACTOR_FOR_PERMISSION[spec.permission]
        if _TRUST.get(initiated_by, -1) < _TRUST[required_actor]:
            raise PermissionDeniedError(
                f"tool '{spec.name}' requires initiator '{required_actor}' "
                f"(got '{initiated_by}'), permission={spec.permission.label}")

    def _needs_confirmation(self, spec: ToolSpec) -> bool:
        if spec.needs_confirmation_by_default:
            return True
        if spec.permission >= PermissionLevel.SYSTEM:
            return spec.risk >= self.settings.security.auto_confirm_below_risk
        return False

    async def _run(self, spec: ToolSpec, args: dict[str, Any], call_id: str,
                   initiated_by: str, correlation_id: str | None) -> ToolResult:
        timeout = spec.timeout_s or self.settings.tools.default_timeout_s
        ctx = ToolContext(
            correlation_id=correlation_id,
            initiated_by=initiated_by,
            settings=self.settings,
            call_id=call_id,
            workspace_root=self.settings.security.workspace_root,
        )
        try:
            return await asyncio.wait_for(spec.handler(args, ctx), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise ToolTimeoutError(
                f"tool '{spec.name}' exceeded {timeout:.0f}s") from exc
        except (ConfirmationRequiredError, PermissionDeniedError, ToolValidationError,
                JarvisError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolExecutionError(f"{spec.name} failed: {exc}") from exc

    def close(self) -> None:
        self.broker.close()
