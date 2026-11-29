"""Publish-copy fallback for channels that fill a form verbatim.

The 视频号 channel used to stop with “发布配置缺少标题（publishing.title）” when a
workflow had no copy, forcing the user to leave the finals page and write it
first.  This module derives a usable title (and, when needed, a description)
from records the drama already has — the collection/project title, the episode
title, the episode script and earlier editions of the same episode — and writes
only the missing fields back to the workflow.

Rules kept deliberately narrow:

* existing ``publishing.title`` / ``description`` are never overwritten;
* no model, network or paid call is used, so publishing never waits on AI;
* a legal declaration (``publishing.declaration``) is never invented;
* hashes, covers, review records and retention ledgers are left untouched.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import cover_image
from .library import JSON_LOCK, atomic_json, natural, read_json, safe_path, stamp

TITLE_LIMIT = 30  # Douyin's title limit; a shorter 视频号 title also stays readable
DESCRIPTION_LIMIT = 300
SCRIPT_LIMIT_BYTES = 512 * 1024
MAX_PREVIOUS_WORKFLOWS = 24
_TITLE_EDGE = " \t\r\n｜|:：-—·，,。；;"
_EPISODE_PREFIX = re.compile(r"^\s*S\d{2,}E\d{2,}\s*[·_\-—:：｜|]?\s*", re.I)
_EPISODE_LABEL_PREFIX = re.compile(r"^\s*第\s*[0-9一二三四五六七八九十百]+\s*集\s*[·_\-—:：｜|]?\s*")
_GENERIC_SCRIPT_TITLE = re.compile(r"^(剧本|分集剧本|script|执行稿|构图执行稿|剧本与构图执行稿)$", re.I)
_SCRIPT_SUFFIX = re.compile(r"\s*(剧本与构图执行稿|构图执行稿|剧本|执行稿|分集剧本)\s*v?\d*\s*$", re.I)


def _episode_label(episode: str) -> str:
    match = re.search(r"E(\d{1,4})$", str(episode or ""), re.I)
    return f"第{int(match.group(1))}集" if match else str(episode or "").strip()


def _inline(text: str) -> str:
    """Collapse a single line of markdown/whitespace into publishable text."""
    value = str(text or "").replace("\u3000", " ")
    value = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"[*_`>#]+", "", value)
    value = re.sub(r"\s+", " ", value).strip(_TITLE_EDGE)
    return value


def _trim(text: str, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[:limit].rstrip(_TITLE_EDGE)


def _heading(text: str) -> str:
    for line in str(text or "").lstrip("\ufeff").splitlines():
        match = re.match(r"^\s{0,3}#{1,3}\s+(.+?)\s*$", line)
        if match:
            return _inline(match.group(1))
    return ""


def _read_text(path: Path, limit: int = SCRIPT_LIMIT_BYTES) -> str:
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return ""
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return ""


def script_text(root: Path, state: dict) -> str:
    record = state.get("script") or {}
    raw = record.get("path") if isinstance(record, dict) else ""
    if isinstance(raw, str) and raw.strip():
        try:
            text = _read_text(safe_path(root, raw))
        except ValueError:
            text = ""
        if text:
            return text
    episode = str(state.get("episode") or "")
    directory = safe_path(root, f"02_分集制作/{episode}/01_剧本")
    if not directory.is_dir():
        return ""
    scripts = sorted((path for path in directory.iterdir() if not path.is_symlink()
                      and path.is_file() and path.suffix.lower() in {".md", ".txt", ".markdown"}),
                     key=lambda path: natural(path.name), reverse=True)
    for path in scripts[:8]:
        text = _read_text(path)
        if text:
            return text
    return ""


def _script_hook(text: str) -> str:
    heading = _heading(text)
    if not heading:
        return ""
    quoted = re.search(r"《([^》]{2,60})》", heading)
    if quoted:
        value = _inline(quoted.group(1))
    else:
        value = _EPISODE_PREFIX.sub("", heading)
        value = _SCRIPT_SUFFIX.sub("", value)
        value = _inline(value)
    if not value or _GENERIC_SCRIPT_TITLE.fullmatch(value):
        return ""
    return value


def _plot_summary(text: str) -> str:
    """Use the episode's own “事故与推进” beat instead of inventing a synopsis."""
    for line in str(text or "").splitlines():
        match = re.match(r"^\s*(?:[-*]\s*)?(?:\*\*)?事故与推进(?:\*\*)?\s*[:：]\s*(.+?)\s*$", line)
        if match:
            value = _inline(match.group(1))
            if value:
                return _trim(value, 90)
    return ""


def _workflow_files(root: Path, episode: str) -> list[Path]:
    directory = safe_path(root, f"02_分集制作/{episode}/06_后期工程/工作流")
    if not directory.is_dir():
        return []
    pattern = re.compile(rf"^{re.escape(episode)}_工作流_v\d{{3,}}\.json$", re.I)
    files = [path for path in directory.iterdir() if path.is_file() and pattern.match(path.name)]
    return sorted(files, key=lambda path: natural(path.name), reverse=True)[:MAX_PREVIOUS_WORKFLOWS]


def _previous_values(root: Path, episode: str, version: str) -> dict:
    """Newest usable copy/episode title from other editions of the same episode."""
    values = {"title": "", "description": "", "collection": "", "episodeTitle": ""}
    for path in _workflow_files(root, episode):
        data = read_json(path, {})
        if not isinstance(data, dict) or data.get("version") == version:
            continue
        publishing = data.get("publishing") if isinstance(data.get("publishing"), dict) else {}
        collection = publishing.get("collection") if isinstance(publishing.get("collection"), dict) else {}
        for key, source in (("title", publishing.get("title")),
                            ("description", publishing.get("description")),
                            ("collection", collection.get("name")),
                            ("episodeTitle", data.get("episodeTitle"))):
            if not values[key] and isinstance(source, str) and source.strip():
                values[key] = source.strip()
        if all(values.values()):
            break
    return values


def _series_name(root: Path, state: dict, previous: dict) -> str:
    publishing = state.get("publishing") if isinstance(state.get("publishing"), dict) else {}
    collection = publishing.get("collection") if isinstance(publishing.get("collection"), dict) else {}
    candidates = [collection.get("name"), previous.get("collection"),
                  _heading(_read_text(root / "README.md", 64 * 1024)),
                  root.name]
    for value in candidates:
        text = _inline(value) if isinstance(value, str) else ""
        if text:
            return _trim(text, 20)
    return "漫剧"


def _episode_hook(state: dict, text: str, previous: dict) -> str:
    candidates = [state.get("episodeTitle"), previous.get("episodeTitle"), _script_hook(text)]
    for value in candidates:
        if not isinstance(value, str) or not value.strip():
            continue
        text_value = _EPISODE_PREFIX.sub("", value)
        text_value = _EPISODE_LABEL_PREFIX.sub("", text_value)
        text_value = _inline(text_value)
        if text_value:
            return text_value
    return ""


def _compose_title(root: Path, episode: str, state: dict, text: str, previous: dict) -> str:
    series = _series_name(root, state, previous)
    label = _episode_label(episode)
    hook = _episode_hook(state, text, previous)
    if hook and (hook == series or hook in series or series in hook):
        hook = ""
    if not hook and isinstance(previous.get("title"), str) and previous["title"].strip():
        return _trim(previous["title"], TITLE_LIMIT)
    candidates = [f"{series} {label}｜{hook}", f"{label}｜{hook}", f"{series} {label}"] if hook \
        else [f"{series} {label}"]
    for candidate in candidates:
        title = _trim(candidate, TITLE_LIMIT)
        if title:
            return title
    return label


def _compose_description(root: Path, episode: str, state: dict, text: str, previous: dict,
                         title: str) -> str:
    if isinstance(previous.get("description"), str) and previous["description"].strip():
        return _trim(previous["description"], DESCRIPTION_LIMIT)
    summary = _plot_summary(text)
    series = _series_name(root, state, previous)
    label = _episode_label(episode)
    parts = []
    if summary:
        parts.append(summary if summary.endswith(("。", "！", "？", "…")) else f"{summary}。")
    parts.append(f"《{series}》{label}，本集完整剧情请看视频。")
    description = " ".join(parts)
    if len(description) < 20:
        description = f"{title}。{description}"
    return _trim(description, DESCRIPTION_LIMIT)


def _persist(root: Path, episode: str, version: str, filled: dict) -> bool:
    path = safe_path(root, f"02_分集制作/{episode}/06_后期工程/工作流/{episode}_工作流_{version}.json")
    with JSON_LOCK:
        state = read_json(path, {})
        if not isinstance(state, dict) or not state:
            return False
        if (state.get("project") != root.name or str(state.get("episode", "")).upper() != episode.upper()
                or state.get("version") != version):
            return False
        publishing = state.get("publishing")
        if publishing is not None and not isinstance(publishing, dict):
            return False
        publishing = dict(publishing or {})
        changed = []
        for key, value in filled.items():
            if not str(publishing.get(key) or "").strip():
                publishing[key] = value
                changed.append(key)
        if not changed:
            return False
        auto = publishing.get("autoCopy") if isinstance(publishing.get("autoCopy"), dict) else {}
        fields = [str(item) for item in auto.get("fields") or [] if str(item).strip()]
        publishing["autoCopy"] = {
            "source": "local_records",
            "fields": sorted(set(fields) | set(changed)),
            "generatedAt": stamp(),
        }
        state["publishing"] = publishing
        state["updatedAt"] = stamp()
        atomic_json(path, state)
        return True


def ensure_publishing_copy(root: Path, episode: str, version: str, state: dict) -> dict:
    """Return fillable copy for a verbatim form-filling channel.

    ``state`` is the already validated workflow record.  Missing fields are
    derived locally and stored back with an ``autoCopy`` marker; present fields
    are returned untouched.
    """
    root = Path(root).resolve()
    publishing = state.get("publishing") if isinstance(state.get("publishing"), dict) else {}
    title = str(publishing.get("title") or "").strip()
    description = str(publishing.get("description") or "")
    filled: dict[str, str] = {}
    if not title or not description.strip():
        text = script_text(root, state)
        previous = _previous_values(root, episode, version)
        if not title:
            title = _compose_title(root, episode, state, text, previous)
            filled["title"] = title
        if not description.strip():
            description = _compose_description(root, episode, state, text, previous, title)
            filled["description"] = description
    persisted = _persist(root, episode, version, filled) if filled else False
    return {"title": title, "description": description,
            "autoFilled": sorted(filled) if persisted else [],
            "autoCopy": bool(persisted),
            "persisted": persisted}
