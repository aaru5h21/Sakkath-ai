"""``python -m jarvis`` — entry point.

Examples::

    python -m jarvis
    python -m jarvis --port 9000 --log-level DEBUG
    python -m jarvis --no-voice --no-vision
    python -m jarvis --print-config
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from jarvis.app import JarvisApp, frontend_available
from jarvis.config import load_settings, redact
from jarvis.errors import ConfigError, JarvisError
from jarvis.logging_setup import configure, get_logger


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="jarvis", description="JARVIS assistant backend")
    parser.add_argument("--config", help="path to jarvis.yaml")
    parser.add_argument("--host", help="override server.host")
    parser.add_argument("--port", type=int, help="override server.port")
    parser.add_argument("--log-level", help="override logging.level (DEBUG/INFO/...)")
    parser.add_argument("--no-voice", action="store_true", help="start without the voice pipeline")
    parser.add_argument("--no-vision", action="store_true", help="start without hand tracking")
    parser.add_argument("--print-config", action="store_true",
                        help="print the resolved configuration (secrets redacted) and exit")
    parser.add_argument("--list-tools", action="store_true",
                        help="print registered tools and exit")
    return parser.parse_args(argv)


def build_overrides(args: argparse.Namespace) -> dict:
    overrides: dict = {}
    if args.host:
        overrides.setdefault("server", {})["host"] = args.host
    if args.port is not None:
        overrides.setdefault("server", {})["port"] = args.port
    if args.log_level:
        overrides.setdefault("logging", {})["level"] = args.log_level.upper()
    if args.no_voice:
        overrides.setdefault("voice", {})["enabled"] = False
    if args.no_vision:
        overrides.setdefault("vision", {})["enabled"] = False
    return overrides


async def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        settings = load_settings(args.config, build_overrides(args))
    except ConfigError as exc:
        print(f"configuration error: {exc.message}", file=sys.stderr)
        if exc.detail:
            print(json.dumps(exc.detail, indent=2, default=str), file=sys.stderr)
        return 2

    if args.print_config:
        print(json.dumps(redact(settings), indent=2, default=str))
        return 0

    configure(settings)
    log = get_logger("main")

    if args.list_tools:
        from jarvis.tools import ToolRegistry
        from jarvis.tools.builtin import register_builtin_tools

        registry = ToolRegistry()
        register_builtin_tools(registry)
        print(json.dumps(registry.summary(), indent=2))
        return 0

    if settings.server.serve_frontend and not frontend_available(settings):
        log.warning("frontend not found — API only", extra={"dir": settings.server.frontend_dir})

    app = JarvisApp(settings)
    try:
        await app.start()
    except JarvisError as exc:
        log.error("startup failed", extra={"error": exc.message, "code": exc.code})
        await app.stop()
        return 1

    try:
        await app.wait()
    finally:
        await app.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return asyncio.run(run(argv))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
