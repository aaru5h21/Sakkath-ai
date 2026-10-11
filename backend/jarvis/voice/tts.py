"""Text-to-speech providers.

  * ``pyttsx3``  (default) — offline, uses the OS speech engine (SAPI5 on
    Windows). No network, no API key.
  * ``edge_tts`` — neural voices over the network; needs the ``edge-tts``
    package **and** an ffmpeg binary to decode the returned MP3.

Providers return float32 mono samples + sample rate, which the Player streams
and the AudioAnalyser turns into ``audio.frame`` events.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import wave
from pathlib import Path
from typing import Protocol

import numpy as np

from jarvis.config import Settings
from jarvis.errors import NotConfiguredError, VoiceError
from jarvis.logging_setup import get_logger

log = get_logger("voice.tts")


class TTSProvider(Protocol):
    name: str
    sample_rate: int

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]: ...

    async def close(self) -> None: ...


class Pyttsx3TTS:
    """Offline OS text-to-speech (Windows SAPI5 / macOS say / espeak)."""

    name = "pyttsx3"
    sample_rate = 22050

    def __init__(self, rate: int = 180, voice: str | None = None) -> None:
        self.rate = rate
        self.voice = voice
        self._lock = asyncio.Lock()

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        text = text.strip()
        if not text:
            raise VoiceError("cannot synthesize empty text")

        def _speak(path: str) -> None:
            import pyttsx3

            engine = pyttsx3.init()
            try:
                engine.setProperty("rate", self.rate)
                if self.voice:
                    for v in engine.getProperty("voices"):
                        if self.voice.lower() in (v.id or "").lower() or \
                           self.voice.lower() in (v.name or "").lower():
                            engine.setProperty("voice", v.id)
                            break
                engine.save_to_file(text, path)
                engine.runAndWait()
            finally:
                try:
                    engine.stop()
                except Exception:  # pragma: no cover
                    pass

        async with self._lock:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = tmp.name
            try:
                await asyncio.to_thread(_speak, tmp_path)
                samples, rate = await asyncio.to_thread(_read_wav, tmp_path)
            finally:
                Path(tmp_path).unlink(missing_ok=True)
        return samples, rate

    async def close(self) -> None:
        """Nothing to release — each synthesize() creates and stops its own engine."""


class EdgeTTS:
    """Microsoft Edge neural voices (network). Requires ffmpeg for MP3 decode."""

    name = "edge_tts"
    sample_rate = 24000

    def __init__(self, voice: str = "en-US-GuyNeural", rate: str = "+0%") -> None:
        self.voice = voice
        self.rate = rate

    async def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        text = text.strip()
        if not text:
            raise VoiceError("cannot synthesize empty text")
        try:
            import edge_tts
        except ImportError as exc:
            raise NotConfiguredError("edge-tts is not installed (pip install edge-tts)") from exc

        if shutil.which("ffmpeg") is None:
            raise NotConfiguredError(
                "voice.tts_provider=edge_tts needs an ffmpeg binary on PATH to decode "
                "audio; use voice.tts_provider=pyttsx3 for offline speech"
            )

        communicate = edge_tts.Communicate(text, self.voice, rate=self.rate)
        chunks: list[bytes] = []
        try:
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio":
                    chunks.append(chunk["data"])
        except Exception as exc:  # noqa: BLE001
            raise VoiceError(f"edge-tts synthesis failed: {exc}") from exc
        if not chunks:
            raise VoiceError("edge-tts returned no audio")
        mp3 = b"".join(chunks)
        return await asyncio.to_thread(_decode_mp3, mp3)

    async def close(self) -> None:
        """No persistent resources (each synthesize() streams independently)."""


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _read_wav(path: str) -> tuple[np.ndarray, int]:
    with wave.open(path, "rb") as wav:
        rate = wav.getframerate()
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        raw = wav.readframes(wav.getnframes())
    if width != 2:
        raise VoiceError(f"unsupported WAV sample width: {width}")
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def _decode_mp3(payload: bytes) -> tuple[np.ndarray, int]:
    import subprocess

    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "f32le",
         "-ac", "1", "-ar", "24000", "pipe:1"],
        input=payload, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise VoiceError(f"ffmpeg decode failed: {proc.stderr.decode(errors='ignore')[:200]}")
    samples = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if samples.size == 0:
        raise VoiceError("ffmpeg produced no audio")
    return samples, 24000


def build_tts(settings: Settings) -> TTSProvider:
    provider = settings.voice.tts_provider
    if provider == "pyttsx3":
        try:
            import pyttsx3  # noqa: F401
        except ImportError as exc:
            raise NotConfiguredError("pyttsx3 is not installed (pip install pyttsx3)") from exc
        return Pyttsx3TTS()
    if provider == "edge_tts":
        return EdgeTTS(settings.voice.tts_voice, settings.voice.tts_rate)
    raise NotConfiguredError(f"unknown voice.tts_provider: {provider}")
