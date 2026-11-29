"""Project-level collection covers for the project library cards.

The project card used to show a cover from ``01_公共资产/封面`` or the newest
episode cover, but there was no way to create one from the manager.  This
module keeps that operation separate from episode publication covers: one
1080-square image, a versioned directory, a prompt/record pair and an explicit
manifest so the newest generated cover is deterministic even when older
collection covers are still present.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from . import cover_generation, cover_image
from .library import atomic_json, digest, natural, safe_path, stamp, walk, collection_cover, EPISODE

VERSION = re.compile(r"^v(\d{3,})$", re.I)
SCRIPT_SUFFIXES = {".md", ".txt", ".markdown"}
COVER_DIR = "01_公共资产/封面/合集"
MANIFEST = "00_项目管理/项目封面.json"


def project_scripts(library, root: Path) -> list[dict]:
    """List scripts across episodes, newest episode/version first."""
    entries = []
    episodes = root / "02_分集制作"
    if not episodes.is_dir():
        return entries
    for episode in sorted((item for item in episodes.iterdir()
                           if item.is_dir() and EPISODE.fullmatch(item.name)),
                          key=lambda item: natural(item.name)):
        for path in walk(episode / "01_剧本"):
            if path.suffix.lower() not in SCRIPT_SUFFIXES:
                continue
            ref = library.ref(root, path, "script")
            entries.append({**ref, "episode": episode.name})
    entries.sort(key=lambda item: (natural(item["episode"]), natural(item["version"]), item["name"]),
                 reverse=True)
    return entries


def _chosen(scripts: list[dict], script_id: str) -> dict:
    if script_id:
        chosen = next((item for item in scripts if item["id"] == script_id), None)
        if not chosen:
            raise ValueError("所选剧本已不在本剧，请刷新后重选")
        return chosen
    if not scripts:
        raise ValueError("本剧还没有可用的 Markdown/TXT 剧本，无法生成项目封面")
    return scripts[0]


def _existing(library, root: Path) -> dict | None:
    path = collection_cover(root)
    if not path:
        return None
    ref = library.ref(root, path, "image")
    return {"path": ref["path"], "absolutePath": ref["absolutePath"], "url": ref.get("url") or "",
            "sha256": digest(path)}


def context(library, runner, project_id: str, script_id: str = "") -> dict:
    root = library.project(project_id)
    scripts = project_scripts(library, root)
    chosen = next((item for item in scripts if item["id"] == script_id), None) if script_id else None
    if scripts and not chosen:
        if script_id:
            raise ValueError("所选剧本已不在本剧，请刷新后重选")
        chosen = scripts[0]
    title = root.name
    prompt = ""
    if chosen:
        text = cover_generation.read_script(root, chosen)
        prompt = cover_image.build_project_prompt(text, title)
    config = cover_image.public_config(runner.cover_image_config(), runner._cover_image_credential_key())
    available = bool(config.get("available")) and bool(chosen)
    reason = config.get("unavailableReason") or ""
    if not scripts:
        reason = "本剧还没有可用的 Markdown/TXT 剧本，无法生成项目封面。"
    return {
        "projectId": project_id,
        "projectName": root.name,
        "scripts": [{"id": item["id"], "episode": item["episode"], "name": item["name"],
                     "version": item["version"], "path": item["path"]} for item in scripts],
        "scriptId": chosen["id"] if chosen else "",
        "episode": chosen["episode"] if chosen else "",
        "scriptName": chosen["name"] if chosen else "",
        "title": title,
        "prompt": prompt,
        "provider": config["provider"],
        "providerLabel": config["providerLabel"],
        "model": config["model"],
        "available": available,
        "unavailableReason": reason,
        "existing": _existing(library, root),
    }


def _next_version(directory: Path) -> str:
    numbers = []
    if directory.is_dir():
        for item in directory.iterdir():
            match = VERSION.fullmatch(item.name)
            if match and item.is_dir() and not item.is_symlink():
                numbers.append(int(match.group(1)))
    return f"v{max(numbers, default=0) + 1:03d}"


def _atomic_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{stamp().replace(':', '').replace('+', '_')}.tmp")
    temporary.write_bytes(data)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def generate(library, runner, project_id: str, payload: dict) -> dict:
    root = library.project(project_id)
    scripts = project_scripts(library, root)
    chosen = _chosen(scripts, str(payload.get("scriptId") or "").strip())
    text = cover_generation.read_script(root, chosen)
    title = str(payload.get("title") or "").strip()[:80] or root.name
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        prompt = cover_image.build_project_prompt(text, title)
    prompt = prompt[:12000]
    if len(prompt) < 20:
        raise ValueError("项目封面提示词太短，请补充画面要求")
    config = runner.cover_image_config()
    credential_key = runner._cover_image_credential_key()
    available, reason = cover_image.availability(config, credential_key)
    if not available:
        raise ValueError(reason or "项目封面生图不可用")

    # Generation is slow and must not hold the manager lock.  Render into a
    # temporary directory, then take the short lock only to allocate the next
    # version and write the final files.
    with tempfile.TemporaryDirectory(prefix="drama-project-cover-") as temporary:
        rendered = cover_image.generate_project_cover(
            config, credential_key, temporary, "cover", prompt,
            digest_fn=digest, stamp_fn=stamp, avoid_overwrite=True)
        generated_bytes = Path(rendered["path"]).read_bytes()
        warning = ""
        with runner.lock:
            directory = safe_path(root, COVER_DIR)
            directory.mkdir(parents=True, exist_ok=True)
            version = _next_version(directory)
            version_dir = safe_path(root, f"{COVER_DIR}/{version}")
            version_dir.mkdir(parents=True, exist_ok=True)
            base = f"{root.name}_合集封面_1080x1080_{version}"
            image_path = safe_path(root, str(version_dir / f"{base}.png"))
            if image_path.exists():
                image_path = safe_path(root, str(version_dir / f"{base}_{stamp().replace(':', '').replace('+', '_')}.png"))
            _atomic_bytes(image_path, generated_bytes)
            image_sha = digest(image_path)
            prompt_path = version_dir / f"{root.name}_合集封面_提示词_{version}.txt"
            record_path = version_dir / f"{root.name}_合集封面_生成记录_{version}.json"
            prompt_path.write_text(prompt, encoding="utf-8")
            record = {
                "project": root.name,
                "kind": "project_collection_cover",
                "version": version,
                "generatedAt": stamp(),
                "script": {"episode": chosen["episode"], "name": chosen["name"],
                           "path": chosen["path"], "sha256": digest(safe_path(root, chosen["path"]))},
                "prompt": {"path": prompt_path.relative_to(root).as_posix(), "sha256": digest(prompt_path)},
                "image": {"path": image_path.relative_to(root).as_posix(), "sha256": image_sha,
                          "ratio": rendered.get("ratio") or "1:1",
                          "width": rendered.get("width") or 0, "height": rendered.get("height") or 0,
                          "provider": rendered.get("provider") or config["provider"],
                          "model": rendered.get("model") or config["model"]},
            }
            atomic_json(record_path, record)
            try:
                atomic_json(root / MANIFEST, {
                    "project": root.name,
                    "version": version,
                    "image": {"path": image_path.relative_to(root).as_posix(), "sha256": image_sha},
                    "prompt": record["prompt"],
                    "record": record_path.relative_to(root).as_posix(),
                    "updatedAt": stamp(),
                })
            except OSError as error:
                warning = f"项目封面已生成，但封面清单写入失败：{error}"
            ref = library.ref(root, image_path, "image")
            project = next((item for item in library.list_projects()["projects"]
                            if item["id"] == project_id), None)
            return {
                "project": project,
                "version": version,
                "title": title,
                "prompt": prompt,
                "script": chosen["path"],
                "episode": chosen["episode"],
                "provider": rendered.get("provider") or config["provider"],
                "model": rendered.get("model") or config["model"],
                "cover": {"kind": "project", "path": ref["path"], "url": ref.get("url") or "",
                          "sha256": image_sha, "ratio": rendered.get("ratio") or "1:1"},
                "promptPath": prompt_path.relative_to(root).as_posix(),
                "recordPath": record_path.relative_to(root).as_posix(),
                "warning": warning,
            }
