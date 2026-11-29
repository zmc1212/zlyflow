"""Episode cover sources, rendering and workflow registration."""
from __future__ import annotations

import math
import re
import shutil
import subprocess
from pathlib import Path

from ..llm_client import LlmError
from . import cover_image, final_review, publication
from .library import atomic_json, digest, natural, safe_path, same_path, stamp

VERSION = re.compile(r"^v\d{3,}$", re.I)
SCRIPT_SUFFIXES = {".md", ".txt", ".markdown"}
MAX_SCRIPT_BYTES = 2 * 1024 * 1024
PUBLISHED_WORKFLOW_STATUSES = {"published", "reviewing", "publishing", "superseded"}


def script_refs(detail: dict) -> list[dict]:
    scripts = [item for item in detail.get("documents") or []
               if item.get("kind") == "script" and item.get("exists")
               and Path(item.get("name") or "").suffix.lower() in SCRIPT_SUFFIXES]
    return sorted(scripts, key=lambda item: (natural(item.get("version") or ""), item.get("name") or ""))


def read_script(root: Path, ref: dict) -> str:
    path = safe_path(root, ref["path"])
    if not path.is_file():
        raise ValueError("采用的剧本文件已不存在，请刷新后重试")
    if path.stat().st_size > MAX_SCRIPT_BYTES:
        raise ValueError("剧本超过 2 MB，无法自动提取封面提示词")
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeError as error:
        raise ValueError("剧本不是 UTF-8 文本，请另存为 UTF-8 后重试") from error


def _selected_script(scripts: list[dict], script_id: str) -> dict | None:
    if script_id:
        chosen = next((item for item in scripts if item["id"] == script_id), None)
        if not chosen:
            raise ValueError("所选剧本已不在本集，请刷新后重选")
        return chosen
    return scripts[-1] if scripts else None


def registration_block_reason(state: dict) -> str | None:
    if not isinstance(state, dict) or not state:
        return None
    if (state.get("publication") or {}).get("status") in publication.PENDING_PUBLICATION:
        return "本版已有发布或待核对记录，不能替换封面；请先核对原结果或使用新的后期版本。"
    if state.get("status") in PUBLISHED_WORKFLOW_STATUSES:
        return "本版工作流已进入发布流程，不能替换封面；请使用新的后期版本。"
    if state.get("publishedRetention"):
        return "本版已有发布后清理记录，不能替换封面；请使用新的后期版本。"
    if (state.get("finalRetention") or {}).get("status") == "superseded":
        return "本版成片已被替代，不能替换封面；请使用当前采用版本。"
    return None


def output_dir(root: Path, episode: str, version: str, state: dict) -> Path:
    episode_dir = safe_path(root, f"02_分集制作/{episode}")
    raw = (state.get("paths") or {}).get("coverDir") if isinstance(state, dict) else ""
    directory = safe_path(root, raw) if raw else safe_path(
        root, f"02_分集制作/{episode}/04_生成素材/图片/封面/{version}")
    if episode_dir not in directory.parents:
        raise ValueError("封面目录不属于当前集，不能生成")
    return directory


def _workflow(root: Path, episode: str, version: str) -> tuple[Path, dict, str | None]:
    path = final_review.workflow_path({"projectRoot": str(root), "episode": episode, "version": version})
    if not path.is_file():
        return path, {}, None
    try:
        state = publication.workflow({"projectRoot": str(root), "episode": episode, "version": version})
    except ValueError as error:
        return path, {}, str(error)
    return path, state, registration_block_reason(state)


def _final_record(state: dict) -> dict:
    record = state.get("finalVideo")
    return record if isinstance(record, dict) else {}


def _cover_urls(detail: dict) -> dict[str, str]:
    return {str(item.get("path") or ""): str(item.get("url") or "")
            for item in detail.get("images") or [] if item.get("exists")}


def existing_covers(state: dict, detail: dict) -> dict:
    records = state.get("covers") if isinstance(state, dict) else {}
    if not isinstance(records, dict):
        return {}
    urls = _cover_urls(detail)
    result = {}
    for kind in ("landscape", "portrait"):
        record = records.get(kind) or {}
        if isinstance(record, dict) and record.get("path"):
            result[kind] = {"path": record["path"], "sha256": record.get("sha256") or "",
                            "url": urls.get(record["path"]) or ""}
    return result


def _video_choices(root: Path, episode: str, detail: dict) -> list[dict]:
    linked = {item["finalFileId"]: item["version"] for item in detail["workflows"]
              if item.get("finalFileId") and VERSION.fullmatch(str(item.get("version") or ""))}
    choices = []
    for item in detail["videos"]:
        if item["kind"] != "final" or not item["exists"] or not item["size"]:
            continue
        path = safe_path(root, item["path"])
        version = linked.get(item["id"]) or final_review.version_for_import(root, episode, path)
        _, state, blocked = _workflow(root, episode, version)
        if state and not same_path(root, _final_record(state).get("path"), path):
            blocked = "这条成片的版本已被其他工作流占用，请核对成片文件名后重试。"
        choices.append({"id": item["id"], "name": item["name"], "url": item["url"],
                        "path": item["path"], "version": version, "registered": bool(state) and not blocked,
                        "blocked": bool(blocked), "reason": blocked or ""})
    return sorted(choices, key=lambda item: (natural(item["version"]), natural(item["name"])))


def _version_entries(root: Path, episode: str, detail: dict, videos: list[dict], selected: str) -> list[dict]:
    versions = {str(item.get("version") or "") for item in [*detail["workflows"], *videos]
                if VERSION.fullmatch(str(item.get("version") or ""))}
    if selected:
        if not VERSION.fullmatch(selected):
            raise ValueError("后期版本应形如 v001")
        versions.add(selected)
    entries = []
    for version in sorted(versions or {"v001"}, key=natural):
        path, state, blocked = _workflow(root, episode, version)
        entries.append({"version": version, "registerable": path.is_file() and bool(state),
                        "blocked": bool(blocked), "reason": blocked or "",
                        "covers": existing_covers(state, detail)})
    return entries


def _default_version(entries: list[dict], detail: dict) -> dict:
    workflow_versions = {str(item.get("version") or "") for item in detail["workflows"]}
    return next((item for item in reversed(entries) if item["version"] in workflow_versions), entries[-1])


def cover_context(library, runner, project_id: str, episode: str, script_id: str = "",
                  version: str = "") -> dict:
    detail = library.episode(project_id, episode)
    root, _ = library.episode_root(project_id, episode)
    scripts = script_refs(detail)
    chosen = _selected_script(scripts, script_id) or {}
    title, prompt, script_error = "", "", ""
    if chosen:
        try:
            text = read_script(root, chosen)
            title = cover_image.script_title(text, chosen["name"])
            prompt = cover_image.build_script_prompt(text, title)
        except (ValueError, OSError) as error:
            script_error = str(error)
    videos = _video_choices(root, episode, detail)
    entries = _version_entries(root, episode, detail, videos, version)
    selected = next((item for item in entries if item["version"] == version), _default_version(entries, detail))
    active = ""
    try:
        runner._assert_episode_available(root, project_id, episode)
    except FileExistsError as error:
        active = str(error)
    config = cover_image.public_config(runner.cover_image_config(), runner._cover_image_credential_key())
    reason = config.get("unavailableReason") or ""
    if active:
        reason = active
    return {
        "episode": episode,
        "scripts": [{"id": item["id"], "name": item["name"], "version": item.get("version") or ""}
                    for item in scripts],
        "scriptId": chosen.get("id", ""),
        "scriptName": chosen.get("name", ""),
        "scriptPath": chosen.get("path", ""),
        "scriptError": script_error,
        "videos": videos,
        "title": title,
        "prompt": prompt,
        "version": selected["version"],
        "versions": entries,
        "provider": config["provider"],
        "providerLabel": config["providerLabel"],
        "model": config["model"],
        "available": bool(config.get("available")) and not active,
        "unavailableReason": reason,
        "activeTask": active,
        "existing": selected["covers"],
    }


def _extract_frame(path: Path, seconds: float) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("找不到 FFmpeg，暂时无法从成片取帧")
    try:
        process = subprocess.run([
            ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
            "-ss", f"{seconds:.6f}", "-i", str(path), "-map", "0:V:0", "-frames:v", "1",
            "-filter_threads", "1", "-vf", "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease",
            "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1",
        ], capture_output=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as error:
        raise ValueError("成片取帧超时，请重选画面后再试") from error
    if process.returncode or not process.stdout:
        raise ValueError("无法读取所选画面，请确认成片可以播放并选择视频中间的一帧")
    return process.stdout


def _input_prompt(source: str, title: str, instructions: str) -> str:
    title_instruction = f"只添加清晰准确的中文标题“{title}”。" if title else ""
    if source == "video":
        base = ("以提供的成片截图为参考制作抖音漫剧封面。保留原片的主要人物、服装、场景和美术风格，"
                "重新构图突出人物表情、关系和关键动作，去除原字幕、角标和水印。")
    else:
        base = "根据以下画面要求制作抖音漫剧封面。"
    return "\n".join(part for part in (base, instructions, title_instruction) if part)


def generate(library, runner, project_id: str, episode: str, payload: dict) -> dict:
    with runner.lock:
        root, _ = library.episode_root(project_id, episode)
        runner._assert_episode_available(root, project_id, episode)
        detail = library.episode(project_id, episode)
        videos = _video_choices(root, episode, detail)
        scripts = script_refs(detail)
        script_id = str(payload.get("scriptId") or "").strip()
        source = payload.get("source") or ("script" if script_id or scripts else "manual")
        version = str(payload.get("version") or "").strip()
        title = str(payload.get("title") or "").strip()[:80]
        prompt = str(payload.get("prompt") or "").strip()[:12000]
        script_path, video, video_path = "", None, None
        if source == "video":
            video = next((item for item in videos if item["id"] == payload.get("videoId")), None)
            if not video:
                raise ValueError("请选择本集可播放的成片")
            if video["blocked"]:
                raise ValueError(video["reason"])
            if version and version != video["version"]:
                raise ValueError("成片对应的版本已变化，请关闭弹窗后重新选择")
            version = video["version"]
            frame_time = payload.get("frameTime")
            if not isinstance(frame_time, (int, float)) or not math.isfinite(frame_time) or frame_time < 0:
                raise ValueError("请从成片中选择参考画面")
            video_path = final_review.final_path({"projectRoot": str(root), "episode": episode},
                                                 {"finalVideo": {"path": video["path"]}})
            prompt = _input_prompt(source, title, prompt)
        elif source == "script":
            chosen = _selected_script(scripts, script_id)
            if not chosen:
                raise ValueError("本集没有可用剧本，可改用成片画面或填写封面提示词")
            script_text = read_script(root, chosen)
            script_path = chosen["path"]
            title = title or cover_image.script_title(script_text, chosen["name"])
            prompt = prompt or cover_image.build_script_prompt(script_text, title)
            if len(prompt) < 20:
                raise ValueError("封面提示词太短，请补充画面要求")
        elif source == "manual":
            if not prompt:
                raise ValueError("请填写封面提示词")
            prompt = _input_prompt(source, title, prompt)
        else:
            raise ValueError("请选择有效的封面来源")
        if not version:
            version = _default_version(_version_entries(root, episode, detail, videos, ""), detail)["version"]
        if not VERSION.fullmatch(version):
            raise ValueError("后期版本应形如 v001")
        _, state, blocked = _workflow(root, episode, version)
        if blocked:
            raise ValueError(blocked)
        config = runner.cover_image_config()
        credential_key = runner._cover_image_credential_key()
        available, reason = cover_image.availability(config, credential_key)
        if not available:
            raise ValueError(reason or "封面生图不可用")
        directory = output_dir(root, episode, version, state)
        operation = (root, episode.upper())
        runner.cover_generations.add(operation)

    try:
        reference, video_record = None, None
        if video_path is not None:
            before = video_path.stat()
            video_sha = digest(video_path)
            stored_sha = _final_record(state).get("sha256")
            if stored_sha and stored_sha != video_sha:
                raise ValueError("成片内容已变化，请核对文件和版本后重试")
            reference = _extract_frame(video_path, frame_time)
            after = video_path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError("选帧期间成片发生变化，请重新选择")
            video_record = {"path": video["path"], "sha256": video_sha, "frameTime": frame_time}
        covers = cover_image.generate_pair(
            config, credential_key, directory, episode, version, prompt=prompt,
            digest_fn=digest, stamp_fn=stamp, name_prefix=f"{episode}_抖音封面",
            avoid_overwrite=True, reference_image=reference)

        registered, registration_error = False, ""
        with runner.lock:
            try:
                runner._assert_episode_available(root, project_id, episode, allow_cover_generation=True)
                path, current, blocked = _workflow(root, episode, version)
                if blocked:
                    raise ValueError(blocked)
                if video_path is not None:
                    if safe_path(root, video["path"]) != video_path or digest(video_path) != video_record["sha256"]:
                        raise ValueError("生图期间成片发生变化，已将封面单独保存")
                    if path.is_file():
                        current_final = _final_record(current)
                        if not same_path(root, current_final.get("path"), video_path):
                            raise ValueError("本版工作流已关联其他成片，已将封面单独保存")
                        if current_final.get("sha256") and current_final["sha256"] != video_record["sha256"]:
                            raise ValueError("生图期间工作流中的成片发生变化，已将封面单独保存")
                    elif video["registered"]:
                        raise ValueError("生图期间本版工作流已移除，已将封面单独保存")
                    else:
                        final_review.register_imported_final(root, episode, video_path, expected_version=version)
                if path.is_file() or state:
                    register_covers(root, episode, version, covers, script_path=script_path,
                                    prompt=prompt, title=title, source=source, video=video_record)
                    registered = True
            except (FileExistsError, ValueError, OSError) as error:
                registration_error = str(error)
            detail = library.episode(project_id, episode)
    except LlmError as error:
        raise ValueError(str(error)) from error
    finally:
        with runner.lock:
            runner.cover_generations.discard(operation)

    urls = _cover_urls(detail)
    generated = []
    for kind, record in covers.items():
        relative = safe_path(root, record["path"]).relative_to(root).as_posix()
        generated.append({"kind": kind, "path": relative,
                          "url": urls.get(relative, ""), "sha256": record.get("sha256", "")})
    return {"detail": detail, "version": version, "title": title, "prompt": prompt,
            "source": source, "script": script_path, "provider": config["provider"], "model": config["model"],
            "covers": generated, "registered": registered, "registrationError": registration_error}


def register_covers(root: Path, episode: str, version: str, covers: dict, *, script_path: str,
                    prompt: str, title: str, source: str = "script", video: dict | None = None) -> tuple[dict, Path]:
    path, state, blocked = _workflow(root, episode, version)
    if not path.is_file() or not state:
        raise ValueError("本版还没有工作流记录，不能登记封面；请先生成或导入本版成片")
    if blocked:
        raise ValueError(blocked)
    records = state.get("covers")
    if records is not None and not isinstance(records, dict):
        raise ValueError("工作流封面记录格式无效，请核对后重试")
    merged = dict(records or {})
    source_record = {"source": {"script": "script_generation", "video": "video_frame", "manual": "manual_prompt"}[source],
                     "script": script_path}
    if video is not None:
        source_record["video"] = video
    for kind in ("portrait", "landscape"):
        record = covers.get(kind) or {}
        absolute = safe_path(root, str(record.get("path") or ""))
        episode_dir = safe_path(root, f"02_分集制作/{episode}")
        if episode_dir not in absolute.parents:
            raise ValueError("生成封面不属于当前集，不能登记")
        relative = absolute.relative_to(root).as_posix()
        merged[kind] = {
            "path": relative,
            "sha256": record.get("sha256") or digest(absolute),
            "ratio": record.get("ratio") or ("3:4" if kind == "portrait" else "4:3"),
            "provider": record.get("provider") or "",
            "model": record.get("model") or "",
            **source_record,
            "prompt": prompt[:4000],
            "generatedAt": record.get("observedAt") or stamp(),
        }
    state["covers"] = merged
    state["coverGeneration"] = {"generatedAt": stamp(), "version": version, "title": title,
                                **source_record, "promptSha256": digest_text(prompt),
                                "covers": {kind: {"path": merged[kind]["path"], "sha256": merged[kind]["sha256"]}
                                           for kind in ("portrait", "landscape")}}
    state["updatedAt"] = stamp()
    atomic_json(path, state)
    return state, path


def digest_text(value: str) -> str:
    import hashlib
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
