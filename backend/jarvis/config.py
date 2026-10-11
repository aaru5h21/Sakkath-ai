"""Layered configuration for JARVIS.

Precedence (later wins):
  1. built-in defaults
  2. ``config/jarvis.yaml`` (non-secret values)
  3. environment variables  ``JARVIS_<SECTION>__<KEY>``  (e.g. ``JARVIS_SERVER__PORT``)
  4. CLI overrides passed to :func:`load_settings`

Secrets (API keys, tokens) are **never** read from yaml — only from environment
variables, resolved lazily by :func:`resolve_secret`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from jarvis.errors import ConfigError

BACKEND_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = BACKEND_ROOT / "config" / "jarvis.yaml"
DEFAULT_ENV_PATH = BACKEND_ROOT / ".env"


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765
    serve_frontend: bool = True
    frontend_dir: str = str(BACKEND_ROOT.parent / "frontend")
    max_clients: int = 8
    # Enabling this when binding to a non-loopback address requires a token.
    require_token_when_public: bool = True
    auth_timeout_s: float = 10.0


class SecurityConfig(BaseModel):
    api_token_env: str = "JARVIS_API_TOKEN"
    allow_unauthenticated_localhost: bool = True
    # Domains that open_website / search_web are never allowed to open.
    blocked_domains: list[str] = Field(default_factory=list)
    allowed_url_schemes: list[str] = Field(default_factory=lambda: ["http", "https"])
    # Directory that file-adjacent tools may touch.
    workspace_root: str = str(Path.home() / "JarvisWorkspace")
    # Risk level at which confirmation is mandatory.
    auto_confirm_below_risk: int = 20


class LLMConfig(BaseModel):
    provider: Literal["openai_compat"] = "openai_compat"
    # Works with OpenAI, Azure-compatible gateways, Ollama, LM Studio, vLLM, ...
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key_env: str = "OPENAI_API_KEY"
    temperature: float = 0.4
    max_tokens: int = 1024
    timeout_s: float = 60.0
    max_history_tokens_hint: int = 3000
    system_prompt: str = (
        "You are JARVIS, the user's personal AI assistant.\n"
        "Personality:\n"
        "- Calm, intelligent, precise, professional, and helpful.\n"
        "- Slightly witty and dry, but never over-enthusiastic or gushing.\n"
        "Speech:\n"
        "- Short and natural; do not repeat the user's question back.\n"
        "- Explain complicated things clearly, in plain terms.\n"
        "- Use formal language when the situation calls for it.\n"
        "Behavior:\n"
        "- Ask for confirmation before dangerous or destructive actions.\n"
        "- Never pretend an action succeeded if it did not; if a tool failed, say so plainly.\n"
        "- Admit uncertainty honestly instead of guessing.\n"
        "- Prioritize the user's safety above convenience."
    )


class MemoryConfig(BaseModel):
    backend: Literal["sqlite"] = "sqlite"
    path: str = str(BACKEND_ROOT / "data" / "jarvis.db")
    short_term_turns: int = 12
    retention_days: int = 365
    # Privacy: sensitive content is redacted unless explicitly enabled.
    store_sensitive: bool = False
    search_limit: int = 8


class ToolConfig(BaseModel):
    confirmation_timeout_s: float = 45.0
    default_timeout_s: float = 15.0
    # Applications that open_application is allowed to launch: name -> argv list.
    applications: dict[str, list[str]] = Field(
        default_factory=lambda: {
            "notepad": ["notepad.exe"],
            "calculator": ["calc.exe"],
            "explorer": ["explorer.exe"],
            "chrome": ["chrome.exe"],
            "edge": ["msedge.exe"],
            "firefox": ["firefox.exe"],
        }
    )
    search_provider: Literal["ddgs", "brave"] = "ddgs"
    brave_api_key_env: str = "BRAVE_SEARCH_API_KEY"
    results_limit: int = 5


class VoiceConfig(BaseModel):
    enabled: bool = False
    sample_rate: int = 16000
    frame_ms: int = 30
    input_device: int | None = None
    output_device: int | None = None
    wake_words: list[str] = Field(default_factory=lambda: ["jarvis", "hey jarvis"])
    require_wake_word: bool = True
    # Voice activity detection
    vad_energy_threshold: float = 0.012
    vad_silence_ms: int = 700
    speech_min_ms: int = 250
    max_utterance_ms: int = 15000
    barge_in: bool = True
    # Providers: raising NotConfiguredError when misconfigured is intentional.
    stt_provider: Literal["openai_whisper", "faster_whisper"] = "openai_whisper"
    stt_model: str = "whisper-1"
    faster_whisper_model: str = "base.en"
    tts_provider: Literal["pyttsx3", "edge_tts"] = "pyttsx3"
    tts_voice: str = "en-US-GuyNeural"
    tts_rate: str = "+0%"
    audio_analysis_rate_hz: float = 30.0


class VisionConfig(BaseModel):
    enabled: bool = False
    camera_index: int = 0
    width: int = 640
    height: int = 480
    max_fps: int = 30
    model_path: str = str(BACKEND_ROOT / "models" / "hand_landmarker.task")
    num_hands: int = 2
    min_detection_confidence: float = 0.5
    min_tracking_confidence: float = 0.5
    mirror: bool = True
    # Abort opening the camera if the driver hangs (some Windows backends block
    # forever when no device is present). 0 disables the timeout.
    camera_open_timeout_s: float = 20.0


class UIConfig(BaseModel):
    # How often audio.frame events are sent while audio is playing.
    audio_frame_hz: float = 30.0
    hand_cursor_hz: float = 30.0
    mirror_to_client_logging: bool = True
    log_mirror_level: str = "WARNING"


class LoggingConfig(BaseModel):
    level: str = "INFO"
    json_file: str = str(BACKEND_ROOT / "logs" / "jarvis.jsonl")
    console: bool = True
    console_level: str = "INFO"
    capture_uvicorn: bool = True


class Settings(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    tools: ToolConfig = Field(default_factory=ToolConfig)
    voice: VoiceConfig = Field(default_factory=VoiceConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    ui: UIConfig = Field(default_factory=UIConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)

    @field_validator("server", mode="after")
    @classmethod
    def _check_public_binding(cls, server: ServerConfig) -> ServerConfig:
        return server


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _env_overrides(prefix: str = "JARVIS_") -> dict[str, Any]:
    """Translate ``JARVIS_SECTION__KEY=value`` into nested dicts."""
    out: dict[str, Any] = {}
    for raw_key, raw_value in os.environ.items():
        if not raw_key.startswith(prefix) or "__" not in raw_key:
            continue
        path = raw_key[len(prefix):].lower().split("__")
        node: dict[str, Any] = {}
        cursor = node
        for part in path[:-1]:
            cursor[part] = {}
            cursor = cursor[part]
        cursor[path[-1]] = _coerce(raw_value)
        out = _deep_merge(out, node)
    return out


def _coerce(value: str) -> Any:
    lowered = value.strip().lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if lowered in {"null", "none"}:
        return None
    try:
        if "." in lowered:
            return float(lowered)
        return int(lowered)
    except ValueError:
        return value


def load_settings(
    config_path: str | os.PathLike[str] | None = None,
    overrides: dict[str, Any] | None = None,
) -> Settings:
    """Build a validated :class:`Settings` object from all config layers."""
    _load_dotenv()
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    data: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:  # pragma: no cover - malformed file
            raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError(f"Config root of {path} must be a mapping")
        data = _deep_merge(data, loaded)
    elif config_path:
        raise ConfigError(f"Config file not found: {path}")

    data = _deep_merge(data, _env_overrides())
    if overrides:
        data = _deep_merge(data, overrides)
    data = _drop_empties(data)

    try:
        settings = Settings.model_validate(data)
    except ValidationError as exc:
        raise ConfigError("Configuration validation failed", detail=exc.errors()) from exc

    _validate_security(settings)
    return settings


def _load_dotenv() -> None:
    """Load ``backend/.env`` into the environment once (does not override existing vars)."""
    global _DOTENV_LOADED
    if _DOTENV_LOADED:
        return
    _DOTENV_LOADED = True
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover - optional dependency
        return
    if DEFAULT_ENV_PATH.exists():
        load_dotenv(DEFAULT_ENV_PATH, override=False)
    # also honour a .env in the current working directory, if different
    try:
        cwd_env = Path.cwd() / ".env"
        if cwd_env.exists() and cwd_env.resolve() != DEFAULT_ENV_PATH.resolve():
            load_dotenv(cwd_env, override=False)
    except OSError:  # pragma: no cover
        pass


_DOTENV_LOADED = False


def _drop_empties(data: dict[str, Any]) -> dict[str, Any]:
    """Treat ``""`` in yaml as "use the built-in default" for path-like keys."""
    out: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, dict):
            nested = {k: v for k, v in value.items() if v != ""}
            out[key] = nested
        elif value != "":
            out[key] = value
    return out


def _validate_security(settings: Settings) -> None:
    host = settings.server.host
    public = host not in {"127.0.0.1", "localhost", "::1", ""}
    token = resolve_secret(settings.security.api_token_env)
    if (
        public
        and settings.server.require_token_when_public
        and not token
    ):
        raise ConfigError(
            f"server.host={host} is publicly reachable: set "
            f"${settings.security.api_token_env} or bind to 127.0.0.1."
        )


def resolve_secret(env_name: str) -> str | None:
    """Read a secret from the environment. Never reads yaml."""
    value = os.environ.get(env_name, "").strip()
    return value or None


def redact(settings: Settings) -> dict[str, Any]:
    """Settings as a dict with any secret-looking values masked (for logging)."""
    dump = settings.model_dump()
    dump["llm"]["api_key"] = "***" if resolve_secret(settings.llm.api_key_env) else None
    dump["security"]["api_token"] = "***" if resolve_secret(settings.security.api_token_env) else None
    return dump
