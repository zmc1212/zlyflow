"""Platform-aware local application paths.

The desktop shell, the backend and the ``zly-edit`` CLI must resolve the same
application data directory and the same executable directories on Windows,
macOS and Linux. A macOS app opened from Finder does not inherit the login
shell ``PATH``, so Homebrew and per-user bin directories are added explicitly
before any ``shutil.which`` lookup (FFmpeg, PowerShell, Agent CLIs).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "com.zly.dramamanager"

# Executable directories a GUI-launched macOS app does not inherit from the shell.
_DARWIN_GUI_PATHS = (
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    "/usr/local/bin",
    "/usr/local/sbin",
    "/opt/local/bin",
    "/usr/bin",
    "/bin",
    "~/.local/bin",
    "~/.codex/bin",
    "~/.npm-global/bin",
    "~/.volta/bin",
    "~/.bun/bin",
    "~/Library/pnpm",
    "~/.local/share/pnpm",
)


def home_dir() -> Path:
    raw = os.environ.get("HOME") or os.environ.get("USERPROFILE")
    return Path(raw).expanduser() if raw else Path.home()


def app_data_base() -> Path:
    """Roaming-free per-user application data root for the current platform."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return Path(base).expanduser() if base else home_dir() / "AppData" / "Local"
    if sys.platform == "darwin":
        return home_dir() / "Library" / "Application Support"
    base = os.environ.get("XDG_DATA_HOME")
    return Path(base).expanduser() if base else home_dir() / ".local" / "share"


def default_data_dir() -> Path:
    return app_data_base() / APP_DIR_NAME


def gui_path_dirs() -> tuple[Path, ...]:
    """Directories that must be searched when the app was not started by a shell."""
    if sys.platform != "darwin":
        return ()
    return tuple(Path(entry).expanduser() for entry in _DARWIN_GUI_PATHS)


def ensure_gui_path() -> list[Path]:
    """Prepend missing macOS GUI directories; returns the directories added."""
    added: list[Path] = []
    current = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    known = {str(Path(part).expanduser()) for part in current}
    for directory in gui_path_dirs():
        text = str(directory)
        if text in known or not directory.is_dir():
            continue
        known.add(text)
        added.append(directory)
    if added:
        os.environ["PATH"] = os.pathsep.join([*(str(item) for item in added), *current])
    return added
