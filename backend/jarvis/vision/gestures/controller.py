"""GestureController: camera → MediaPipe HandLandmarker → classified, smoothed
events published on the JARVIS event bus.

It never performs system actions itself: it only emits high-level
``gesture.event`` / ``hand.cursor`` messages. Anything dangerous would have to
be wired up separately (and gated by the tool executor's confirmation flow).

Optional dependencies: ``opencv-python``, ``mediapipe`` (both in the project
venv) and ``models/hand_landmarker.task``. When unavailable the controller
publishes ``camera.state`` with a reason and stays stopped.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from jarvis.config import Settings
from jarvis.errors import VisionError
from jarvis.events.bus import EventBus
from jarvis.events.types import Topics
from jarvis.logging_setup import get_logger
from jarvis.vision.gestures.classifier import (
    GESTURE_FIST,
    GESTURE_NONE,
    GESTURE_OPEN_PALM,
    GESTURE_PINCH,
    GESTURE_POINT,
    GestureClassifier,
    GestureFrame,
)
from jarvis.vision.gestures.landmarks import Point
from jarvis.vision.gestures.smoothing import DebouncedEmitter, EMA, SwipeDetector

log = get_logger("vision.gestures")


def to_ndc(x: float, y: float, mirror: bool) -> tuple[float, float]:
    """Image coords (0..1, y down) → normalized device coords (−1..1, y up)."""
    if mirror:
        x = 1.0 - x
    return (x * 2.0 - 1.0, 1.0 - y * 2.0)


class GestureController:
    def __init__(self, settings: Settings, bus: EventBus) -> None:
        self.settings = settings.vision
        self.bus = bus
        self.classifier = GestureClassifier()
        self.cursor_x = EMA(alpha=0.35)
        self.cursor_y = EMA(alpha=0.35)
        self.debounce = DebouncedEmitter(
            default_cooldown_s=0.7,
            cooldowns={GESTURE_OPEN_PALM: 1.0, GESTURE_FIST: 1.0, GESTURE_POINT: 0.4},
        )
        self.swipes = SwipeDetector()
        self.available = False
        self.unavailable_reason: str | None = None

        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._capture: Any = None
        self._landmarker: Any = None
        self._was_pinching = False
        self._active_gesture = GESTURE_NONE
        self._lost_frames = 0
        self._hand_lost = True     # no hand announced yet
        self._last_cursor_ts = 0.0
        self._abandon_open = False  # set when a camera-open attempt timed out

    # ------------------------------------------------------------------ life
    async def start(self) -> None:
        if not self.settings.enabled:
            self.unavailable_reason = "vision.enabled = false in config"
            await self._publish_state("stopped", reason=self.unavailable_reason)
            return
        try:
            timeout = self.settings.camera_open_timeout_s
            self._abandon_open = False
            open_camera = asyncio.to_thread(self._open_camera)
            if timeout and timeout > 0:
                await asyncio.wait_for(open_camera, timeout=timeout)
            else:
                await open_camera
            await asyncio.to_thread(self._open_landmarker)
        except asyncio.TimeoutError:
            self._abandon_open = True   # tell the stuck thread to release if it opens
            self.unavailable_reason = (
                f"camera did not open within {self.settings.camera_open_timeout_s:.0f}s")
            await self._publish_state("error", reason=self.unavailable_reason)
            log.warning("gesture tracking unavailable",
                        extra={"reason": self.unavailable_reason})
            await asyncio.to_thread(self._release_all)
            return
        except VisionError as exc:
            self.unavailable_reason = exc.message
            await self._publish_state("error", reason=exc.message)
            log.warning("gesture tracking unavailable", extra={"reason": exc.message})
            await asyncio.to_thread(self._release_all)
            return

        self.available = True
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="gesture-loop")
        await self._publish_state("running")
        log.info("gesture tracking started", extra={
            "camera": self.settings.camera_index, "model": self.settings.model_path})

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await asyncio.to_thread(self._release_all)
        was_available = self.available
        self.available = False
        if was_available:
            await self._publish_state("stopped")

    async def preload(self) -> None:
        """Warm the MediaPipe landmarker model so the first CAM enable is
        faster. Does not open the camera (no capture LED). Best-effort."""
        if self._landmarker is not None:
            return
        try:
            await asyncio.to_thread(self._open_landmarker)
            log.info("gesture model preloaded")
        except VisionError as exc:
            log.info("gesture preload skipped", extra={"reason": exc.message})
        except Exception as exc:  # noqa: BLE001
            log.warning("gesture preload failed", extra={"reason": str(exc)})

    # ------------------------------------------------------------- hardware
    def _open_camera(self) -> None:
        try:
            import cv2
        except ImportError as exc:
            raise VisionError(
                "opencv-python is required for camera input (pip install opencv-python)"
            ) from exc

        capture = None
        for backend_filter in (None, getattr(cv2, "CAP_DSHOW", None),
                               getattr(cv2, "CAP_ANY", None)):
            try:
                cap = cv2.VideoCapture(self.settings.camera_index,
                                       backend_filter if backend_filter is not None else cv2.CAP_ANY)
            except Exception:  # noqa: BLE001
                continue
            if cap.isOpened():
                capture = cap
                break
            cap.release()
        if capture is None:
            raise VisionError(f"could not open camera index {self.settings.camera_index}")

        capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.settings.width)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.settings.height)
        capture.set(cv2.CAP_PROP_FPS, self.settings.max_fps)
        if self._abandon_open:
            # The attempt already timed out; don't leak a live device.
            capture.release()
            return
        self._capture = capture

    def _open_landmarker(self) -> None:
        if self._landmarker is not None:   # already preloaded
            return
        model = Path(self.settings.model_path)
        if not model.is_file():
            raise VisionError(
                f"hand-landmarker model not found at {model}. Download it with:\n"
                "  curl -L -o backend/models/hand_landmarker.task "
                "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
                "hand_landmarker/float16/latest/hand_landmarker.task"
            )
        try:
            from mediapipe.tasks.python import vision as mp_vision
            from mediapipe.tasks.python.core.base_options import BaseOptions
        except ImportError as exc:
            raise VisionError("mediapipe is required (pip install mediapipe)") from exc

        options = mp_vision.HandLandmarkerOptions(
            base_options=BaseOptions(model_asset_path=str(model)),
            running_mode=mp_vision.RunningMode.VIDEO,
            num_hands=self.settings.num_hands,
            min_hand_detection_confidence=self.settings.min_detection_confidence,
            min_tracking_confidence=self.settings.min_tracking_confidence,
        )
        self._landmarker = mp_vision.HandLandmarker.create_from_options(options)

    def _release_all(self) -> None:
        if self._capture is not None:
            try:
                self._capture.release()
            except Exception:  # pragma: no cover
                pass
            self._capture = None
        if self._landmarker is not None:
            try:
                self._landmarker.close()
            except Exception:  # pragma: no cover
                pass
            self._landmarker = None

    # ------------------------------------------------------------ main loop
    async def _loop(self) -> None:
        import cv2

        period = 1.0 / max(1, self.settings.max_fps)
        last_seen = time.monotonic()
        while self._running:
            if self._capture is None:
                break
            started = time.monotonic()
            ok, frame = await asyncio.to_thread(self._capture.read)
            if not ok or frame is None:
                await asyncio.sleep(0.05)
                continue

            try:
                result = await asyncio.to_thread(self._detect, frame, int(started * 1000))
            except Exception:  # noqa: BLE001
                log.error("hand detection failed", exc_info=True)
                await asyncio.sleep(period)
                continue

            hands = getattr(result, "hand_landmarks", None) or []
            if hands:
                last_seen = time.monotonic()
                self._lost_frames = 0
                self._hand_lost = False
                await self._process_hand(hands[0], result)
            else:
                self._lost_frames += 1
                if self._lost_frames == 15 and not self._hand_lost:
                    await self._on_hand_lost()
                if time.monotonic() - last_seen > 3.0:
                    self.cursor_x.reset()
                    self.cursor_y.reset()

            elapsed = time.monotonic() - started
            if elapsed < period:
                await asyncio.sleep(period - elapsed)

    def _detect(self, frame: Any, timestamp_ms: int) -> Any:
        import cv2
        import mediapipe as mp

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        return self._landmarker.detect_for_video(image, timestamp_ms)

    # ---------------------------------------------------------- hand → events
    async def _process_hand(self, hand: Any, result: Any) -> None:
        now = time.monotonic()
        landmarks: list[Point] = [(lm.x, lm.y, lm.z) for lm in hand]

        handedness = "Right"
        categories = getattr(result, "handedness", None)
        if categories and categories[0]:
            label = categories[0][0].category_name or "Right"
            # MediaPipe assumes an un-mirrored image; in a mirrored (selfie)
            # view the reported side is swapped.
            handedness = ("Left" if label == "Right" else "Right") \
                if self.settings.mirror else label

        frame = self.classifier.classify(landmarks, handedness=handedness)

        ndc_x, ndc_y = to_ndc(frame.palm[0], frame.palm[1], self.settings.mirror)
        sx = self.cursor_x.update(ndc_x)
        sy = self.cursor_y.update(ndc_y)

        if now - self._last_cursor_ts >= 1.0 / 30.0:
            self._last_cursor_ts = now
            await self.bus.publish(Topics.HAND_CURSOR, {
                "x": round(sx, 4), "y": round(sy, 4),
                "raw_x": round(ndc_x, 4), "raw_y": round(ndc_y, 4),
                "confidence": round(frame.confidence, 3),
                "pinching": frame.pinching,
                "handedness": handedness,
            }, source="vision")

        await self._emit_pinch(frame, now)
        await self._emit_static_gesture(frame, now)

        swipe = self.swipes.feed(ndc_x, ndc_y, now)
        if swipe is not None:
            await self.bus.publish(Topics.GESTURE_EVENT, {
                "name": swipe.direction,
                "data": {"delta": [round(swipe.delta[0], 4), round(swipe.delta[1], 4)],
                         "duration_s": round(swipe.duration_s, 3)},
            }, source="vision")
            log.debug("swipe", extra={"direction": swipe.direction})

    async def _emit_pinch(self, frame: GestureFrame, now: float) -> None:
        if frame.pinching and not self._was_pinching:
            await self._emit("PINCH_START", {"distance": round(frame.pinch, 3)})
        elif frame.pinching and self._was_pinching:
            # streamed while held; frontend interpolates between updates
            await self.bus.publish(Topics.GESTURE_EVENT, {
                "name": "PINCH_MOVE",
                "data": {"distance": round(frame.pinch, 3),
                         "palm": [round(frame.palm[0], 4), round(frame.palm[1], 4)]},
            }, source="vision")
        elif not frame.pinching and self._was_pinching:
            await self._emit("PINCH_END", {"distance": round(frame.pinch, 3)})
        self._was_pinching = frame.pinching

    async def _emit_static_gesture(self, frame: GestureFrame, now: float) -> None:
        if frame.gesture in (GESTURE_NONE, GESTURE_PINCH):
            if frame.gesture == GESTURE_NONE and self._active_gesture not in (
                    GESTURE_NONE, GESTURE_PINCH):
                previous, self._active_gesture = self._active_gesture, GESTURE_NONE
                if self.debounce.allow(f"{previous}_END", now):
                    await self.bus.publish(Topics.GESTURE_EVENT,
                                           {"name": f"{previous}_END", "data": {}},
                                           source="vision")
            return

        if frame.gesture != self._active_gesture and self.debounce.allow(frame.gesture, now):
            self._active_gesture = frame.gesture
            await self.bus.publish(Topics.GESTURE_EVENT, {
                "name": frame.gesture,
                "data": {"palm": [round(frame.palm[0], 4), round(frame.palm[1], 4)],
                         "count": frame.count,
                         "orientation_deg": round(frame.orientation_deg, 1),
                         "handedness": frame.handedness},
            }, source="vision")
            log.debug("gesture", extra={"gesture": frame.gesture})

    async def _emit(self, name: str, data: dict[str, Any]) -> None:
        await self.bus.publish(Topics.GESTURE_EVENT, {"name": name, "data": data},
                               source="vision")

    async def _on_hand_lost(self) -> None:
        self._hand_lost = True
        self.classifier.reset()
        self.debounce.reset()
        self.swipes.reset()
        self._was_pinching = False
        self._active_gesture = GESTURE_NONE
        had_cursor = self.cursor_x.value is not None
        self.cursor_x.reset()
        self.cursor_y.reset()
        if had_cursor:
            await self._emit("HAND_LOST", {})
            await self.bus.publish(Topics.HAND_CURSOR,
                                   {"x": 0.0, "y": 0.0, "confidence": 0.0,
                                    "pinching": False}, source="vision")

    async def _publish_state(self, state: str, reason: str | None = None) -> None:
        payload: dict[str, Any] = {"state": state, "available": self.available}
        if reason:
            payload["reason"] = reason
        await self.bus.publish(Topics.CAMERA_STATE, payload, source="vision")
