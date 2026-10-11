"""Smoothing, debouncing and swipe detection for hand tracking.

Separating these from the controller keeps the logic pure and unit-testable —
no camera, no MediaPipe.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Deque


class EMA:
    """Exponential moving average with a fixed smoothing factor (0..1).

    alpha closer to 1 → more responsive, closer to 0 → smoother.
    """

    def __init__(self, alpha: float = 0.35, initial: float | None = None) -> None:
        if not 0.0 < alpha <= 1.0:
            raise ValueError("alpha must be in (0, 1]")
        self.alpha = alpha
        self.value: float | None = initial if initial is not None else None

    def update(self, sample: float) -> float:
        if self.value is None:
            self.value = float(sample)
        else:
            self.value += self.alpha * (float(sample) - self.value)
        return self.value

    def reset(self) -> None:
        self.value = None

    def get(self, default: float = 0.0) -> float:
        return default if self.value is None else self.value


class DebouncedEmitter:
    """Per-event cooldowns so noise cannot spam the bus."""

    def __init__(self, default_cooldown_s: float = 0.6,
                 cooldowns: dict[str, float] | None = None) -> None:
        self.default_cooldown_s = default_cooldown_s
        self.cooldowns = dict(cooldowns or {})
        self._last: dict[str, float] = {}

    def allow(self, name: str, now: float) -> bool:
        cooldown = self.cooldowns.get(name, self.default_cooldown_s)
        last = self._last.get(name)
        if last is not None and (now - last) < cooldown:
            return False
        self._last[name] = now
        return True

    def reset(self) -> None:
        self._last.clear()


@dataclass(slots=True)
class SwipeEvent:
    direction: str            # SWIPE_LEFT | SWIPE_RIGHT | SWIPE_UP | SWIPE_DOWN
    delta: tuple[float, float]
    duration_s: float


class SwipeDetector:
    """Detects swipes from palm-position history.

    Coordinates are normalized 0..1 image space (or NDC — only deltas matter).
    A swipe needs a displacement ≥ ``threshold`` inside ``max_duration_s``,
    with the dominant axis defining direction, and fires at most once per
    ``cooldown_s``.
    """

    def __init__(self, threshold: float = 0.22, window_s: float = 0.45,
                 max_duration_s: float = 0.9, cooldown_s: float = 0.7) -> None:
        self.threshold = threshold
        self.window_s = window_s
        self.max_duration_s = max_duration_s
        self.cooldown_s = cooldown_s
        self._history: Deque[tuple[float, float, float]] = deque()
        self._last_fire = 0.0

    def reset(self) -> None:
        self._history.clear()

    def feed(self, x: float, y: float, now: float) -> SwipeEvent | None:
        self._history.append((x, y, now))
        while self._history and now - self._history[0][2] > self.window_s:
            self._history.popleft()

        if len(self._history) < 3 or (now - self._last_fire) < self.cooldown_s:
            return None

        x0, y0, t0 = self._history[0]
        x1, y1, t1 = self._history[-1]
        dx, dy = x1 - x0, y1 - y0
        duration = t1 - t0
        if duration < 0.06 or duration > self.max_duration_s:
            return None

        if abs(dx) >= self.threshold and abs(dx) >= abs(dy):
            direction = "SWIPE_RIGHT" if dx > 0 else "SWIPE_LEFT"
        elif abs(dy) >= self.threshold:
            direction = "SWIPE_UP" if dy < 0 else "SWIPE_DOWN"   # image y grows down
        else:
            return None

        self._last_fire = now
        self._history.clear()
        return SwipeEvent(direction=direction, delta=(dx, dy), duration_s=duration)
