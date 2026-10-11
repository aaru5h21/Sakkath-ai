"""Tool registry, executor pipeline, permissions and confirmation flow."""

import asyncio

import pytest

from jarvis.errors import ToolValidationError
from jarvis.events.types import Topics
from jarvis.tools.executor import (
    ACTOR_ASSISTANT,
    ACTOR_SYSTEM,
    ACTOR_USER,
    ToolExecutor,
)
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import (
    PermissionLevel,
    ToolResult,
    ToolSpec,
)


def _spec(name, *, handler, permission=PermissionLevel.READ, risk=10,
          confirm=None, params=None):
    return ToolSpec(
        name=name,
        description=f"test tool {name}",
        parameters=params or {
            "type": "object", "properties": {}, "required": [],
            "additionalProperties": False,
        },
        handler=handler,
        permission=permission,
        risk=risk,
        requires_confirmation=confirm,
    )


async def _ok(args, ctx):
    return ToolResult.success({"echo": args})


async def test_registry_dedup_and_lookup():
    reg = ToolRegistry()
    reg.register(_spec("alpha", handler=_ok))
    assert reg.has("alpha") and reg.names() == ["alpha"]
    with pytest.raises(ToolValidationError):
        reg.register(_spec("alpha", handler=_ok))
    reg.register(_spec("alpha", handler=_ok), replace=True)   # allowed now
    with pytest.raises(Exception):
        reg.get("missing")


async def test_read_tool_runs_for_assistant(bus, settings):
    reg = ToolRegistry()
    reg.register(_spec("read_it", handler=_ok))
    ex = ToolExecutor(reg, bus, settings)
    result = await ex.execute("read_it", {}, initiated_by=ACTOR_ASSISTANT)
    assert result.ok and result.data == {"echo": {}}
    ex.close()


async def test_system_tool_denied_for_assistant(bus, settings):
    reg = ToolRegistry()
    reg.register(_spec("launch", handler=_ok, permission=PermissionLevel.SYSTEM, risk=30))
    ex = ToolExecutor(reg, bus, settings)
    denied = await ex.execute("launch", {}, initiated_by=ACTOR_ASSISTANT)
    assert not denied.ok and "requires initiator" in denied.error
    allowed = await ex.execute("launch", {}, initiated_by=ACTOR_USER)
    assert allowed.ok
    ex.close()


async def test_validation_rejects_bad_args(bus, settings):
    reg = ToolRegistry()
    params = {
        "type": "object",
        "properties": {"count": {"type": "integer"}},
        "required": ["count"],
        "additionalProperties": False,
    }
    reg.register(_spec("counted", handler=_ok, params=params))
    ex = ToolExecutor(reg, bus, settings)
    missing = await ex.execute("counted", {}, initiated_by=ACTOR_USER)
    assert not missing.ok and "invalid arguments" in missing.error
    wrong = await ex.execute("counted", {"count": "x"}, initiated_by=ACTOR_USER)
    assert not wrong.ok
    ok = await ex.execute("counted", {"count": 3}, initiated_by=ACTOR_USER)
    assert ok.ok
    ex.close()


async def test_confirmation_approved(bus, settings):
    reg = ToolRegistry()
    reg.register(_spec("risky", handler=_ok, risk=90, confirm=True))
    ex = ToolExecutor(reg, bus, settings)

    async def approve(event):
        await bus.publish(Topics.TOOL_CONFIRMED, {
            "call_id": event.data["call_id"], "approved": True,
        })

    bus.subscribe(Topics.TOOL_PENDING, approve)
    result = await ex.execute("risky", {}, initiated_by=ACTOR_SYSTEM)
    assert result.ok
    ex.close()


async def test_confirmation_denied_and_timeout(bus, settings):
    settings.tools.confirmation_timeout_s = 0.2
    reg = ToolRegistry()
    reg.register(_spec("risky2", handler=_ok, risk=90, confirm=True))
    ex = ToolExecutor(reg, bus, settings)

    # no responder → fail-closed after timeout
    result = await ex.execute("risky2", {}, initiated_by=ACTOR_SYSTEM)
    assert not result.ok and "not confirmed" in result.error

    # explicit deny
    async def deny(event):
        await bus.publish(Topics.TOOL_CONFIRMED, {
            "call_id": event.data["call_id"], "approved": False,
        })

    bus.subscribe(Topics.TOOL_PENDING, deny)
    result2 = await ex.execute("risky2", {}, initiated_by=ACTOR_SYSTEM)
    assert not result2.ok
    ex.close()


async def test_tool_timeout_is_reported(bus, settings):
    async def slow(args, ctx):
        await asyncio.sleep(1.0)
        return ToolResult.success({})

    spec = _spec("slowpoke", handler=slow)
    spec.timeout_s = 0.1
    reg = ToolRegistry()
    reg.register(spec)
    ex = ToolExecutor(reg, bus, settings)
    result = await ex.execute("slowpoke", {}, initiated_by=ACTOR_USER)
    assert not result.ok and "exceeded" in result.error
    ex.close()


async def test_builtin_system_info_runs_read_only(bus, settings):
    from jarvis.tools.builtin import register_builtin_tools

    reg = ToolRegistry()
    register_builtin_tools(reg)
    ex = ToolExecutor(reg, bus, settings)
    result = await ex.execute("get_system_information", {}, initiated_by=ACTOR_ASSISTANT)
    assert result.ok
    assert "hostname" in result.data and "system" in result.data
    ex.close()
