"""``take_screenshot`` — capture the screen into the JARVIS workspace.

Sensitive (the screen may contain anything): ``requires_confirmation=True``
so the user always approves a capture.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from jarvis.errors import ToolExecutionError
from jarvis.tools.builtin._util import ensure_workspace_subdir
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec


async def _take_screenshot(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    try:
        from PIL import ImageGrab
    except ImportError as exc:  # pragma: no cover - dependency declared
        raise ToolExecutionError("Pillow is required for screenshots (pip install pillow)") from exc

    monitor = str(args.get("monitor", "all"))

    def _capture():
        if monitor == "primary":
            return ImageGrab.grab(bbox=None, all_screens=False)
        return ImageGrab.grab(all_screens=True)

    try:
        image = await asyncio.to_thread(_capture)
    except Exception as exc:  # noqa: BLE001 - includes OS "no desktop" errors
        raise ToolExecutionError(f"screen capture failed: {exc}") from exc

    out_dir = ensure_workspace_subdir(ctx.workspace_root or ".", "screenshots")
    filename = f"screenshot_{time.strftime('%Y%m%d_%H%M%S')}.png"
    path = out_dir / filename
    try:
        await asyncio.to_thread(image.save, str(path), "PNG")
    except OSError as exc:
        raise ToolExecutionError(f"could not write screenshot: {exc}") from exc

    return ToolResult.success({
        "path": str(path),
        "filename": filename,
        "size": list(image.size),
        "monitor": monitor,
    })


SPEC = ToolSpec(
    name="take_screenshot",
    description="Capture the screen and save it as a PNG in the JARVIS workspace.",
    parameters={
        "type": "object",
        "properties": {
            "monitor": {"type": "string", "enum": ["all", "primary"],
                        "description": "'all' (default) or 'primary' display."},
        },
        "required": [],
        "additionalProperties": False,
    },
    handler=_take_screenshot,
    permission=PermissionLevel.SYSTEM,
    risk=50,
    requires_confirmation=True,      # always ask before capturing the screen
    timeout_s=20.0,
    tags=["vision", "privacy"],
)


def register(registry: ToolRegistry) -> None:
    registry.register(SPEC)
