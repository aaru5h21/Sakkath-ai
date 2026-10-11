"""Voice activity detection.

``EnergyVAD`` is always available (pure NumPy, hysteresis + hangover).
``WebRTCVAD`` wraps the optional ``webrtcvad`` package when installed.
Both expose the same state machine so the pipeline doesn't care.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np


@dataclass(slots=True)
class VADUpdate:
    level: float            # RMS of the frame, 0..1-ish
    in_speech: bool         # currently inside an utterance
    started: bool           # frame where the utterance began
    ended: bool             # frame where the utterance ended (silence hangover)
    rejected: bool          # speech shorter than speech_min_ms


class Vad(Protocol):
    def process(self, frame: np.ndarray) -> VADUpdate: ...
    def reset(self) -> None: ...


class EnergyVAD:
    """Energy threshold VAD with hangover and minimum-duration filtering."""

    def __init__(self, threshold: float = 0.012, silence_ms: int = 700,
                 speech_min_ms: int = 250, frame_ms: int = 30) -> None:
        self.threshold = threshold
        self.silence_ms = silence_ms
        self.speech_min_ms = speech_min_ms
        self.frame_ms = frame_ms
        self._in_speech = False
        self._speech_ms = 0
        self._silence_ms = 0
        self._started = False

    def reset(self) -> None:
        self._in_speech = False
        self._speech_ms = 0
        self._silence_ms = 0
        self._started = False

    def process(self, frame: np.ndarray) -> VADUpdate:
        frame = np.asarray(frame, dtype=np.float32).reshape(-1)
        level = float(np.sqrt(np.mean(np.square(frame)))) if frame.size else 0.0
        is_loud = level >= self.threshold

        started = ended = rejected = False

        if not self._in_speech:
            if is_loud:
                self._in_speech = True
                self._speech_ms = self.frame_ms
                self._silence_ms = 0
                started = True
            return VADUpdate(level, False, started, False, False)

        # inside speech
        if is_loud:
            self._speech_ms += self.frame_ms
            self._silence_ms = 0
            return VADUpdate(level, True, False, False, False)

        self._silence_ms += self.frame_ms
        if self._silence_ms >= self.silence_ms:
            self._in_speech = False
            too_short = self._speech_ms < self.speech_min_ms
            rejected = too_short
            self._speech_ms = 0
            self._silence_ms = 0
            ended = not too_short
            return VADUpdate(level, False, False, ended, rejected)

        return VADUpdate(level, True, False, False, False)


class WebRTCVAD:
    """Wrapper around ``webrtcvad`` (optional dependency), same interface."""

    def __init__(self, aggressiveness: int = 2, frame_ms: int = 30,
                 silence_ms: int = 700, speech_min_ms: int = 250,
                 sample_rate: int = 16000) -> None:
        try:
            import webrtcvad  # type: ignore
        except ImportError as exc:  # pragma: no cover - optional
            raise ImportError("webrtcvad is not installed") from exc
        if frame_ms not in (10, 20, 30):
            raise ValueError("webrtcvad supports 10/20/30 ms frames")
        self._vad = webrtcvad.Vad(aggressiveness)
        self.frame_ms = frame_ms
        self.silence_ms = silence_ms
        self.speech_min_ms = speech_min_ms
        self.sample_rate = sample_rate
        self._in_speech = False
        self._speech_ms = 0
        self._silence_ms = 0

    def reset(self) -> None:
        self._in_speech = False
        self._speech_ms = 0
        self._silence_ms = 0

    def process(self, frame: np.ndarray) -> VADUpdate:
        pcm = np.clip(np.asarray(frame, dtype=np.float32).reshape(-1), -1, 1)
        pcm16 = (pcm * 32767).astype(np.int16).tobytes()
        level = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
        try:
            is_speech = bool(self._vad.is_speech(pcm16, self.sample_rate))
        except Exception:  # pragma: no cover
            is_speech = level >= 0.012

        started = ended = rejected = False
        if not self._in_speech:
            if is_speech:
                self._in_speech = True
                self._speech_ms = self.frame_ms
                self._silence_ms = 0
                started = True
            return VADUpdate(level, False, started, False, False)

        if is_speech:
            self._speech_ms += self.frame_ms
            self._silence_ms = 0
            return VADUpdate(level, True, False, False, False)

        self._silence_ms += self.frame_ms
        if self._silence_ms >= self.silence_ms:
            self._in_speech = False
            rejected = self._speech_ms < self.speech_min_ms
            completed = not rejected
            self._speech_ms = 0
            self._silence_ms = 0
            return VADUpdate(level, False, False, completed, rejected)
        return VADUpdate(level, True, False, False, False)


def build_vad(sample_rate: int, frame_ms: int, energy_threshold: float,
              silence_ms: int, speech_min_ms: int) -> Vad:
    """Prefer webrtcvad when installed, otherwise the energy VAD."""
    try:
        return WebRTCVAD(frame_ms=frame_ms, silence_ms=silence_ms,
                         speech_min_ms=speech_min_ms, sample_rate=sample_rate)
    except (ImportError, ValueError):
        return EnergyVAD(threshold=energy_threshold, silence_ms=silence_ms,
                         speech_min_ms=speech_min_ms, frame_ms=frame_ms)
