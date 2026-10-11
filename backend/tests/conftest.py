"""Shared fixtures. Ensures the ``jarvis`` package is importable when the
suite is run directly with ``pytest`` from the ``backend`` directory."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from jarvis.config import load_settings  # noqa: E402
from jarvis.events.bus import EventBus  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    return load_settings(overrides={
        "memory": {"path": str(tmp_path / "test_mem.db")},
        "logging": {"level": "ERROR", "console": False},
    })


@pytest.fixture
def bus():
    return EventBus()
