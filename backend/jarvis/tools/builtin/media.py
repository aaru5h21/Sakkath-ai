"""``control_media`` — global media keys (play/pause, next, volume).

Windows: ``user32.keybd_event`` with the standard VK_MEDIA_* codes — no shell,
no injected text. Other platforms raise ``NotConfiguredError`` until a
platform adapter is added (see ``MediaBackend``).
"""

from __future__ import annotations

import sys
from typing import Any

from jarvis.errors import NotConfiguredError, ToolExecutionError
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec

# Virtual-key codes (Windows SDK winuser.h)
VK = {
    "media_play_pause": 0xB3,
    "media_next": 0xB1,
    "media_previous": 0xB0,
    "volume_up": 0xAE,
    "volume_down": 0xAD,
    "volume_mute": 0xAF,
}

_STEP_ACTIONS = {"volume_up", "volume_down"}


def _press_windows(vk: int, repeat: int = 1) -> int:
    import ctypes

    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    for _ in range(max(1, min(repeat, 20))):
        user32.keybd_event(vk, 0, 0, 0)           # key down
        user32.keybd_event(vk, 0, 0x0002, 0)      # KEYEVENTF_KEYUP
    return repeat


async def _control_media(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    action = str(args["action"])
    if action not in VK:
        raise ToolExecutionError(f"unknown media action: {action}")

    if sys.platform != "win32":
        raise NotConfiguredError(
            f"control_media action '{action}' has no backend for {sys.platform}; "
            "add a MediaBackend implementation for this platform"
        )

    count = int(args.get("steps", 1)) if action in _STEP_ACTIONS else 1
    import asyncio
    presses = await asyncio.to_thread(_press_windows, VK[action], count)
    return ToolResult.success({"action": action, "pressed": presses, "platform": sys.platform})


SPEC = ToolSpec(
    name="control_media",
    description=(
        "Control global media playback and volume: play/pause, next track, "
        "previous track, volume up/down, mute."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["media_play_pause", "media_next", "media_previous",
                         "volume_up", "volume_down", "volume_mute"],
                "description": "The media key to send.",
            },
            "steps": {
                "type": "integer", "minimum": 1, "maximum": 10,
                "description": "How many volume steps (volume_up/volume_down only).",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    handler=_control_media,
    permission=PermissionLevel.SYSTEM,
    risk=25,
    requires_confirmation=False,
    timeout_s=10.0,
    tags=["desktop", "media"],
)


def register(registry: ToolRegistry) -> None:
    registry.register(SPEC)
