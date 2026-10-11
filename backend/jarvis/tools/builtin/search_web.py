"""``search_web`` — web search through a pluggable SearchProvider.

Configuration required (exactly one of):
  * ``tools.search_provider: ddgs``   → uses the `ddgs` package, no API key.
  * ``tools.search_provider: brave``  → needs $BRAVE_SEARCH_API_KEY.

If the chosen provider is unavailable the tool raises ``NotConfiguredError``
instead of returning fabricated results.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from jarvis.config import resolve_secret
from jarvis.errors import NotConfiguredError, ToolExecutionError
from jarvis.logging_setup import get_logger
from jarvis.tools.registry import ToolRegistry
from jarvis.tools.types import PermissionLevel, ToolContext, ToolResult, ToolSpec

log = get_logger("tools.search")


class SearchProvider(Protocol):
    def search(self, query: str, count: int) -> list[dict[str, Any]]: ...


class DDGSearchProvider:
    """DuckDuckGo via the ``ddgs`` package (no API key required)."""

    name = "ddgs"

    def search(self, query: str, count: int) -> list[dict[str, Any]]:
        try:
            from ddgs import DDGS
        except ImportError as exc:  # pragma: no cover - dependency declared
            raise NotConfiguredError(
                "the 'ddgs' package is not installed (pip install ddgs)") from exc
        raw = DDGS().text(query, max_results=count)
        results = []
        for item in raw or []:
            results.append({
                "title": item.get("title", ""),
                "url": item.get("href") or item.get("link") or "",
                "snippet": item.get("body") or item.get("snippet") or "",
            })
        return results


class BraveSearchProvider:
    """Brave Search API — requires ``$BRAVE_SEARCH_API_KEY``."""

    name = "brave"
    endpoint = "https://api.search.brave.com/res/v1/web/search"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def search(self, query: str, count: int) -> list[dict[str, Any]]:
        response = httpx.get(
            self.endpoint,
            params={"q": query, "count": count},
            headers={"X-Subscription-Token": self.api_key, "Accept": "application/json"},
            timeout=15.0,
        )
        if response.status_code == 401:
            raise NotConfiguredError("Brave Search API key rejected (401)")
        if response.status_code == 429:
            raise ToolExecutionError("Brave Search rate limit reached (429)")
        response.raise_for_status()
        items = response.json().get("web", {}).get("results", [])
        return [{
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("description", ""),
        } for item in items]


def build_provider(ctx: ToolContext) -> SearchProvider:
    choice = ctx.settings.tools.search_provider
    if choice == "ddgs":
        return DDGSearchProvider()
    if choice == "brave":
        key = resolve_secret(ctx.settings.tools.brave_api_key_env)
        if not key:
            raise NotConfiguredError(
                f"search_provider=brave requires ${ctx.settings.tools.brave_api_key_env} "
                "in the environment"
            )
        return BraveSearchProvider(key)
    raise NotConfiguredError(f"unknown search provider: {choice}")


async def _search_web(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    query = str(args["query"]).strip()
    if not query:
        raise ToolExecutionError("query is empty")
    count = int(args.get("count", ctx.settings.tools.results_limit))
    provider = build_provider(ctx)

    import asyncio
    try:
        results = await asyncio.to_thread(provider.search, query, count)
    except NotConfiguredError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ToolExecutionError(f"search failed: {exc}") from exc

    return ToolResult.success({"query": query, "provider": provider.name,
                               "count": len(results), "results": results})


SPEC = ToolSpec(
    name="search_web",
    description="Search the web and return titles, URLs and snippets.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 2, "maxLength": 400,
                      "description": "Search query."},
            "count": {"type": "integer", "minimum": 1, "maximum": 10,
                      "description": "Number of results (default 5)."},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    handler=_search_web,
    permission=PermissionLevel.READ,
    risk=15,
    requires_confirmation=False,
    timeout_s=25.0,
    tags=["web", "research"],
)


def register(registry: ToolRegistry) -> None:
    registry.register(SPEC)
