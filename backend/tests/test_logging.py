"""Guard: no logger ``extra=`` may use a key reserved by logging.LogRecord.

``logging.Logger.makeRecord`` raises ``KeyError: "Attempt to overwrite 'X'"``
for reserved attribute names, which turns a logging call into a request-level
crash (this actually happened for ``extra={"args": ...}`` on the tool path).
"""

import re
from pathlib import Path

import pytest

JARVIS_ROOT = Path(__file__).resolve().parent.parent / "jarvis"

RESERVED = {
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcname",
    "created", "msecs", "relativecreated", "thread", "threadname",
    "processname", "process", "message", "asctime", "taskname",
}

_EXTRA = re.compile(r"extra=\{([^}]*)\}", re.DOTALL)
_KEY = re.compile(r'["\']([A-Za-z_][A-Za-z0-9_]*)["\']\s*:')


def _iter_extra_keys():
    for path in JARVIS_ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for match in _EXTRA.finditer(text):
            for key in _KEY.findall(match.group(1)):
                yield path, key


def test_no_reserved_keys_in_logging_extras():
    bad = [(str(p), k) for p, k in _iter_extra_keys() if k.lower() in RESERVED]
    assert not bad, f"reserved logging extra keys: {bad}"


def test_reserved_collision_is_real():
    import logging

    logger = logging.getLogger("jarvis.test.collision")
    logger.setLevel(logging.INFO)      # otherwise info() short-circuits at WARNING
    with pytest.raises(KeyError):
        logger.info("boom", extra={"args": 1})
