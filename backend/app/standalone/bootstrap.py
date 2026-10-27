from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "ZLY Smart Edit"
ENV_DATA_DIR = "ZLY_SMART_EDIT_DATA_DIR"
ENV_WEB_DIR = "ZLY_SMART_EDIT_WEB_DIR"
DEFAULT_PORT = 7866


def default_data_dir() -> Path:
    base = os.getenv("LOCALAPPDATA")
    if base:
        return Path(base) / APP_DIR_NAME / "data"
    return Path.home() / ".zly-smart-edit" / "data"


def default_export_dir() -> Path:
    videos = Path.home() / "Videos"
    return (videos if videos.is_dir() else Path.home()) / os.environ.get('ZLY_LOCAL_APP_TITLE', "ZLY 智能剪辑")


def prepend_path(directory: Path) -> None:
    text = str(directory)
    parts = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    if text not in parts:
        os.environ["PATH"] = os.pathsep.join([text, *parts])


def configure_environment(data_dir: Path | str | None = None, ffmpeg_dir: Path | str | None = None) -> Path:
    """Must run before importing ``app.config`` so settings resolve the local data dir."""
    raw = data_dir or os.environ.get(ENV_DATA_DIR) or default_data_dir()
    resolved = Path(raw).expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    os.environ[ENV_DATA_DIR] = str(resolved)
    os.environ["ZLY_AI_VIDEO_STUDIO_DATA_DIR"] = str(resolved)
    os.environ["ZLY_AI_VIDEO_STUDIO_DB_BACKEND"] = "sqlite"
    os.environ.setdefault("APP_ENV", "standalone")
    if ffmpeg_dir:
        prepend_path(Path(ffmpeg_dir).expanduser().resolve())
    return resolved


def _bundle_root() -> Path:
    frozen = getattr(sys, "_MEIPASS", None)
    if frozen:
        return Path(frozen)
    return Path(__file__).resolve().parents[3]


def resolve_web_dir(explicit: Path | str | None = None) -> Path | None:
    root = _bundle_root()
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get(ENV_WEB_DIR):
        candidates.append(Path(os.environ[ENV_WEB_DIR]))
    candidates.extend((root / "web", root / "frontend" / "standalone-dist"))
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate.resolve()
    return None
