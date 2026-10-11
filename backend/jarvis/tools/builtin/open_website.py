"""``open_website`` — open a validated http(s) URL in the default browser.

Security: scheme allow-list + optional domain blocklist. ``javascript:``,
``file:``` and friends are rejected before anything touches the browser.
"""

from __future__ import annotations

import asyncio
import webbrowser
from typing import Any
from urllib.parse import urlparse

from jarvis.errors import ToolExecutionError
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec


def validate_url(url: str, allowed_schemes: list[str], blocked_domains: list[str]) -> str:
    url = url.strip()
    if not url:
        raise ToolExecutionError("url is empty")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in allowed_schemes:
        raise ToolExecutionError(
            f"scheme '{parsed.scheme or '<none>'}' is not allowed "
            f"(allowed: {', '.join(allowed_schemes)})"
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise ToolExecutionError("url has no host")
    for blocked in blocked_domains:
        blocked = blocked.lower()
        if host == blocked or host.endswith("." + blocked):
            raise ToolExecutionError(f"domain '{host}' is blocked by policy")
    return url


async def _open_website(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    url = validate_url(
        str(args["url"]),
        ctx.settings.security.allowed_url_schemes,
        ctx.settings.security.blocked_domains,
    )
    opened = await asyncio.to_thread(webbrowser.open, url, new=2)
    if not opened:
        raise ToolExecutionError("the system browser refused to open the URL")
    return ToolResult.success({"url": url, "opened": True})


SPEC = ToolSpec(
    name="open_website",
    description="Open a web page in the user's default browser.",
    parameters={
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "Absolute http(s) URL, e.g. 'https://example.com'.",
                "minLength": 8,
                "maxLength": 2048,
            }
        },
        "required": ["url"],
        "additionalProperties": False,
    },
    handler=_open_website,
    permission=PermissionLevel.SYSTEM,
    risk=35,                         # model-chosen destinations deserve scrutiny
    requires_confirmation=None,      # derive from risk threshold (config)
    timeout_s=15.0,
    tags=["web", "browser"],
)


def register(registry: ToolRegistry) -> None:
    registry.register(SPEC)
