"""Assemble a Douyin collection (合集) description for a whole project.

A Douyin playlist needs a short introduction, while the manager already keeps
real per-episode publishing copy in each episode's newest workflow
(``publishing.title`` / ``description`` / ``tags`` / ``collection.name``) plus
an ``episodeTitle`` written by the production skill.  This module reuses that
real copy and the newest script, so the collection text is grounded in what was
actually published instead of inventing plot or calling a paid model.

The whole feature is read-only: no workflow, script, manifest or ledger is
written, and nothing is sent to Douyin.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from .library import EPISODE, natural, read_json, stamp, walk

WORKFLOW_DIR = "06_后期工程/工作流"
SCRIPT_DIR = "01_剧本"
SCRIPT_SUFFIXES = {".md", ".txt", ".markdown"}
MAX_EPISODES = 400
MAX_SCRIPT_BYTES = 400_000
HOOK_LIMIT = 30
DESCRIPTION_HOOK_LIMIT = 46
HOOKS_IN_COPY = 3
MAX_TAGS = 5
COLLECTION_LIMIT = 40
VARIANT_LIMIT = 50

_HASHTAG = re.compile(r"#([^\s#]{1,30})")
_EPISODE_MARK = re.compile(r"第\s*\d+\s*集\s*[｜|:：\-—]?\s*")
_BOOK_TITLE_START = re.compile(r"^\s*《([^》]{1,40})》")
_BOOK_TITLE_ANY = re.compile(r"《([^》]{1,40})》")
_EDGE = " \t\r\n｜|:：-—·"

# Generic topic labels that make a usable fallback when a project has almost no
# publishing copy yet; they are only added when the real tags are thin.
_FALLBACK_TAGS = ("漫剧",)


def _episode_dirs(root: Path) -> list[Path]:
    base = root / "02_分集制作"
    if not base.is_dir():
        return []
    episodes = [item for item in base.iterdir()
                if item.is_dir() and not item.is_symlink() and EPISODE.fullmatch(item.name)]
    episodes.sort(key=lambda item: natural(item.name))
    return episodes[:MAX_EPISODES]


def _workflow_files(episode: Path) -> list[Path]:
    directory = episode / WORKFLOW_DIR
    if not directory.is_dir():
        return []
    files = [path for path in walk(directory) if path.suffix.lower() == ".json"]
    try:
        files.sort(key=lambda path: (natural(path.stem), path.stat().st_mtime))
    except OSError:
        files.sort(key=lambda path: natural(path.stem))
    return files


def _episode_copy(episode: Path) -> dict:
    """Read the newest usable publishing copy of one episode.

    Fields are taken independently from newest to oldest because a newer
    workflow version often only records the account (or only the collection)
    while the title and description still live in an older version.
    """
    copy = {"episode": episode.name, "episodeTitle": "", "title": "", "description": "",
            "tags": [], "collectionName": "", "workflow": ""}
    for path in reversed(_workflow_files(episode)):
        data = read_json(path, {})
        if not isinstance(data, dict):
            continue
        publishing = data.get("publishing") if isinstance(data.get("publishing"), dict) else {}
        if not copy["episodeTitle"] and isinstance(data.get("episodeTitle"), str):
            copy["episodeTitle"] = data["episodeTitle"].strip()
        if not copy["title"] and isinstance(publishing.get("title"), str):
            copy["title"] = publishing["title"].strip()
        if not copy["description"] and isinstance(publishing.get("description"), str):
            copy["description"] = publishing["description"].strip()
        if not copy["tags"] and isinstance(publishing.get("tags"), list):
            copy["tags"] = [str(value).strip() for value in publishing["tags"]
                            if isinstance(value, str) and value.strip()]
        if not copy["collectionName"]:
            collection = publishing.get("collection")
            if isinstance(collection, dict) and isinstance(collection.get("name"), str):
                copy["collectionName"] = collection["name"].strip()
        copy["workflow"] = copy["workflow"] or path.relative_to(episode).as_posix()
        if all((copy["episodeTitle"], copy["title"], copy["description"], copy["tags"],
                copy["collectionName"])):
            break
    return copy


def _strip_hashtags(text: str) -> str:
    """Drop the trailing ``#话题`` run the publishing skill appends to a description."""
    return re.sub(r"(?:\s*#[^\s#]{1,30})+\s*$", "", text or "").strip()


def _short(text: str, limit: int) -> str:
    value = re.sub(r"\s+", " ", text or "").strip(_EDGE)
    if len(value) <= limit:
        return value
    head = value[:limit]
    cut = max(head.rfind(mark) for mark in "。！？；，、!?;,")
    if cut >= limit // 2:
        return head[:cut].strip(_EDGE)
    return head.rstrip(_EDGE) + "…"


def _hook_from_title(title: str, collection: str) -> str:
    text = _strip_hashtags(str(title or ""))
    if not text:
        return ""
    title_match = _BOOK_TITLE_START.match(text)
    if title_match:
        text = text[title_match.end():].strip(_EDGE)
    match = _EPISODE_MARK.search(text)
    if match:
        text = text[match.end():]
    text = text.strip(_EDGE)
    if collection and text.startswith(collection):
        text = text[len(collection):].strip(_EDGE)
    if not text or text == collection:
        return ""
    return _short(text, HOOK_LIMIT)


def _hook_from_description(description: str, collection: str) -> str:
    text = _strip_hashtags(str(description or ""))
    title_match = _BOOK_TITLE_START.match(text)
    if title_match:
        text = text[title_match.end():].strip(_EDGE)
    match = _EPISODE_MARK.search(text)
    if match:
        text = text[match.end():]
    if collection and text.startswith(collection):
        text = text[len(collection):].strip(_EDGE)
    sentence = re.split(r"(?<=[。！？!?])", text.strip())[0] if text.strip() else ""
    return _short(sentence, DESCRIPTION_HOOK_LIMIT)


def _script_files(episode: Path) -> list[Path]:
    directory = episode / SCRIPT_DIR
    if not directory.is_dir():
        return []
    files = [path for path in walk(directory) if path.suffix.lower() in SCRIPT_SUFFIXES]
    try:
        files.sort(key=lambda path: (natural(path.stem), path.stat().st_mtime))
    except OSError:
        files.sort(key=lambda path: natural(path.stem))
    return files


def _script_text(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_SCRIPT_BYTES:
            return ""
        return path.read_text(encoding="utf-8-sig", errors="replace")[:MAX_SCRIPT_BYTES // 4]
    except OSError:
        return ""


def _script_people(episode: Path) -> list[str]:
    """Read the ``人物：`` line the production skill writes into each script."""
    for path in reversed(_script_files(episode)):
        text = _script_text(path)
        for line in text.splitlines():
            match = re.match(r"^\s*[-*]?\s*(?:人物|角色)\s*[:：]\s*(.+)$", line)
            if not match:
                continue
            names: list[str] = []
            for name in re.findall(r"([\u4e00-\u9fa5]{2,4})\s*[（(]", match.group(1)):
                if name not in names:
                    names.append(name)
            if names:
                return names[:4]
    return []


def _script_hook(episode: Path) -> str:
    """Newest script heading, e.g. ``# S01E44《改了名，显示成编号》…``."""
    for path in reversed(_script_files(episode)):
        for line in _script_text(path).splitlines():
            if not line.lstrip().startswith("#"):
                continue
            title_match = _BOOK_TITLE_ANY.search(line)
            if title_match:
                hook = _short(title_match.group(1), HOOK_LIMIT)
                if hook:
                    return hook
    return ""


def _collection(records: list[dict], fallback: str) -> tuple[str, str]:
    names = Counter(record["collectionName"] for record in records if record["collectionName"])
    if names:
        return names.most_common(1)[0][0], "workflow"
    return fallback, "project"


def _tags(records: list[dict], collection: str) -> list[str]:
    counter: Counter[str] = Counter()
    first_seen: dict[str, int] = {}
    for index, record in enumerate(records):
        values = list(record["tags"])
        values.extend(_HASHTAG.findall(record["description"]))
        for value in values:
            tag = str(value).strip().lstrip("#").strip()
            if not tag or len(tag) > 20 or tag == collection:
                continue
            counter[tag] += 1
            first_seen.setdefault(tag, index)
    ranked = sorted(counter, key=lambda tag: (-counter[tag], first_seen[tag]))
    return ranked[:MAX_TAGS]


def _genre(tags: list[str]) -> str:
    joined = " ".join(tags)
    parts: list[str] = []
    if any(word in joined for word in ("程序员", "前端", "后端", "开发", "代码")):
        parts.append("程序员")
    if "职场" in joined or "办公" in joined:
        parts.append("职场")
    if any(word in joined for word in ("喜剧", "搞笑", "沙雕", "日常")):
        parts.append("轻喜剧")
    return "".join(parts)


def _analyze(library, project_id: str) -> tuple[Path, dict]:
    root = library.project(project_id)
    episodes = _episode_dirs(root)
    records = [_episode_copy(episode) for episode in episodes]
    newest_first = list(reversed(records))
    collection, source = _collection(newest_first, root.name)

    hooks: list[dict] = []
    seen: set[str] = set()
    for record in newest_first:
        hook = (record["episodeTitle"]
                or _hook_from_title(record["title"], collection)
                or _hook_from_description(record["description"], collection))
        hook = _short(hook, HOOK_LIMIT)
        if not hook or hook in seen:
            continue
        seen.add(hook)
        hooks.append({"episode": record["episode"], "text": hook})
    if not hooks:
        newest = next((episode for episode in reversed(episodes)), None)
        fallback_hook = _script_hook(newest) if newest else ""
        if fallback_hook:
            hooks.append({"episode": newest.name, "text": fallback_hook})

    characters: list[str] = []
    for episode in reversed(episodes):
        characters = _script_people(episode)
        if characters:
            break

    tags = _tags(newest_first, collection)
    analysis = {
        "projectName": root.name,
        "genre": _genre(tags),
        "characters": characters,
        "tags": tags,
        "hooks": hooks,
        "episodes": {
            "total": len(episodes),
            "withCopy": sum(1 for record in records if record["title"] or record["description"]),
            "latest": episodes[-1].name if episodes else "",
        },
        "workflowCount": sum(1 for record in records if record["workflow"]),
    }
    return root, {"collection": collection, "collectionNameSource": source, **analysis}


def _pick_hooks(hooks: list[str], variant: int) -> list[str]:
    if not hooks:
        return []
    wanted = min(HOOKS_IN_COPY, len(hooks))
    start = variant % len(hooks)
    picked: list[str] = []
    for offset in range(wanted):
        candidate = hooks[(start + offset) % len(hooks)]
        if candidate not in picked:
            picked.append(candidate)
    return picked


def _copy_tags(name: str, tags: list[str]) -> list[str]:
    result: list[str] = []
    for value in ([name] if name else []) + list(tags):
        if value and value not in result:
            result.append(value)
    if len(result) < 2:
        result.extend(tag for tag in _FALLBACK_TAGS if tag not in result)
    return result[:MAX_TAGS]


def compose(analysis: dict, name: str = "", variant: int = 0) -> str:
    """Build the collection description.  Purely deterministic and side-effect free."""
    collection = _short(str(name or "").strip(), COLLECTION_LIMIT) or analysis["projectName"]
    genre = analysis["genre"]
    lines = [f"《{collection}》" + (f"｜{genre}" if genre else "")]
    picked = _pick_hooks([item["text"] for item in analysis["hooks"]], variant)
    if picked:
        lines.append("；".join(picked) + "。")
    total = analysis["episodes"]["total"]
    tail = f"全剧共 {total} 集" if total else "持续更新中"
    if analysis["characters"]:
        tail += f"，{'、'.join(analysis['characters'][:3])}的职场日常"
    if genre.startswith("程序员"):
        tail += "，一集一个开发事故"
    lines.append(tail + "。")
    tags = _copy_tags(collection, analysis["tags"])
    if tags:
        lines.append(" ".join(f"#{tag}" for tag in tags))
    return "\n".join(lines)


def _payload(root: Path, project_id: str, analysis: dict, description: str) -> dict:
    return {
        "projectId": project_id,
        "projectName": root.name,
        "projectPath": str(root),
        "collectionName": analysis["collection"],
        "collectionNameSource": analysis["collectionNameSource"],
        "genre": analysis["genre"],
        "characters": analysis["characters"],
        "tags": analysis["tags"],
        "hooks": analysis["hooks"][:8],
        "episodes": analysis["episodes"],
        "workflowCount": analysis["workflowCount"],
        "description": description,
        "generatedAt": stamp(),
    }


def context(library, project_id: str) -> dict:
    root, analysis = _analyze(library, project_id)
    return _payload(root, project_id, analysis, compose(analysis, analysis["collection"]))


def generate(library, project_id: str, payload: dict | None = None) -> dict:
    values = payload or {}
    root, analysis = _analyze(library, project_id)
    raw = values.get("collectionName")
    requested = raw.strip() if isinstance(raw, str) else ""
    if requested:
        if len(requested) > COLLECTION_LIMIT:
            raise ValueError(f"合集名最多 {COLLECTION_LIMIT} 个字")
        if re.search(r"[\x00-\x1f]", requested):
            raise ValueError("合集名不能包含控制字符")
        analysis["collection"] = requested
        analysis["collectionNameSource"] = "manual"
    try:
        variant = int(values.get("variant") or 0)
    except (TypeError, ValueError):
        variant = 0
    variant = max(0, min(VARIANT_LIMIT, variant))
    return _payload(root, project_id, analysis, compose(analysis, analysis["collection"], variant))
