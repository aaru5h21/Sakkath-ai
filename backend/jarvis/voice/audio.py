"""Audio frame handling for JARVIS.

Contains:
  * :class:`AudioFrame` — 16-bit PCM mono samples,
  * :class:`RingBuffer` — lock-free-ish FIFO for mic data,
  * :class:`AudioAnalyser` — real RMS/FFT band analysis used by the frontend
    visualization (``audio.frame`` events),
  * :func:`load_audio_dependencies` — lazy import of optional ``sounddevice``.

Optional dependency: ``sounddevice`` (installed in the project venv). All
device I/O is isolated here so the rest of the pipeline is testable without a
microphone.
"""

from __future__ import annotations

import asyncio
import queue
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from jarvis.errors import NotConfiguredError, VoiceError
from jarvis.logging_setup import get_logger

log = get_logger("voice.audio")

# Frequency band edges (Hz) for the 8-band visualizer.
DEFAULT_BAND_EDGES = (80, 160, 320, 640, 1280, 2560, 5120, 10240)


@dataclass(slots=True)
class AudioFrame:
    samples: np.ndarray          # float32 mono, -1..1
    sample_rate: int
    ts: float

    @property
    def duration_ms(self) -> float:
        return 1000.0 * len(self.samples) / self.sample_rate


class RingBuffer:
    """Bounded FIFO of float32 blocks (thread → event loop handoff)."""

    def __init__(self, max_seconds: float = 5.0, sample_rate: int = 16000) -> None:
        self.max_samples = int(max_seconds * sample_rate)
        self._chunks: deque[np.ndarray] = deque()
        self._size = 0

    def push(self, chunk: np.ndarray) -> None:
        self._chunks.append(chunk)
        self._size += len(chunk)
        while self._size > self.max_samples and self._chunks:
            dropped = self._chunks.popleft()
            self._size -= len(dropped)

    def pop_all(self) -> np.ndarray:
        if not self._chunks:
            return np.zeros(0, dtype=np.float32)
        out = np.concatenate(list(self._chunks))
        self._chunks.clear()
        self._size = 0
        return out

    def __len__(self) -> int:
        return self._size


class AudioAnalyser:
    """Computes normalized amplitude, 8 frequency bands and a beat flag.

    Everything returned is in 0..1 (clamped) so the frontend can smooth it
    directly. Beat detection uses a rolling energy average — real signal
    analysis, no randomness.
    """

    def __init__(self, sample_rate: int = 16000,
                 band_edges: tuple[int, ...] = DEFAULT_BAND_EDGES) -> None:
        self.sample_rate = sample_rate
        self.band_edges = band_edges
        self._history: deque[float] = deque(maxlen=40)   # ~1.3 s at 30 Hz
        self._smooth_bands = np.zeros(len(band_edges) + 1, dtype=np.float32)
        self._smooth_rms = 0.0

    def analyse(self, samples: np.ndarray) -> dict[str, Any]:
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if samples.size == 0:
            return {"rms": self._smooth_rms, "bands": self._smooth_bands.tolist(),
                    "beat": 0.0, "beat_detected": False, "volume": self._smooth_rms}

        rms = float(np.sqrt(np.mean(np.square(samples))))
        self._smooth_rms = 0.7 * self._smooth_rms + 0.3 * min(1.0, rms * 6.0)

        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        freqs = np.fft.rfftfreq(len(samples), d=1.0 / self.sample_rate)

        bands = np.zeros(len(self.band_edges) + 1, dtype=np.float32)
        edges = [0, *self.band_edges, self.sample_rate // 2 + 1]
        for i in range(len(edges) - 1):
            mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
            if mask.any():
                bands[i] = float(spectrum[mask].mean())
        peak = float(bands.max()) or 1.0
        bands = np.clip(bands / peak, 0.0, 1.0)
        self._smooth_bands = 0.55 * self._smooth_bands + 0.45 * bands

        energy = float(np.mean(np.square(samples)))
        self._history.append(energy)
        mean_energy = sum(self._history) / len(self._history)
        beat_detected = bool(len(self._history) > 6 and energy > mean_energy * 1.8 and energy > 1e-4)
        beat = 1.0 if beat_detected else max(0.0, min(1.0, energy / (mean_energy + 1e-6) / 3.0))

        return {
            "rms": round(self._smooth_rms, 4),
            "bands": [round(float(b), 4) for b in self._smooth_bands],
            "beat": round(float(beat), 4),
            "beat_detected": beat_detected,
            "volume": round(self._smooth_rms, 4),
        }


class Microphone:
    """Capture loop: sounddevice callback → queue → consumer.

    Raises :class:`NotConfiguredError` when ``sounddevice``/audio hardware is
    unavailable — the voice pipeline then stays disabled instead of pretending.
    """

    def __init__(self, sample_rate: int = 16000, frame_ms: int = 30,
                 device: int | None = None) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms
        self.device = device
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        self._stream: Any = None
        self._overflow = False

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ANN001
        if status:
            self._overflow = True
        mono = indata.mean(axis=1).astype(np.float32) if indata.ndim > 1 else indata.astype(np.float32)
        try:
            self._queue.put_nowait(mono.copy())
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:  # pragma: no cover
                pass

    async def start(self) -> None:
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise NotConfiguredError(
                "microphone input unavailable: install sounddevice "
                f"(pip install sounddevice) — {exc}") from exc
        frame_samples = int(self.sample_rate * self.frame_ms / 1000)
        try:
            self._stream = sd.InputStream(
                samplerate=self.sample_rate, channels=1, dtype="float32",
                blocksize=frame_samples, device=self.device,
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:  # noqa: BLE001 - device errors vary by platform
            raise NotConfiguredError(f"could not open microphone: {exc}") from exc
        log.info("microphone opened", extra={"rate": self.sample_rate,
                                             "device": self.device, "frame_ms": self.frame_ms})

    async def stop(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None

    def read(self, timeout: float = 0.05) -> np.ndarray | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return


class Player:
    """Streaming PCM output.

    Written chunk-by-chunk from the voice pipeline so each 50 ms block can be
    analysed for ``audio.frame`` events in sync with what is actually heard,
    and so barge-in can stop playback mid-sentence.
    """

    def __init__(self, device: int | None = None) -> None:
        self.device = device
        self._stream: Any = None
        self._cancel = asyncio.Event()
        self._sample_rate = 0

    @property
    def playing(self) -> bool:
        return self._stream is not None

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def cancel(self) -> None:
        """Barge-in: drop everything queued and stop writing."""
        self._cancel.set()

    async def open(self, sample_rate: int) -> None:
        await self.close()
        self._cancel.clear()
        self._sample_rate = sample_rate

        def _open():
            import sounddevice as sd

            stream = sd.OutputStream(
                samplerate=sample_rate, channels=1, dtype="float32",
                device=self.device, blocksize=0,
            )
            stream.start()
            return stream

        try:
            self._stream = await asyncio.to_thread(_open)
        except Exception as exc:  # noqa: BLE001
            raise VoiceError(f"could not open audio output: {exc}") from exc

    async def write(self, samples: np.ndarray) -> bool:
        """Write one block; returns False if playback was cancelled."""
        if self._stream is None or self._cancel.is_set():
            return False
        block = np.asarray(samples, dtype=np.float32).reshape(-1, 1)

        def _write() -> None:
            assert self._stream is not None
            self._stream.write(block)

        try:
            await asyncio.to_thread(_write)
        except Exception as exc:  # noqa: BLE001
            log.warning("playback write failed", extra={"error": str(exc)})
            return False
        return not self._cancel.is_set()

    async def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return

        def _close() -> None:
            try:
                stream.stop()
                stream.close()
            except Exception:  # pragma: no cover
                pass

        await asyncio.to_thread(_close)


def audio_error(exc: Exception) -> VoiceError:
    return VoiceError(str(exc))
