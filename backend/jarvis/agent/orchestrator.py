"""The reasoning loop: transcript → memory context → LLM → tools → reply.

One utterance, end to end:

    chat.request / voice.utterance
      → assistant.state THINKING
      → memory (recent context + facts + preferences + keyword search)
      → LLM (with tool schemas)
      → tool calls?  executor (validate → permission → confirm → timeout)
      → assistant.state EXECUTING while tools run
      → repeat LLM until it answers
      → memory saved
      → chat.response + assistant.transcript
      → voice.speak  (pipeline sets SPEAKING → IDLE)

Every step logs with the request's correlation id so a single utterance can be
traced through ``logs/jarvis.jsonl``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from jarvis.config import Settings
from jarvis.errors import LLMUnavailableError, NotConfiguredError
from jarvis.events.bus import EventBus
from jarvis.events.types import AssistantState, Event, Topics
from jarvis.llm.base import ChatMessage, LLMProvider, LLMResponse, ToolCall
from jarvis.logging_setup import get_logger
from jarvis.memory.manager import MemoryManager
from jarvis.tools.executor import ACTOR_SYSTEM, ACTOR_USER, ToolExecutor
from jarvis.tools.registry import ToolRegistry
from jarvis.voice.pipeline import VoicePipeline

log = get_logger("agent.orchestrator")

MAX_TOOL_ROUNDS = 4


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        bus: EventBus,
        llm: LLMProvider,
        memory: MemoryManager,
        executor: ToolExecutor,
        registry: ToolRegistry,
        voice: VoicePipeline | None = None,
    ) -> None:
        self.settings = settings
        self.bus = bus
        self.llm = llm
        self.memory = memory
        self.executor = executor
        self.registry = registry
        self.voice = voice
        self.state = AssistantState.IDLE
        self._subs: list[str] = []
        self._busy = False

    # ------------------------------------------------------------------ life
    async def start(self) -> None:
        self._subs.append(self.bus.subscribe(Topics.CHAT_REQUEST, self._on_chat_request,
                                             source="orchestrator"))
        self._subs.append(self.bus.subscribe(Topics.VOICE_UTTERANCE, self._on_voice_utterance,
                                             source="orchestrator"))
        log.info("orchestrator ready", extra={"tools": len(self.registry)})

    async def stop(self) -> None:
        for sub in self._subs:
            self.bus.unsubscribe(sub)
        self._subs.clear()

    # -------------------------------------------------------------- inbound
    async def _on_chat_request(self, event: Event) -> None:
        text = str(event.data.get("text", "")).strip()
        if not text:
            return
        await self.handle(text, source=str(event.data.get("source", "text")),
                          correlation_id=event.correlation_id or event.event_id)

    async def _on_voice_utterance(self, event: Event) -> None:
        text = str(event.data.get("text", "")).strip()
        if not text:
            return
        await self.handle(text, source="voice",
                          correlation_id=event.correlation_id or event.event_id)

    # ------------------------------------------------------------ main flow
    async def handle(self, text: str, *, source: str = "text",
                     correlation_id: str | None = None) -> str:
        cid = correlation_id or f"req-{int(time.time() * 1000)}"
        if self._busy:
            await self.bus.publish(Topics.ASSISTANT_TRANSCRIPT, {
                "role": "assistant",
                "text": "I'm still working on the previous request.",
                "final": True, "error": "busy",
            }, source="orchestrator", correlation_id=cid)
            return ""
        self._busy = True
        started = time.monotonic()
        log.info("request received", extra={"correlation_id": cid, "source": source,
                                            "text": text[:200]})

        try:
            reply = await self._run(text, source, cid)
        except NotConfiguredError as exc:
            log.warning("request not configured", extra={"correlation_id": cid,
                                                         "reason": exc.message})
            reply = f"Configuration required: {exc.message}"
            await self._set_state(AssistantState.ERROR)
        except LLMUnavailableError as exc:
            log.warning("LLM unavailable", extra={"correlation_id": cid,
                                                  "reason": exc.message})
            reply = f"I can't reach the language model right now ({exc.message})."
            await self._set_state(AssistantState.ERROR)
        except Exception as exc:  # noqa: BLE001
            log.error("request failed", extra={"correlation_id": cid}, exc_info=True)
            reply = "Something went wrong while handling that request; see the logs."
            await self._set_state(AssistantState.ERROR)
        finally:
            self._busy = False

        await self.bus.publish(Topics.CHAT_RESPONSE, {
            "text": reply, "source": source,
            "duration_s": round(time.monotonic() - started, 3),
        }, source="orchestrator", correlation_id=cid)

        if reply:
            await self._speak(reply, cid)
        log.info("request finished", extra={"correlation_id": cid,
                                            "duration_s": round(time.monotonic() - started, 3)})
        return reply

    # ---------------------------------------------------------- the LLM loop
    async def _run(self, text: str, source: str, cid: str) -> str:
        await self._set_state(AssistantState.THINKING)

        # --- memory: short-term context, explicit facts, preferences, search
        history = await self.memory.recent_context()
        facts_text = await self.memory.facts_text()
        preferences = await self.memory.get_preferences()
        search_text = ""
        if any(len(w) > 3 for w in text.split()):
            search_text = await self.memory.search_text(text, limit=5)

        await self.memory.remember_turn("user", text, metadata={"source": source})

        system = self._build_system_prompt(facts_text, preferences, search_text)

        messages: list[ChatMessage] = [ChatMessage(role="system", content=system)]
        messages.extend(ChatMessage(role=t["role"], content=t["content"]) for t in history)
        messages.append(ChatMessage(role="user", content=text))

        tools = self.registry.llm_schemas()
        final_text = ""

        for round_no in range(MAX_TOOL_ROUNDS):
            response = await self.llm.chat(messages, tools=tools)
            log.info("llm round complete", extra={
                "correlation_id": cid, "round": round_no,
                "tool_calls": [tc.name for tc in response.tool_calls],
                "finish": response.finish_reason,
                "usage": response.usage,
            })

            if not response.wants_tools:
                final_text = (response.text or "").strip()
                break

            messages.append(ChatMessage(role="assistant",
                                        content=response.text or None,
                                        tool_calls=response.tool_calls))
            await self._set_state(AssistantState.EXECUTING)
            for call in response.tool_calls:
                tool_text = await self._execute_tool(call, cid, source)
                messages.append(ChatMessage(role="tool", content=tool_text,
                                            tool_call_id=call.id,
                                            name=call.name))
            await self._set_state(AssistantState.THINKING)
        else:
            final_text = ("I reached the tool-call limit before finishing. "
                          "Try rephrasing with a more specific request.")

        if not final_text:
            final_text = "The model returned an empty response."

        await self.memory.remember_turn("assistant", final_text,
                                        metadata={"source": source})
        await self.bus.publish(Topics.ASSISTANT_TRANSCRIPT, {
            "role": "assistant", "text": final_text, "final": True,
        }, source="orchestrator", correlation_id=cid)
        return final_text

    async def _execute_tool(self, call: ToolCall, cid: str, source: str) -> str:
        """Run one tool call and return text for the LLM (never raw exceptions)."""
        log.info("tool call requested", extra={
            "correlation_id": cid, "tool": call.name, "tool_args": call.arguments})
        # The user initiated this request; the model only proposes the action.
        actor = ACTOR_USER if source in {"text", "voice"} else ACTOR_SYSTEM
        result = await self.executor.execute(
            call.name,
            call.arguments,
            initiated_by=actor,
            correlation_id=cid,
        )
        return result.as_text()

    # -------------------------------------------------------------- outputs
    async def _speak(self, text: str, cid: str) -> None:
        if self.voice is not None and self.voice.available:
            await self.bus.publish(Topics.VOICE_SPEAK, {"text": text},
                                   source="orchestrator", correlation_id=cid)
            return
        # No audio path: settle back to IDLE so the UI doesn't hang in THINKING.
        await self._set_state(AssistantState.IDLE)

    async def _set_state(self, state: str) -> None:
        if state == self.state:
            return
        self.state = state
        await self.bus.publish(Topics.ASSISTANT_STATE, {"state": state},
                               source="orchestrator")

    # ---------------------------------------------------------------- prompt
    def _build_system_prompt(self, facts: str, preferences: dict[str, str],
                             search: str) -> str:
        parts = [self.settings.llm.system_prompt,
                 f"Current time: {time.strftime('%Y-%m-%d %H:%M:%S')}."]
        if preferences:
            pref = "\n".join(f"- {k}: {v}" for k, v in sorted(preferences.items()))
            parts.append(f"User preferences:\n{pref}")
        if facts:
            parts.append(facts)
        if search:
            parts.append(f"Potentially relevant memories:\n{search}")
        parts.append(
            "When a task requires a tool, call it. Prefer one tool call per turn. "
            "Do not claim an action happened unless the tool result says OK."
        )
        return "\n\n".join(parts)
