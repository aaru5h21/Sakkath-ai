"""Structured logging for JARVIS.

* JSON lines to ``logs/jarvis.jsonl`` (machine readable, one object per line).
* Human-friendly colored console output.
* Optional mirror of WARNING+ records to connected frontends (via the event bus)
  so the HUD can display live diagnostics during development.

Usage::

    from jarvis.logging_setup import get_logger, configure
    configure(settings)
    log = get_logger(__name__)
    log.info("started", extra={"port": 8765})
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import sys
import time
from pathlib import Path
from typing import Any, Callable

_RESERVED = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "taskName", "message", "asctime",
}

_CLIENT_LOG: Callable[[dict[str, Any]], None] | None = None


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": round(record.created, 3),
            "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created))
                    + f".{int(record.msecs):03d}",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        try:
            return json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):  # pragma: no cover
            return json.dumps({"ts": payload["ts"], "level": payload["level"],
                               "msg": payload["msg"], "logger": payload["logger"]})


class ConsoleFormatter(logging.Formatter):
    COLORS = {
        "DEBUG": "\033[36m", "INFO": "\033[32m", "WARNING": "\033[33m",
        "ERROR": "\033[31m", "CRITICAL": "\033[41m",
    }
    RESET = "\033[0m"

    def __init__(self, use_color: bool = True) -> None:
        super().__init__("%(asctime)s %(levelname)-7s %(name)s | %(message)s", "%H:%M:%S")
        self.use_color = use_color and sys.stderr.isatty()

    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        extras = {k: v for k, v in record.__dict__.items()
                  if k not in _RESERVED and not k.startswith("_")}
        if extras:
            base += " " + " ".join(f"{k}={v}" for k, v in extras.items())
        if self.use_color:
            color = self.COLORS.get(record.levelname, "")
            if color:
                base = f"{color}{base}{self.RESET}"
        return base


class ClientMirrorHandler(logging.Handler):
    """Forwards log records to connected frontends through a callback."""

    def __init__(self, level: int = logging.WARNING) -> None:
        super().__init__(level=level)
        self.setFormatter(JsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        if _CLIENT_LOG is None:
            return
        try:
            payload = json.loads(self.format(record))
            payload.pop("time", None)
            _CLIENT_LOG(payload)
        except Exception:  # pragma: no cover - never let logging break the app
            self.handleError(record)


def set_client_log_sink(sink: Callable[[dict[str, Any]], None] | None) -> None:
    """Install (or remove) the callback used to mirror logs to clients."""
    global _CLIENT_LOG
    _CLIENT_LOG = sink


def configure(settings: Any) -> None:
    """Configure root logging from a :class:`jarvis.config.Settings`."""
    cfg = settings.logging
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    log_path = Path(cfg.json_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        log_path, maxBytes=8 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(JsonFormatter())
    file_handler.setLevel(logging.DEBUG)
    root.addHandler(file_handler)

    if cfg.console:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(ConsoleFormatter())
        console.setLevel(getattr(logging, cfg.console_level.upper(), logging.INFO))
        root.addHandler(console)

    mirror = getattr(settings.ui, "mirror_to_client_logging", False)
    if mirror:
        level = getattr(logging, str(getattr(settings.ui, "log_mirror_level", "WARNING")).upper(),
                        logging.WARNING)
        client = ClientMirrorHandler(level=level)
        client.setLevel(level)
        root.addHandler(client)

    # Our own modules only.
    logging.getLogger("jarvis").setLevel(getattr(logging, cfg.level.upper(), logging.INFO))
    for noisy in ("asyncio", "websockets.server", "websockets.protocol", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name if name.startswith("jarvis") else f"jarvis.{name}")
