"""Shared helpers for built-in tools (executable resolution, paths)."""

from __future__ import annotations

import sys
from pathlib import Path

from jarvis.errors import ToolExecutionError


def resolve_executable(candidate: str) -> str | None:
    """Resolve an executable name to a full path without invoking a shell.

    Order: explicit path → PATH lookup → (Windows) App Paths registry.
    """
    import shutil

    path = Path(candidate).expanduser()
    if path.is_file():
        return str(path)

    found = shutil.which(candidate)
    if found:
        return found

    if sys.platform == "win32":
        resolved = _from_app_paths(Path(candidate).name)
        if resolved:
            return resolved
    return None


def _from_app_paths(exe_name: str) -> str | None:
    import winreg

    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(
                    root,
                    rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
                    0,
                    winreg.KEY_READ | view,
                ) as key:
                    value, _ = winreg.QueryValueEx(key, "")
                    if value and Path(value).is_file():
                        return str(value)
            except OSError:
                continue
    return None


def ensure_workspace_subdir(root: str, name: str) -> Path:
    """Create (and return) ``root/name`` where ``root`` is the configured workspace."""
    safe = "".join(ch for ch in name if ch.isalnum() or ch in {"-", "_"}).strip("-_")
    if not safe:
        raise ToolExecutionError("invalid directory name")
    base = Path(root).expanduser().resolve()
    target = (base / safe).resolve()
    if target != base and base not in target.parents:
        raise ToolExecutionError("path escapes the workspace root")
    target.mkdir(parents=True, exist_ok=True)
    return target
