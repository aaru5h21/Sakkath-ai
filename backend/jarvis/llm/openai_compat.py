"""OpenAI-compatible chat-completions provider.

Works against:
  * OpenAI            → ``base_url=https://api.openai.com/v1`` + ``$OPENAI_API_KEY``
  * Ollama            → ``base_url=http://127.0.0.1:11434/v1``  (no key needed)
  * LM Studio / vLLM  → their local ``/v1`` endpoints

Configuration required: ``llm.base_url``, ``llm.model`` and the API key named by
``llm.api_key_env`` for remote endpoints. Local endpoints without a key work
out of the box; remote endpoints without a key raise ``NotConfiguredError``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import urlparse

import httpx

from jarvis.config import Settings, resolve_secret
from jarvis.errors import LLMError, LLMUnavailableError, NotConfiguredError
from jarvis.events.bus import EventBus
from jarvis.events.types import Topics
from jarvis.llm.base import ChatMessage, LLMProvider, LLMResponse, ToolCall
from jarvis.logging_setup import get_logger

log = get_logger("llm")

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0"}
_RETRY_STATUS = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 3
_BACKOFF_BASE_S = 0.8


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, settings: Settings, bus: EventBus | None = None) -> None:
        self.settings = settings.llm
        self.bus = bus
        self._client: httpx.AsyncClient | None = None
        self._api_key: str | None = None

    # ------------------------------------------------------------------ life
    async def start(self) -> None:
        host = urlparse(self.settings.base_url).hostname or ""
        key = resolve_secret(self.settings.api_key_env)
        if not key and host not in _LOCAL_HOSTS:
            raise NotConfiguredError(
                f"LLM access requires ${self.settings.api_key_env} "
                f"(base_url={self.settings.base_url}). "
                "Set it in your environment, or point llm.base_url at a local "
                "OpenAI-compatible server such as Ollama."
            )
        self._api_key = key
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        self._client = httpx.AsyncClient(
            base_url=self.settings.base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(self.settings.timeout_s, connect=10.0),
        )
        log.info("llm provider ready", extra={
            "base_url": self.settings.base_url, "model": self.settings.model,
            "key": "set" if key else "none(local)",
        })

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------ chat
    async def chat(
        self,
        messages: list[ChatMessage],
        tools: list[dict[str, Any]] | None = None,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        if self._client is None:
            raise LLMUnavailableError("LLM provider was not started (call start())")

        payload: dict[str, Any] = {
            "model": self.settings.model,
            "messages": [m.to_api() for m in messages],
            "temperature": self.settings.temperature if temperature is None else temperature,
            "max_tokens": self.settings.max_tokens if max_tokens is None else max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        try:
            response = await self._post_with_retry(payload)
        except httpx.TimeoutException as exc:
            raise LLMUnavailableError(
                f"LLM request timed out after {self.settings.timeout_s:.0f}s") from exc
        except httpx.HTTPError as exc:
            raise LLMUnavailableError(f"LLM endpoint unreachable: {exc}") from exc

        if response.status_code in {401, 403}:
            raise LLMError("LLM credentials rejected — check the API key")
        if response.status_code == 404:
            raise LLMError(f"model '{self.settings.model}' not found at "
                           f"{self.settings.base_url}")
        if response.status_code == 429:
            detail = _error_message(response)
            raise LLMUnavailableError(
                f"LLM rate limited or out of quota (429){detail}")
        if response.status_code >= 500:
            raise LLMUnavailableError(f"LLM server error ({response.status_code})")
        if response.status_code >= 400:
            raise LLMError(f"LLM request failed ({response.status_code}): "
                           f"{response.text[:400]}")

        try:
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
        except (ValueError, KeyError, IndexError) as exc:
            raise LLMError(f"unexpected LLM response shape: {exc}") from exc

        tool_calls: list[ToolCall] = []
        for raw in message.get("tool_calls") or []:
            function = raw.get("function") or {}
            raw_args = function.get("arguments") or "{}"
            try:
                arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(arguments, dict):
                    arguments = {"_": arguments}
            except json.JSONDecodeError:
                arguments = {}
                log.warning("tool call had invalid JSON arguments",
                            extra={"tool": function.get("name")})
            tool_calls.append(ToolCall(
                id=str(raw.get("id") or f"call_{len(tool_calls)}"),
                name=str(function.get("name") or ""),
                arguments=arguments,
                extra=raw.get("extra_content") or None,
            ))

        return LLMResponse(
            text=message.get("content") or "",
            tool_calls=tool_calls,
            finish_reason=str(choice.get("finish_reason") or "stop"),
            usage=body.get("usage") or {},
            model=str(body.get("model") or self.settings.model),
        )

    async def _post_with_retry(self, payload: dict[str, Any]) -> httpx.Response:
        """POST with backoff on transient provider errors (429/5xx)."""
        assert self._client is not None
        delay = _BACKOFF_BASE_S
        last: httpx.Response | None = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            last = await self._client.post("/chat/completions", json=payload)
            if last.status_code not in _RETRY_STATUS or attempt == _MAX_ATTEMPTS:
                return last
            retry_after = last.headers.get("retry-after")
            try:
                wait = float(retry_after) if retry_after else delay
            except ValueError:
                wait = delay
            wait = min(max(wait, 0.0), 10.0)
            log.warning("llm transient error — retrying", extra={
                "status": last.status_code, "attempt": attempt, "wait_s": round(wait, 2)})
            await asyncio.sleep(wait)
            delay *= 2
        assert last is not None
        return last

    def describe(self) -> dict[str, Any]:
        return {"provider": self.name, "base_url": self.settings.base_url,
                "model": self.settings.model}


def _error_message(response: httpx.Response) -> str:
    """Best-effort extraction of a provider error message for user-facing text."""
    try:
        body = response.json()
        msg = None
        if isinstance(body, dict):
            msg = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else None
            msg = msg or body.get("message")
        if msg:
            return f": {str(msg)[:300]}"
    except Exception:  # noqa: BLE001 - body may not be JSON
        pass
    return ""


def build_provider(settings: Settings, bus: EventBus | None = None) -> LLMProvider:
    if settings.llm.provider == "openai_compat":
        return OpenAICompatProvider(settings, bus)
    raise NotConfiguredError(f"unknown llm.provider: {settings.llm.provider}")
