"""Speech-to-text providers.

Configuration required:
  * ``voice.stt_provider = openai_whisper`` (default) → needs ``$OPENAI_API_KEY``
    and network access to ``llm.base_url/audio/transcriptions``.
  * ``voice.stt_provider = faster_whisper`` → local model, needs
    ``pip install faster-whisper`` (downloads a model on first run).

If the selected provider is unavailable the pipeline reports
``NotConfiguredError`` instead of returning fake transcripts.
"""

from __future__ import annotations

import asyncio
import io
import threading
from typing import Any, Protocol

import numpy as np

from jarvis.config import Settings, resolve_secret
from jarvis.errors import NotConfiguredError, VoiceError
from jarvis.logging_setup import get_logger

log = get_logger("voice.stt")

# Whisper weights are expensive to load (and downloaded on first use). Cache the
# loaded model per configuration so mic toggles and re-enables reuse it instead
# of paying the load cost again.
_WHISPER_CACHE: dict[tuple[str, str, str], Any] = {}
_WHISPER_LOCK = threading.Lock()


def load_whisper_model(model_size: str, device: str = "auto",
                       compute_type: str = "int8") -> Any:
    """Load (or reuse) a ``faster_whisper.WhisperModel``. Blocking — call in a thread."""
    from faster_whisper import WhisperModel

    key = (model_size, device, compute_type)
    model = _WHISPER_CACHE.get(key)
    if model is not None:
        return model
    with _WHISPER_LOCK:
        model = _WHISPER_CACHE.get(key)
        if model is None:
            model = WhisperModel(model_size, device=device, compute_type=compute_type)
            _WHISPER_CACHE[key] = model
    return model


class STTProvider(Protocol):
    name: str

    async def transcribe(self, samples: np.ndarray, sample_rate: int) -> str: ...

    async def close(self) -> None: ...


def _to_pcm16_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    """Encode float32 mono (-1..1) as 16-bit PCM WAV in memory."""
    import wave

    pcm = np.clip(np.asarray(samples, dtype=np.float32).reshape(-1), -1.0, 1.0)
    pcm16 = (pcm * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm16.tobytes())
    return buffer.getvalue()


class OpenAIWhisperSTT:
    """Whisper via an OpenAI-compatible ``/audio/transcriptions`` endpoint."""

    name = "openai_whisper"

    def __init__(self, base_url: str, api_key: str | None, model: str,
                 timeout_s: float = 60.0) -> None:
        import httpx

        headers = {"Content-Type": "application/json"} if not api_key else \
            {"Authorization": f"Bearer {api_key}"}
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(timeout_s, connect=10.0),
        )
        self.model = model

    async def transcribe(self, samples: np.ndarray, sample_rate: int) -> str:
        import httpx

        wav = _to_pcm16_wav(samples, sample_rate)
        try:
            response = await self._client.post(
                "/audio/transcriptions",
                files={"file": ("audio.wav", wav, "audio/wav")},
                data={"model": self.model, "language": "en"},
            )
        except httpx.HTTPError as exc:
            raise VoiceError(f"transcription request failed: {exc}") from exc
        if response.status_code in {401, 403}:
            raise NotConfiguredError("speech-to-text credentials rejected — check API key")
        if response.status_code >= 400:
            raise VoiceError(f"transcription failed ({response.status_code}): "
                             f"{response.text[:300]}")
        try:
            return str(response.json().get("text", "")).strip()
        except ValueError as exc:
            raise VoiceError("transcription returned non-JSON response") from exc

    async def close(self) -> None:
        await self._client.aclose()


class FasterWhisperSTT:
    """Local Whisper via ``faster-whisper`` (no API key, no network)."""

    name = "faster_whisper"

    def __init__(self, model_size: str = "base.en") -> None:
        try:
            import faster_whisper  # noqa: F401
        except ImportError as exc:
            raise NotConfiguredError(
                "faster-whisper is not installed (pip install faster-whisper)") from exc
        self._model = load_whisper_model(model_size)

    async def transcribe(self, samples: np.ndarray, sample_rate: int) -> str:
        import faster_whisper  # noqa: F401 - ensures package present

        def _run() -> str:
            segments, _info = self._model.transcribe(
                np.asarray(samples, dtype=np.float32),
                language="en",
                vad_filter=False,   # Silero VAD pulls in onnxruntime, which
                                    # segfaults on some CPUs at import time;
                                    # our own PipelineVAD already segments speech
                beam_size=1,
            )
            return " ".join(seg.text.strip() for seg in segments).strip()

        return await asyncio.to_thread(_run)

    async def close(self) -> None:
        self._model = None  # type: ignore[assignment]


def build_stt(settings: Settings) -> STTProvider:
    provider = settings.voice.stt_provider
    if provider == "faster_whisper":
        return FasterWhisperSTT(settings.voice.faster_whisper_model)
    if provider == "openai_whisper":
        from urllib.parse import urlparse

        base = settings.llm.base_url
        host = urlparse(base).hostname or ""
        key = resolve_secret(settings.llm.api_key_env)
        if not key and host not in {"127.0.0.1", "localhost", "::1"}:
            raise NotConfiguredError(
                f"voice.stt_provider=openai_whisper requires "
                f"${settings.llm.api_key_env}. Set voice.stt_provider=faster_whisper "
                "for offline transcription."
            )
        return OpenAIWhisperSTT(base, key, settings.voice.stt_model,
                                timeout_s=settings.llm.timeout_s)
    raise NotConfiguredError(f"unknown voice.stt_provider: {provider}")
