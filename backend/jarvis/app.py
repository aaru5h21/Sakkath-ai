"""Composition root: builds every module and wires them through the event bus.

This is the *only* place that knows about all modules. Everything else talks
through :class:`jarvis.events.bus.EventBus` or narrow façades.
"""

from __future__ import annotations

import asyncio
import inspect
import signal
from pathlib import Path
from typing import Any

from jarvis.agent.orchestrator import Orchestrator
from jarvis.config import Settings, redact
from jarvis.errors import JarvisError, NotConfiguredError
from jarvis.events.bus import EventBus
from jarvis.events.types import AssistantState, Topics
from jarvis.llm import build_provider
from jarvis.logging_setup import get_logger
from jarvis.memory import MemoryManager, MemoryPolicy, SQLiteMemoryStore
from jarvis.memory.tools import register_memory_tools
from jarvis.tools import ToolExecutor, ToolRegistry
from jarvis.tools.builtin import register_builtin_tools
from jarvis.transport.server import WSServer
from jarvis.vision import GestureController
from jarvis.voice import VoicePipeline

log = get_logger("app")


class JarvisApp:
    """Owns the lifecycle of every subsystem."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.bus = EventBus()
        self.server = WSServer(settings, self.bus)
        self.registry = ToolRegistry()
        self.executor: ToolExecutor | None = None
        self.memory: MemoryManager | None = None
        self.llm: Any = None
        self.voice: VoicePipeline | None = None
        self.gestures: GestureController | None = None
        self.orchestrator: Orchestrator | None = None
        self._shutdown = asyncio.Event()
        self._started = False
        self._warmup: list[asyncio.Task[Any]] = []

    # ------------------------------------------------------------------ build
    async def start(self) -> None:
        log.info("starting JARVIS", extra={"config": redact(self.settings)})

        # 1. tools -------------------------------------------------------
        register_builtin_tools(self.registry)
        self.executor = ToolExecutor(self.registry, self.bus, self.settings)

        # 2. memory ------------------------------------------------------
        store = SQLiteMemoryStore(self.settings.memory.path)
        policy = MemoryPolicy(store_sensitive=self.settings.memory.store_sensitive)
        self.memory = MemoryManager(store, policy, self.settings, self.bus)
        await self.memory.startup()
        register_memory_tools(self.registry, self.memory)
        self.server.tool_executor = self.executor     # read-only HUD telemetry
        self.server.tool_registry = self.registry

        # 3. LLM ---------------------------------------------------------
        self.llm = build_provider(self.settings, self.bus)
        try:
            await self.llm.start()
        except NotConfiguredError as exc:
            # Not fatal: the app still serves the UI and reports the problem
            # per request instead of pretending a model is connected.
            log.warning("LLM not configured", extra={"reason": exc.message})

        # 4. voice + vision (both optional, both self-reporting) ----------
        self.voice = VoicePipeline(self.settings, self.bus)
        await self.voice.start()
        self.gestures = GestureController(self.settings, self.bus)
        await self.gestures.start()

        # Warm the optional STT/TTS/hand models in the background (off the event
        # loop) so the first MIC/CAM toggle is instant instead of waiting tens of
        # seconds for model loading. Best-effort and safe when a subsystem is
        # already running (their preload() short-circuits).
        self._warmup = [
            asyncio.create_task(self.voice.preload(), name="voice-preload"),
            asyncio.create_task(self.gestures.preload(), name="vision-preload"),
        ]

        # 5. orchestrator -------------------------------------------------
        self.orchestrator = Orchestrator(
            self.settings, self.bus, self.llm, self.memory,
            self.executor, self.registry, self.voice,
        )
        await self.orchestrator.start()

        # 6. transport ---------------------------------------------------
        await self.server.start()

        # 7. shutdown hooks ---------------------------------------------
        self.bus.subscribe(Topics.SYSTEM_SHUTDOWN, self._on_shutdown_event,
                           source="app")
        self.bus.subscribe(Topics.VOICE_TOGGLE, self._on_voice_toggle,
                           source="app")
        self.bus.subscribe(Topics.VISION_TOGGLE, self._on_vision_toggle,
                           source="app")
        self._install_signal_handlers()

        self._started = True
        await self.bus.publish(Topics.SYSTEM_STARTUP, {
            "tools": self.registry.names(),
            "voice": self.voice.available,
            "vision": self.gestures.available,
            "llm": self.llm.describe(),
            "port": self.settings.server.port,
        }, source="app")
        log.info("JARVIS ready", extra={
            "port": self.settings.server.port,
            "tools": len(self.registry),
            "voice_enabled": self.voice.available,
            "vision_enabled": self.gestures.available,
        })

    # ---------------------------------------------------------------- shutdown
    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()

        def _handle(name: str) -> None:
            try:
                loop.call_soon_threadsafe(self.request_shutdown, name)
            except RuntimeError:  # pragma: no cover - loop already closed
                pass

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _handle, f"signal {sig.name}")
            except (NotImplementedError, RuntimeError):  # pragma: no cover - Windows
                try:
                    signal.signal(sig, lambda _s, _f, _n="signal": _handle(_n))
                except (ValueError, OSError):
                    pass

    def request_shutdown(self, reason: str = "unknown") -> None:
        if not self._shutdown.is_set():
            log.info("shutdown requested", extra={"reason": reason})
            self._shutdown.set()

    async def _on_shutdown_event(self, event: Any) -> None:
        self.request_shutdown(str(event.data.get("reason", "bus")))

    async def _on_voice_toggle(self, event: Any) -> None:
        """Runtime enable/disable of the voice pipeline from the HUD."""
        if self.voice is None:
            return
        want_on = bool(event.data.get("on", True))
        if want_on:
            # Arming the mic = push-to-talk: the next utterance is accepted
            # even if the wake word isn't heard (the main thing that made the
            # voice path feel dead on noisy mics).
            self.settings.voice.enabled = True
            if not self.voice.available:
                # STT/TTS models can take a long time to load cold; tell the
                # HUD immediately so the button reflects the in-progress state.
                await self.bus.publish(Topics.VOICE_STATE,
                                       {"state": "STARTING", "available": False},
                                       source="app")
                await self.voice.start()
            self.voice.open_conversation()
        elif not want_on and (self.voice.available or self.voice._running):
            await self.voice.stop()
        await self.bus.publish(Topics.VOICE_STATE,
                               {"state": "IDLE", "available": self.voice.available},
                               source="app")

    async def _on_vision_toggle(self, event: Any) -> None:
        """Runtime enable/disable of camera + hand tracking from the HUD."""
        if self.gestures is None:
            return
        want_on = bool(event.data.get("on", True))
        if want_on:
            self.settings.vision.enabled = True
            if not self.gestures.available:
                # Camera + model load can take many seconds cold; give the HUD
                # immediate feedback that the request was accepted.
                await self.bus.publish(Topics.CAMERA_STATE,
                                       {"state": "starting", "available": False},
                                       source="app")
                await self.gestures.start()
        elif self.gestures.available or self.gestures._running:
            await self.gestures.stop()
        await self.bus.publish(Topics.CAMERA_STATE,
                               {"state": "running" if self.gestures.available
                                else "stopped",
                                "available": self.gestures.available},
                               source="app")

    async def wait(self) -> None:
        await self._shutdown.wait()

    async def stop(self) -> None:
        """Ordered, graceful teardown — every step is best-effort."""
        if not self._started:
            return
        log.info("shutting down")
        for task in self._warmup:
            task.cancel()
        self._warmup.clear()
        try:
            await self.bus.publish(Topics.ASSISTANT_STATE,
                                   {"state": AssistantState.IDLE}, source="app")
        except Exception:  # pragma: no cover
            pass

        steps: list[tuple[str, Any]] = [
            ("server", self.server.stop),
            ("voice", self.voice.stop if self.voice else None),
            ("gestures", self.gestures.stop if self.gestures else None),
            ("orchestrator", self.orchestrator.stop if self.orchestrator else None),
            ("llm", self.llm.close if self.llm else None),
            ("executor", self.executor.close if self.executor else None),
            ("memory", self.memory.shutdown if self.memory else None),
        ]
        for name, step in steps:
            if step is None:
                continue
            try:
                outcome = step()
                if inspect.isawaitable(outcome):
                    await outcome
            except Exception:  # noqa: BLE001 - teardown must continue
                log.error(f"error while stopping {name}", exc_info=True)
        self._started = False
        log.info("shutdown complete")


def frontend_available(settings: Settings) -> bool:
    root = Path(settings.server.frontend_dir)
    return (root / "index.html").is_file()
