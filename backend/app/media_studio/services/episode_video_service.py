from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

import requests

from ..db import execute_sql, now_str, query_all, query_one, transaction_cursor
from .comfy_service import ComfyService
from .comfy_video_client import ComfyVideoClient
from .episode_image_prompts import resolve_scene_asset, scene_master_url
from .h3_prompt_builder import H3PromptBuilder
from .job_lease import (
    converge_orphaned_jobs,
    lease_stale_for,
    orphaned_jobs,
    start_heartbeat,
    worker_id,
    worker_owned_by_this_host,
    worker_process_alive,
)
from .project_detail_service import ProjectDetailService
from .qiniu_service import QiniuService
from ...cloud_video.base import (
    CloudVideoConnectionError,
    CloudVideoTemporaryError,
    CloudVideoRemoteTimeout,
    CloudVideoUncertainSubmitError,
    with_cloud_video_billing_caution,
)
from .timeline_rendering import (
    TimelineRenderCapabilities,
    duration_seconds,
    episode_video_render_mode,
    frame_count,
    plan_timeline_chunks,
    uses_director_timeline,
)
from ...config import settings as workbench_settings
from ...cloud_video_service import CloudVideoService
from ...credit_service import CreditService
from ...gpu_runtime import occupy_gpu
from ...minimax_h3_refine_workflow import (
    build_refine_nodes,
    continuation_workflow,
    numeric_aspect_ratio,
)
from ...provider_limits import ProviderLimitBusy, get_provider_limits
from ...storage import JobStore
from ...workflow_registry import (
    H3_STANDARD_OPTION_SCHEMA,
    H3_REFINE_OPTION_NAMES,
    clamp_cloud_video_options,
    cloud_model_for,
    coerce_bool_option,
    dashscope_profile_for_workflow,
    h3_dimensions,
    is_avatar_workflow,
    is_cloud_video_workflow,
    normalize_options,
    refine_upscale_method_value,
    workflow_for,
)


_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="h3-video")
_CLOUD_EXECUTORS: dict[str, ThreadPoolExecutor] = {}
_CLOUD_EXECUTORS_LOCK = threading.Lock()
_ACTIVE_VIDEO_STATUSES = (
    "queued",
    "preparing",
    "prompt_generation",
    "uploading",
    "comfy_queued",
    "running",
    "upscaling",
    "assembling",
    "downloading",
    "awaiting_refine",
)
_SUCCEEDED_VIDEO_STATUSES = ("completed", "succeeded")
# awaiting_refine 在等人点确认，本地线程已经退出，续租反而会骗过租约判定。
_HEARTBEATED_VIDEO_STATUSES = tuple(
    status for status in _ACTIVE_VIDEO_STATUSES if status != "awaiting_refine"
)
_SHOT_TAKE_SCOPES = frozenset({"shot", "selection"})
_EXCLUDED_TAKE_SCOPES = frozenset({"episode", "compose", "upscale"})
# 整集直出也要段级按镜落地：远端每跑完一段，那几镜就能播；Take 仍按 shot 记入历史版本。
_CHUNK_SHOT_PUBLISH_SCOPES = _SHOT_TAKE_SCOPES | {"episode"}
PROJECT_VIDEO_RESOLUTION_QUALITIES = {
    "768p": {"quality": "0.98", "refine_quality": "1.0"},
    "2k": {"quality": "2.0", "refine_quality": "2.0"},
}


def _numeric_text(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def concat_video_bytes(chunks: list[bytes]) -> bytes:
    if not chunks:
        raise RuntimeError("没有可拼接的视频分段")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("系统未安装 ffmpeg，无法合成视频")
    with tempfile.TemporaryDirectory(prefix="zly-h3-merge-") as directory:
        root = Path(directory)
        files: list[Path] = []
        for index, content in enumerate(chunks):
            path = root / f"segment-{index + 1}.mp4"
            path.write_bytes(content)
            files.append(path)
        concat = root / "concat.txt"
        concat.write_text("".join(f"file '{path.as_posix()}'\n" for path in files), encoding="utf-8")
        merged = root / "episode.mp4"
        command = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(merged)]
        completed = subprocess.run(command, capture_output=True, text=True, timeout=1800)
        if completed.returncode != 0 or not merged.exists():
            fallback = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c:v", "libx264", "-c:a", "aac", str(merged)]
            completed = subprocess.run(fallback, capture_output=True, text=True, timeout=1800)
        if completed.returncode != 0 or not merged.exists():
            raise RuntimeError(f"ffmpeg 合成失败: {completed.stderr[-1000:]}")
        return merged.read_bytes()


def split_timeline_bytes(content: bytes, durations: list[float], *, frame_rate: float | None = None) -> list[bytes]:
    if not content:
        raise RuntimeError("Timeline 成片为空，无法按镜拆分")
    if len(durations) <= 1:
        return [content]
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("系统未安装 ffmpeg，无法按镜拆分成片")
    with tempfile.TemporaryDirectory(prefix="zly-h3-split-") as directory:
        root = Path(directory)
        source = root / "timeline.mp4"
        source.write_bytes(content)
        clips: list[bytes] = []
        start = 0.0
        start_frame = 0
        for index, duration in enumerate(durations):
            length = max(0.1, float(duration or 8))
            output = root / f"shot-{index + 1}.mp4"
            if frame_rate is not None:
                if not math.isfinite(frame_rate) or frame_rate <= 0:
                    raise ValueError("视频帧率无效，无法按帧拆分")
                end_frame = round((start + length) * frame_rate)
                command = [
                    ffmpeg, "-y", "-i", str(source), "-map", "0:v:0", "-map", "0:a?",
                    "-vf", f"trim=start_frame={start_frame}:end_frame={end_frame},setpts=PTS-STARTPTS",
                    "-af", f"atrim=start={start_frame / frame_rate:.9f}:end={end_frame / frame_rate:.9f},asetpts=PTS-STARTPTS",
                    "-frames:v", str(end_frame - start_frame),
                ]
                start_frame = end_frame
            else:
                command = [ffmpeg, "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(source)]
            command.extend(["-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(output)])
            completed = subprocess.run(command, capture_output=True, text=True, timeout=1800)
            if completed.returncode != 0 or not output.exists() or not output.stat().st_size:
                raise RuntimeError(f"ffmpeg 按镜拆分失败: {(completed.stderr or '')[-1000:]}")
            clips.append(output.read_bytes())
            start += length
        return clips


def _rendered_timelines(payload: dict[str, Any]) -> list[dict[str, Any]]:
    plan = payload.get("render_plan") or {}
    chunks = plan.get("chunks") or []
    timelines = [payload.get("timeline"), *(item.get("timeline") for item in chunks if isinstance(item, dict))]
    return [timeline for timeline in timelines if isinstance(timeline, dict)]


def timeline_output_frame_rate(payload: dict[str, Any]) -> float | None:
    rates = {_numeric_text(timeline.get("frameRate") or payload.get("fps") or 24) for timeline in _rendered_timelines(payload)}
    rates = {rate for rate in rates if rate is not None and math.isfinite(rate) and rate > 0}
    return next(iter(rates)) if len(rates) == 1 else None


def timeline_output_durations(payload: dict[str, Any], shots: list[dict[str, Any]]) -> list[float]:
    """Use the submitted frame spans, which can exceed requested whole seconds."""
    by_id: dict[str, float] = {}
    for timeline in _rendered_timelines(payload):
        fps = _numeric_text(timeline.get("frameRate") or payload.get("fps") or 24)
        if fps is None or not math.isfinite(fps) or fps <= 0:
            continue
        for segment in timeline.get("segments") or []:
            if not isinstance(segment, dict):
                continue
            beat_id = str(segment.get("id") or "")
            frames = _numeric_text(segment.get("frameCount") or segment.get("length"))
            if beat_id and frames is not None and math.isfinite(frames) and frames > 0:
                by_id[beat_id] = frames / fps
    return [by_id.get(str(shot.get("beat_id") or ""), float(shot.get("duration_sec") or 8)) for shot in shots]


# 整集直出智能补跑（B2 gap_fill / B3 continue）的策略字段与 payload 键约定，
# 详见 docs/整集直出智能补跑开发计划.md；旧任务 payload 无这些键时全部走现有分支。
GAP_FILL_STRATEGY = "gap_fill"
CONTINUE_STRATEGY = "continue"
ACCEPTED_FILL_STRATEGIES = frozenset({GAP_FILL_STRATEGY, CONTINUE_STRATEGY})

_PICTURE_TAG_RE = re.compile(r"<Picture\s*\d+>", re.IGNORECASE)


def strip_picture_tags(prompt: str) -> str:
    """锚定段转为 fl2v 后不再携带 <Picture n> 图槽，提示词同步去掉悬空引用。"""
    return _PICTURE_TAG_RE.sub("", str(prompt or "")).strip()


def extract_video_tail_frame(source_url: str) -> bytes:
    """下载成片并用 ffmpeg 抽最后一帧 PNG —— B2/B3 共用的尾帧锚定原语。"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("系统未安装 ffmpeg，无法抽取锚定尾帧")
    response = requests.get(source_url, timeout=600)
    response.raise_for_status()
    if not response.content:
        raise RuntimeError("锚定成片下载为空，无法抽取尾帧")
    with tempfile.TemporaryDirectory(prefix="zly-gap-anchor-") as directory:
        root = Path(directory)
        source = root / "anchor-source.mp4"
        source.write_bytes(response.content)
        tail = root / "tail.png"
        last_error = ""
        for seek in ("-0.1", "-1"):
            completed = subprocess.run(
                [ffmpeg, "-y", "-sseof", seek, "-i", str(source), "-frames:v", "1", str(tail)],
                capture_output=True,
                timeout=300,
            )
            if completed.returncode == 0 and tail.exists() and tail.stat().st_size:
                return tail.read_bytes()
            last_error = (completed.stderr or b"")[-800:].decode("utf-8", errors="replace")
        raise RuntimeError(f"ffmpeg 抽取锚定尾帧失败: {last_error}")


class EpisodeVideoService:
    DEFAULTS = {
        "workflow": "minimax-h3-director-accel-r2v",
        "duration_per_beat": 8,
        "fps": 24,
        "frames_per_beat": 192,
        "width": 864,
        "height": 480,
        "audio_mode": "generate",
        "seed": 888,
        "steps": 20,
        "sampler": "res_multistep",
        "scheduler": "simple",
    }
    # 云端视频（GRS / MiniMax 官方 / 超算 等）逐镜执行的统一约束：官方按秒计费，时长取整秒。
    CLOUD_SHOT_MIN_SECONDS = 4
    CLOUD_SHOT_MAX_SECONDS = 15
    CLOUD_SHOT_MAX_REFERENCES = 9
    CLOUD_SHOT_REFERENCE_TIMEOUT = (15.0, 90.0)
    JOB_CONTROL_KEYS = {
        "workflow", "workflow_id", "duration_per_beat", "render_pass", "render_scope",
        "render_mode", "beat_ids", "force", "prompt_mode",
    }

    @classmethod
    def resolve_generation_options(cls, raw: dict[str, Any] | None) -> dict[str, Any]:
        incoming = dict(raw or {})
        requested = str(incoming.get("workflow") or incoming.get("workflow_id") or cls.DEFAULTS["workflow"])
        fallback_reason = ""
        try:
            definition = workflow_for(requested)
            workflow_id = definition.id
        except KeyError:
            workflow_id = cls.DEFAULTS["workflow"]
            definition = workflow_for(workflow_id)
            fallback_reason = "workflow_not_registered"
        schema = definition.option_schema
        if schema is None and definition.supports_h3_options:
            schema = H3_STANDARD_OPTION_SCHEMA
        properties = (schema or {}).get("properties", {})
        gen_raw: dict[str, Any] = {}
        for key, value in incoming.items():
            if key in cls.JOB_CONTROL_KEYS or key not in properties:
                continue
            if key == "duration":
                continue
            definition_option = properties.get(key) or {}
            if definition_option.get("type") == "boolean":
                gen_raw[key] = coerce_bool_option(
                    value, label=str(definition_option.get("label") or key),
                )
                continue
            gen_raw[key] = str(value) if key == "quality" and not isinstance(value, str) else value
        speed_enum = (properties.get("speed") or {}).get("enum") or []
        if gen_raw.get("speed") is not None and speed_enum and gen_raw["speed"] not in speed_enum:
            gen_raw.pop("speed")
        normalized = normalize_options(workflow_id, gen_raw)
        try:
            width, height = h3_dimensions(normalized)
        except (KeyError, TypeError, ValueError):
            width = int(normalized.get("width") or cls.DEFAULTS["width"])
            height = int(normalized.get("height") or cls.DEFAULTS["height"])
        try:
            duration_per_beat = float(incoming.get("duration_per_beat") or cls.DEFAULTS["duration_per_beat"])
        except (TypeError, ValueError):
            duration_per_beat = float(cls.DEFAULTS["duration_per_beat"])
        resolved = {
            **normalized,
            "workflow": workflow_id,
            "workflow_id": workflow_id,
            "width": width,
            "height": height,
            "duration_per_beat": duration_per_beat,
            "seed": secrets.randbelow(2**31 - 2) + 1,
            "sampler": str(normalized.get("sampler_name") or cls.DEFAULTS["sampler"]),
        }
        if fallback_reason:
            resolved["workflow_fallback"] = {
                "requested": requested,
                "resolved": workflow_id,
                "reason": fallback_reason,
            }
        from ...director_assistant.model_context import current_model
        if current_model():
            resolved["assistant_model_id"] = current_model()
        return resolved

    @staticmethod
    def _requested_beat_ids(options: dict[str, Any] | None) -> list[str] | None:
        if not options or "beat_ids" not in options:
            return None
        raw = options.get("beat_ids")
        if not isinstance(raw, list):
            raise ValueError("beat_ids 必须是镜头 ID 列表")
        ids: list[str] = []
        seen: set[str] = set()
        for item in raw:
            beat_id = str(item or "").strip()
            if beat_id and beat_id not in seen:
                seen.add(beat_id)
                ids.append(beat_id)
        return ids

    @staticmethod
    def confirmed_video_resolution(project_id: str) -> str:
        row = query_one("SELECT settings_json FROM ai_projects WHERE id=%s", (project_id,))
        if not row:
            return ""
        try:
            settings = json.loads(row.get("settings_json") or "{}")
        except (TypeError, ValueError):
            return ""
        extra = settings.get("extra") if isinstance(settings, dict) else None
        resolution = str((extra or {}).get("video_resolution") or "").strip().lower()
        return resolution if resolution in PROJECT_VIDEO_RESOLUTION_QUALITIES else ""

    @classmethod
    def apply_confirmed_video_resolution(
        cls,
        project_id: str,
        options: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """The clarification answer is a production lock, not a UI default."""
        incoming = dict(options or {})
        resolution = cls.confirmed_video_resolution(project_id)
        if not resolution:
            return incoming
        workflow_id = str(incoming.get("workflow") or incoming.get("workflow_id") or cls.DEFAULTS["workflow"])
        try:
            properties = (workflow_for(workflow_id).option_schema or {}).get("properties") or {}
        except KeyError:
            properties = {}
        refine = incoming.get("refine_enabled")
        refine_enabled = refine is True or str(refine).lower() in {"1", "true", "yes", "on"}
        field = "refine_quality" if refine_enabled else "quality"
        spec = properties.get(field) or {}
        enum = [str(item) for item in spec.get("enum") or []]
        if not enum:
            return incoming
        desired = PROJECT_VIDEO_RESOLUTION_QUALITIES[resolution][field]
        if desired not in enum:
            numeric = [(float(item), item) for item in enum if _numeric_text(item) is not None]
            if not numeric:
                return incoming
            desired = max(numeric)[1]
        incoming[field] = desired
        return incoming

    @classmethod
    def generate_episode_videos(
        cls,
        project_id: str,
        episode_id: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        incoming = dict(options or {})
        strategy = str(incoming.pop("strategy", "") or "").strip().lower()
        beat_ids = cls._requested_beat_ids(incoming)
        force = bool(incoming.pop("force", False)) or bool(beat_ids)
        incoming.pop("beat_ids", None)
        settings = cls.resolve_generation_options(incoming)
        workflow_id = str(settings.get("workflow") or cls.DEFAULTS["workflow"])
        render_mode = episode_video_render_mode(workflow_id)
        if render_mode == "episode":
            if beat_ids is not None and not beat_ids:
                raise ValueError("请先勾选要生成的镜头")
            # strategy 只对整集（无勾选）提交生效；勾选式 selection 收到时忽略，保持旧前端兼容。
            if beat_ids is None:
                if strategy and strategy not in ACCEPTED_FILL_STRATEGIES:
                    raise ValueError("strategy 仅支持 gap_fill 或 continue")
                if strategy:
                    fill_result = cls._submit_episode_fill_jobs(project_id, episode_id, incoming, strategy)
                    if fill_result is not None:
                        return fill_result
            created = cls.create_job(
                project_id,
                episode_id,
                beat_ids=beat_ids,
                render_scope="episode" if beat_ids is None else "selection",
                options=incoming,
            )
            shot_count = len(beat_ids) if beat_ids is not None else 0
            return {
                **created,
                "render_mode": "episode",
                "job_ids": [created["job_id"]],
                "submitted": 1,
                "shot_count": shot_count or created.get("shot_count") or 1,
                "skipped": 0,
            }

        if beat_ids is not None and not beat_ids:
            raise ValueError("请先勾选要生成的镜头")

        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        assets = ProjectDetailService.list_assets(project_id)
        shots = cls._prepare_shots(detail, assets, beat_ids=beat_ids)
        if beat_ids is not None:
            wanted = set(beat_ids)
            shots = [shot for shot in shots if str(shot.get("beat_id") or "") in wanted]
            missing = [beat_id for beat_id in beat_ids if beat_id not in {str(shot.get("beat_id") or "") for shot in shots}]
            if missing:
                raise ValueError("指定的镜头不存在或无法生成视频：" + "、".join(missing))
        beats_by_id = {str(beat.get("id") or ""): beat for beat in (detail.get("beats") or [])}
        cls._assert_can_enqueue(project_id, episode_id, "shot")
        active_beat_ids = {
            cls._job_beat_id(cls._job_payload(row))
            for row in cls._active_video_jobs(project_id, episode_id)
            if str(cls._job_payload(row).get("render_scope") or "shot") == "shot"
        }
        job_ids: list[str] = []
        skipped = 0
        skip_existing = beat_ids is None and not force
        for shot in shots:
            beat_id = str(shot.get("beat_id") or "")
            beat = beats_by_id.get(beat_id) or {}
            if skip_existing and str(beat.get("video_url") or "").strip():
                skipped += 1
                continue
            if beat_id in active_beat_ids:
                skipped += 1
                continue
            created = cls.create_job(
                project_id,
                episode_id,
                beat_id=beat_id,
                render_scope="shot",
                options=incoming,
            )
            job_ids.append(str(created["job_id"]))
        if not job_ids:
            if beat_ids is not None:
                raise ValueError("勾选的镜头都在生成中，请稍后再试或到「全部任务」查看进度。")
            raise ValueError("全部镜头已有成片或正在生成，请点「重新生成本镜」或前往合成。")
        return {
            "render_mode": "shot",
            "job_id": job_ids[0],
            "job_ids": job_ids,
            "submitted": len(job_ids),
            "skipped": skipped,
            "status": "queued",
            "render_scope": "shot",
        }

    @classmethod
    def _episode_fill_context(
        cls,
        project_id: str,
        episode_id: str,
    ) -> tuple[list[dict[str, Any]], set[str], dict[str, dict[str, Any]]]:
        """整集补跑上下文：sequence 有序 beats、进行中任务覆盖的 beat 集合、已出片 beat 映射。"""
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        beats = sorted(
            (
                beat for beat in (detail.get("beats") or [])
                if isinstance(beat, dict) and str(beat.get("id") or "")
            ),
            key=lambda item: int(item.get("sequence") or 0),
        )
        active_beat_ids: set[str] = set()
        for row in cls._active_video_jobs(project_id, episode_id):
            active_beat_ids |= cls._job_beat_ids(cls._job_payload(row))
        rendered = {
            str(beat.get("id") or ""): beat
            for beat in beats
            if str(beat.get("video_url") or "").strip()
        }
        return beats, active_beat_ids, rendered

    @classmethod
    def _compute_gap_segments(
        cls,
        beats: list[dict[str, Any]],
        active_beat_ids: set[str],
    ) -> list[dict[str, Any]]:
        """整集补跑区间划分（后端唯一权威）：最大连续「未出片且无进行中任务」的镜头段。

        每段附带 anchor_beat_id = 段首镜前面最近的已出片镜头（无前缀时为空），
        供执行器做尾帧锚定；算法镜像见前端 computeEpisodeGapSegments（仅做预期展示）。
        """
        segments: list[dict[str, Any]] = []
        current: list[dict[str, Any]] = []
        anchor_beat_id = ""
        for beat in beats:
            beat_id = str(beat.get("id") or "")
            rendered_beat = bool(str(beat.get("video_url") or "").strip())
            if rendered_beat or beat_id in active_beat_ids:
                if current:
                    segments.append({
                        "beat_ids": [str(item.get("id") or "") for item in current],
                        "anchor_beat_id": anchor_beat_id,
                    })
                    current = []
                if rendered_beat:
                    anchor_beat_id = beat_id
                continue
            current.append(beat)
        if current:
            segments.append({
                "beat_ids": [str(item.get("id") or "") for item in current],
                "anchor_beat_id": anchor_beat_id,
            })
        return segments

    @classmethod
    def _anchor_source_url_for_beat(
        cls,
        project_id: str,
        episode_id: str,
        beat: dict[str, Any],
    ) -> str:
        """尾帧锚定素材：优先本镜独立成片（shot_clip_urls），回退 beat.video_url。"""
        beat_id = str(beat.get("id") or "")
        fallback = str(beat.get("video_url") or "").strip()
        try:
            _, payload = cls._source_generation_job_for_beat(project_id, episode_id, beat_id)
        except Exception:
            payload = {}
        clips = payload.get("shot_clip_urls") if isinstance(payload, dict) else None
        clip_url = str((clips or {}).get(beat_id) or "").strip() if isinstance(clips, dict) else ""
        return clip_url or fallback

    @classmethod
    def _submit_episode_fill_jobs(
        cls,
        project_id: str,
        episode_id: str,
        options: dict[str, Any],
        strategy: str,
    ) -> dict[str, Any] | None:
        """整集补跑编排（B2 gap_fill / B3 continue）。

        返回 None 表示无缺口可补（全部未出片），调用方回落普通整集直出；
        否则返回多任务提交结果，strategy 回显实际执行策略。
        """
        beats, active_beat_ids, rendered = cls._episode_fill_context(project_id, episode_id)
        if strategy == CONTINUE_STRATEGY:
            continue_result = cls._submit_continue_job(
                project_id, episode_id, options, beats, active_beat_ids, rendered,
            )
            if continue_result is not None:
                return continue_result
            # 不构成连续前缀（如 1、3、5 交错）→ 自动回退 gap_fill，响应回显实际策略。
            strategy = GAP_FILL_STRATEGY
        if not rendered:
            return None
        segments = cls._compute_gap_segments(beats, active_beat_ids)
        if not segments:
            raise ValueError("全部镜头已有成片或正在生成，无需补跑")
        job_ids: list[str] = []
        segment_total = len(segments)
        submitted_shots = 0
        for index, segment in enumerate(segments, start=1):
            segment_beat_ids = [str(item) for item in segment.get("beat_ids") or []]
            if not segment_beat_ids:
                continue
            anchor_beat_id = str(segment.get("anchor_beat_id") or "")
            anchor_url = ""
            if anchor_beat_id:
                anchor_url = cls._anchor_source_url_for_beat(
                    project_id, episode_id, rendered.get(anchor_beat_id) or {},
                )
            created = cls.create_job(
                project_id,
                episode_id,
                beat_ids=segment_beat_ids,
                render_scope="selection",
                options=options,
                payload_extra={
                    "strategy": GAP_FILL_STRATEGY,
                    "gap_fill": True,
                    "segment_index": index,
                    "segment_total": segment_total,
                    "anchor_beat_id": anchor_beat_id,
                    "anchor_source_url": anchor_url,
                },
            )
            job_ids.append(str(created["job_id"]))
            submitted_shots += len(segment_beat_ids)
        if not job_ids:
            raise ValueError("没有可补跑的镜头区间")
        return {
            "render_mode": "episode",
            "strategy": GAP_FILL_STRATEGY,
            "job_id": job_ids[0],
            "job_ids": job_ids,
            "submitted": submitted_shots,
            "skipped": max(0, len(beats) - submitted_shots),
            "segment_count": segment_total,
            "status": "queued",
            "render_scope": "selection",
        }

    @classmethod
    def _submit_continue_job(
        cls,
        project_id: str,
        episode_id: str,
        options: dict[str, Any],
        beats: list[dict[str, Any]],
        active_beat_ids: set[str],
        rendered: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        """B3 续写式整集直出：已出片构成连续前缀 [1..k] 时剔除前缀整集续写。

        首镜锚定前缀尾帧；成片合并时前缀部分直接取已有成片文件参与 ffmpeg_concat。
        不构成前缀时返回 None，由调用方回退 gap_fill。
        """
        if not rendered:
            return None
        prefix: list[dict[str, Any]] = []
        for index, beat in enumerate(beats):
            if str(beat.get("id") or "") not in rendered:
                break
            if int(beat.get("sequence") or 0) != index + 1:
                break
            prefix.append(beat)
        if not prefix:
            return None
        # 已出片必须恰好等于前缀（如 1、3 已出片则不构成 [1..k] 前缀），否则回退 gap_fill。
        if {str(beat.get("id") or "") for beat in prefix} != set(rendered):
            return None
        if len(prefix) >= len(beats):
            raise ValueError("全部镜头已有成片，无需补跑")
        remaining = beats[len(prefix):]
        busy = [
            str(beat.get("id") or "") for beat in remaining
            if str(beat.get("id") or "") in active_beat_ids
        ]
        if busy:
            raise ValueError("续写区间内有镜头正在生成中，请稍后再试")
        prefix_urls: list[str] = []
        for beat in prefix:
            url = cls._anchor_source_url_for_beat(project_id, episode_id, beat)
            if url:
                prefix_urls.append(url)
        anchor_beat = prefix[-1]
        anchor_sequence = int(anchor_beat.get("sequence") or 0)
        created = cls.create_job(
            project_id,
            episode_id,
            beat_ids=[str(beat.get("id") or "") for beat in remaining],
            render_scope="episode",
            scope_lock=True,
            scope_label=f"整集续写（从第 {anchor_sequence + 1} 镜起）",
            options=options,
            payload_extra={
                "strategy": CONTINUE_STRATEGY,
                "anchor_beat_id": str(anchor_beat.get("id") or ""),
                "anchor_source_url": prefix_urls[-1] if prefix_urls else "",
                "anchor_sequence": anchor_sequence,
                "anchor_prefix_urls": prefix_urls,
            },
        )
        return {
            "render_mode": "episode",
            "strategy": CONTINUE_STRATEGY,
            "job_id": str(created["job_id"]),
            "job_ids": [str(created["job_id"])],
            "submitted": len(remaining),
            "skipped": len(prefix),
            "shot_count": len(remaining),
            "segment_count": 1,
            "anchor_sequence": anchor_sequence,
            "status": "queued",
            "render_scope": "episode",
        }

    @classmethod
    def _source_generation_job_for_beat(
        cls, project_id: str, episode_id: str, beat_id: str, source_url: str = ""
    ) -> tuple[str, dict[str, Any]]:
        """Locate the video_generation job that produced this beat, newest first."""
        wanted = str(beat_id or "").strip()
        if not wanted:
            return "", {}
        wanted_url = str(source_url or "").strip()
        try:
            rows = query_all(
                """
                SELECT id, result_url, payload_json FROM ai_project_jobs
                WHERE project_id = %s AND job_type = 'video_generation'
                  AND status IN ('completed', 'succeeded')
                ORDER BY updated_at DESC
                LIMIT 80
                """,
                (project_id,),
            )
        except Exception:
            return "", {}
        for row in rows or []:
            payload = cls._job_payload(row)
            if str(payload.get("episode_id") or "") != str(episode_id):
                continue
            if str(payload.get("render_scope") or "") == "upscale":
                continue
            if wanted not in cls._job_beat_ids(payload):
                continue
            if wanted_url and cls._original_video_url_from_job(row, payload) != wanted_url:
                continue
            return str(row.get("id") or ""), payload
        return "", {}

    @classmethod
    def build_smart_clarify_workflow(
        cls, source_payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Attach the second pass to the source shot's own seeded graph.

        Replaying the stored graph instead of re-submitting a generation job is what
        keeps 智能超清 the *same* take: same seed, same prompt snapshot, same timeline,
        so ComfyUI can reuse its first-pass cache and only the refine runs. The clarity
        policy comes from the source job, never from the clicked request, so two people
        clarifying the same shot get the same canvas.
        """
        scope = str(source_payload.get("render_scope") or "")
        if scope in {"episode", "compose"}:
            raise ValueError("整集直出和拼接片不能智能超清，请到剧集工坊对单个镜头操作。")
        workflow = source_payload.get("workflow_request")
        if not isinstance(workflow, dict) or not workflow:
            raise ValueError("原任务没有留存可复用的生成图，无法智能超清；请重新生成该镜头。")
        director_id = next(
            (
                node_id for node_id, node in workflow.items()
                if isinstance(node, dict) and node.get("class_type") == "MiniMaxH3Director"
            ),
            "",
        )
        if not director_id:
            raise ValueError("只有 H3 Director 工作流的镜头支持智能超清。")
        if is_avatar_workflow(str(source_payload.get("workflow_id") or "")):
            raise ValueError("数字人口播镜头不支持智能超清：二采会脱离口播音频驱动。")
        director_inputs = workflow[director_id].get("inputs") or {}
        if "refine" in director_inputs:
            raise ValueError("本镜生成时已开启二采精修，无需再次智能超清。")
        first_pass_model = director_inputs.get("model")
        if not isinstance(first_pass_model, list) or len(first_pass_model) != 2:
            raise ValueError("原任务的生成图缺少可用的模型链路，无法智能超清。")
        length = int(director_inputs.get("total_frames") or 0)
        if length <= 0:
            raise ValueError("原任务缺少帧数，无法智能超清。")
        refine_quality = str(source_payload.get("refine_quality") or "1.0")
        refine_mode = str(source_payload.get("refine_quality_mode") or "auto")
        refine_nodes, refine_link = build_refine_nodes(
            str(director_inputs.get("task_type") or "fl2av"),
            refine_quality=refine_quality,
            aspect_ratio=numeric_aspect_ratio(source_payload),
            length=length,
            first_pass_model=list(first_pass_model),
            refine_mode=refine_mode,
            upscale_method=refine_upscale_method_value(source_payload),
        )
        clarified: dict[str, Any] = {
            node_id: {**node, "inputs": dict(node.get("inputs") or {})}
            for node_id, node in workflow.items()
            if isinstance(node, dict)
        }
        clarified.update(refine_nodes)
        clarified[director_id]["inputs"]["refine"] = refine_link
        clarified[director_id]["inputs"]["clear_vram_before_refine"] = True
        refine_node = next(
            (
                node["inputs"] for node in refine_nodes.values()
                if node.get("class_type") == "MiniMaxH3DirectorRefine"
            ),
            {},
        )
        summary = {
            "frames": length,
            "megapixels": float(refine_node.get("megapixels") or 0),
            "width": int(refine_node.get("width") or 0),
            "height": int(refine_node.get("height") or 0),
            "upscale_method": str(refine_node.get("upscale_method") or ""),
            "refine_quality": refine_quality,
            "refine_quality_mode": refine_mode,
        }
        return clarified, summary

    @classmethod
    def create_upscale_job(
        cls,
        project_id: str,
        episode_id: str,
        beat_id: str,
        options: dict[str, Any] | None = None,
        *,
        source_url: str | None = None,
        source_job_id: str | None = None,
        duration_sec: float | None = None,
        sequence: Any = None,
    ) -> dict[str, Any]:
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        beat = cls._find_episode_beat(detail.get("beats") or [], beat_id, sequence)
        if not beat:
            raise ValueError("指定的镜头不存在")
        resolved_source = str(source_url or beat.get("video_url") or "").strip()
        if not resolved_source:
            resolved_source = cls._completed_video_url_for_beat(project_id, episode_id, str(beat.get("id") or beat_id))
        if not resolved_source:
            raise ValueError("该镜头还没有成片，无法智能超清")
        shot = dict(beat)
        if duration_sec is not None:
            shot["duration_sec"] = duration_sec
        return cls._enqueue_upscale_job(
            project_id=project_id,
            episode_id=episode_id,
            detail=detail,
            source_url=resolved_source,
            options=options,
            beat=shot,
            beat_id=str(beat.get("id") or beat_id),
            source_job_id=source_job_id,
        )

    @classmethod
    def create_upscale_job_from_video_job(
        cls,
        project_id: str,
        job_id: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = query_one(
            "SELECT * FROM ai_project_jobs WHERE id = %s AND project_id = %s",
            (job_id, project_id),
        )
        if not row or row.get("job_type") != "video_generation":
            raise ValueError("视频任务不存在")
        if row.get("status") not in {"completed", "succeeded"}:
            raise ValueError("成片成功后才能智能超清")
        payload = cls._job_payload(row)
        scope = str(payload.get("render_scope") or "")
        if scope == "upscale":
            raise ValueError("已经智能超清的任务不能再次超清")
        episode_id = str(payload.get("episode_id") or "").strip()
        if not episode_id:
            raise ValueError("该视频任务没有关联分集")
        source_url = cls._original_video_url_from_job(row, payload)
        if not source_url:
            raise ValueError("该任务还没有成片，无法智能超清")
        beat_ids = cls._job_beat_ids(payload)
        if scope == "selection" and len(beat_ids) > 1:
            raise ValueError("多镜任务请到剧集工坊逐镜点「智能超清」")
        shots = payload.get("shots") or payload.get("source_shots") or []
        duration = None
        sequence = None
        if isinstance(shots, list) and shots:
            if scope in {"episode", "compose"} or len(beat_ids) != 1:
                duration = sum(duration_seconds(item) for item in shots if isinstance(item, dict))
            else:
                duration = duration_seconds(shots[0] if isinstance(shots[0], dict) else {})
            first = shots[0] if isinstance(shots[0], dict) else {}
            sequence = first.get("sequence")
        beat_id = next(iter(beat_ids), "") if len(beat_ids) == 1 else ""
        if beat_id and scope not in {"episode", "compose"}:
            try:
                return cls.create_upscale_job(
                    project_id,
                    episode_id,
                    beat_id,
                    options,
                    source_url=source_url,
                    source_job_id=job_id,
                    duration_sec=duration,
                    sequence=sequence,
                )
            except ValueError as err:
                if "指定的镜头不存在" not in str(err):
                    raise
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        shot = {
            "id": "",
            "sequence": sequence or "成片",
            "duration_sec": duration or float(payload.get("duration_per_beat") or cls.DEFAULTS["duration_per_beat"]),
        }
        return cls._enqueue_upscale_job(
            project_id=project_id,
            episode_id=episode_id,
            detail=detail,
            source_url=source_url,
            options=options,
            beat=shot,
            beat_id="",
            source_job_id=job_id,
            title_label=str(sequence or "成片"),
        )

    @classmethod
    def _submit_job(cls, job_id: str) -> None:
        """入队即续租：本进程成为该行的认领者，心跳线程随之开始续租。"""
        start_heartbeat("video_generation", _HEARTBEATED_VIDEO_STATUSES)
        executor = _EXECUTOR
        limits = get_provider_limits()
        if limits is not None and limits.has_enabled_policy("video"):
            row = query_one("SELECT payload_json FROM ai_project_jobs WHERE id = %s", (job_id,)) or {}
            try:
                payload = json.loads(row.get("payload_json") or "{}")
            except ValueError:
                payload = {}
            workflow_id = (payload.get("workflow_id") or "") if isinstance(payload, dict) else ""
            if is_cloud_video_workflow(workflow_id):
                definition = workflow_for(workflow_id)
                provider = definition.cloud_provider or ""
                model = cloud_model_for(workflow_id, payload.get("cloud_base_options") or {}) or ""
                if limits.enabled(provider, "video", model):
                    with _CLOUD_EXECUTORS_LOCK:
                        executor = _CLOUD_EXECUTORS.get(provider)
                        if executor is None:
                            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"cloud-video-{provider}")
                            _CLOUD_EXECUTORS[provider] = executor
        executor.submit(cls._run_job, job_id)

    @classmethod
    def _enqueue_upscale_job(
        cls,
        *,
        project_id: str,
        episode_id: str,
        detail: dict[str, Any],
        source_url: str,
        options: dict[str, Any] | None,
        beat: dict[str, Any],
        beat_id: str,
        source_job_id: str | None = None,
        title_label: str | None = None,
    ) -> dict[str, Any]:
        incoming = dict(options or {})
        incoming.pop("beat_ids", None)
        incoming.pop("force", None)
        incoming.pop("engine", None)
        incoming.pop("upscale_engine", None)
        # 智能超清只跑二采，清晰度沿用本镜生成时的快照；请求里带的 refine_* 一律忽略，
        # 否则数字人口播会因为出现 refine_* 而被注册表拒绝。
        for key in H3_REFINE_OPTION_NAMES:
            incoming.pop(key, None)
        settings = {**cls.DEFAULTS, **cls.resolve_generation_options(incoming)}
        workflow_id = str(settings.get("workflow") or cls.DEFAULTS["workflow"])
        source_row_id = str(source_job_id or "").strip()
        source_payload: dict[str, Any] = {}
        if source_row_id:
            source_payload = cls._job_payload(
                query_one("SELECT payload_json FROM ai_project_jobs WHERE id = %s", (source_row_id,))
            )
            if not source_payload:
                raise ValueError("找不到本镜头的原始生成任务，无法智能超清。")
        else:
            source_row_id, source_payload = cls._source_generation_job_for_beat(
                project_id, episode_id, beat_id, source_url,
            )
            if not source_payload:
                raise ValueError("找不到本镜头的原始生成任务，无法智能超清；请先生成该镜头。")
        clarify_workflow, clarify_summary = cls.build_smart_clarify_workflow(source_payload)
        cls._assert_can_enqueue(
            project_id,
            episode_id,
            "upscale",
            beat_id=str(beat_id) or None,
            source_job_id=source_row_id,
        )
        comfy_config = ComfyService.get_config()
        comfy = ComfyVideoClient(comfy_config.base_url)
        comfy.ping()
        jid = f"job-{uuid.uuid4().hex[:12]}"
        timestamp = now_str()
        sequence = title_label or beat.get("sequence") or "?"
        payload = {
            **settings,
            "refine_enabled": True,
            "refine_preview": False,
            "refine_quality": clarify_summary["refine_quality"],
            "refine_quality_mode": clarify_summary["refine_quality_mode"],
            "refine_upscale_method": clarify_summary["upscale_method"],
            "model": "智能超清（H3 二采）",
            "api_endpoint": f"{comfy_config.base_url}/prompt",
            "target_type": "shot_upscale" if beat_id else "episode_upscale",
            "render_scope": "upscale",
            "render_mode": "shot" if beat_id else "episode",
            "workflow_id": workflow_id,
            "project_id": project_id,
            "episode_id": episode_id,
            "beat_id": str(beat_id or ""),
            "beat_ids": [str(beat_id)] if beat_id else [],
            "source_job_id": source_row_id,
            "episode_number": detail.get("number"),
            "episode_title": detail.get("title") or "",
            "shot_count": 1,
            "source_video_url": source_url,
            "comfy_base_url": comfy_config.base_url,
            "clarify_workflow": clarify_workflow,
            "clarify_summary": clarify_summary,
            "source_shots": [{
                "beat_id": str(beat_id or ""),
                "sequence": sequence,
                "video_url": source_url,
                "duration_sec": duration_seconds(beat),
            }],
            "shots": [],
            "render_plan": {"status": "queued", "chunks": [], "assembly": None},
        }
        execute_sql(
            """
            INSERT INTO ai_project_jobs
            (id, project_id, job_type, title, status, progress, result_url, payload_json,
             created_at, updated_at, worker_id, lease_updated_at)
            VALUES (%s, %s, 'video_generation', %s, 'queued', 0, NULL, %s, %s, %s, %s, %s)
            """,
            (
                jid,
                project_id,
                f"智能超清：第 {detail.get('number')} 集 Beat {sequence}",
                json.dumps(payload, ensure_ascii=False),
                timestamp,
                timestamp,
                worker_id(),
                timestamp,
            ),
        )
        cls._submit_job(jid)
        return {
            "job_id": jid,
            "status": "queued",
            "render_scope": "upscale",
            "render_mode": payload["render_mode"],
            "shot_count": 1,
        }

    @classmethod
    def create_job(
        cls,
        project_id: str,
        episode_id: str,
        *,
        beat_id: str | None = None,
        beat_ids: list[str] | None = None,
        render_scope: str = "episode",
        options: dict[str, Any] | None = None,
        payload_extra: dict[str, Any] | None = None,
        scope_lock: bool = False,
        scope_label: str | None = None,
    ) -> dict[str, Any]:
        prompt_mode = str((options or {}).get("prompt_mode") or "h3").strip().lower()
        if prompt_mode not in {"h3", "program"}:
            raise ValueError("prompt_mode 仅支持 h3 或 program")
        options = cls.apply_confirmed_video_resolution(project_id, options)
        settings = {**cls.DEFAULTS, **cls.resolve_generation_options(options)}
        workflow_id = str(settings.get("workflow") or cls.DEFAULTS["workflow"])
        render_mode = episode_video_render_mode(workflow_id)
        try:
            model_name = workflow_for(workflow_id).name
        except KeyError:
            model_name = "MiniMax H3"

        selected_ids: list[str] = []
        if beat_id:
            selected_ids = [str(beat_id)]
        elif beat_ids:
            seen: set[str] = set()
            for item in beat_ids:
                item_id = str(item or "").strip()
                if item_id and item_id not in seen:
                    seen.add(item_id)
                    selected_ids.append(item_id)

        if selected_ids and not (scope_lock and render_scope == "episode"):
            # 整集续写（B3）按 beat 子集建任务但保持 episode 编排；其余情况勾选即 selection/shot。
            render_scope = "shot" if len(selected_ids) == 1 else "selection"
        elif not selected_ids:
            if render_mode == "shot":
                raise ValueError("逐镜工作流必须指定 Beat，请使用一键生成或「生成本镜」")
            render_scope = "episode"
        if render_scope == "episode":
            cls._apply_render_scope_settings(settings, render_scope)

        if is_cloud_video_workflow(workflow_id):
            # 云端视频按秒计费、一次出一支片，只做逐镜/选中镜头；整集直出仍由本地 H3 负责。
            return cls._create_cloud_shot_job(
                project_id,
                episode_id,
                workflow_id=workflow_id,
                settings=settings,
                options=options or {},
                selected_ids=selected_ids,
                render_scope=render_scope,
                prompt_mode=prompt_mode,
                model_name=model_name,
            )

        llm = H3PromptBuilder.ensure_available()
        comfy_config = ComfyService.get_config()
        comfy = ComfyVideoClient(comfy_config.base_url)
        task_type = comfy.preflight(require_director=uses_director_timeline(workflow_id))
        cls._assert_can_enqueue(
            project_id,
            episode_id,
            render_scope,
            beat_id=selected_ids[0] if len(selected_ids) == 1 else None,
            beat_ids=selected_ids or None,
        )

        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        assets = ProjectDetailService.list_assets(project_id)
        shots = cls._prepare_shots(detail, assets, beat_ids=selected_ids or None)
        for shot in shots:
            shot["aspect_ratio"] = str(settings.get("aspect_ratio") or "")
        if selected_ids and not shots:
            raise ValueError("指定的 Beat 不存在或无法生成视频")
        program_preview_shots: list[dict[str, Any]] = []
        if prompt_mode == "program":
            prompts = H3PromptBuilder.build_prompts(
                shots, aspect_ratio=str(settings.get("aspect_ratio") or ""),
            )
            program_preview_shots = [
                {**shot, "prompt": prompt} for shot, prompt in zip(shots, prompts)
            ]
        if options:
            settings["render_pass"] = str(options.get("render_pass") or "final")
        jid = f"job-{uuid.uuid4().hex[:12]}"
        timestamp = now_str()
        if render_scope == "shot":
            scope_label_text = f"Beat {shots[0].get('sequence')}"
        elif render_scope == "selection":
            sequences = "、".join(str(shot.get("sequence") or "") for shot in shots)
            scope_label_text = f"选中 {len(shots)} 镜（Beat {sequences}）"
        else:
            scope_label_text = scope_label or "整集"
        payload = {
            **settings,
            "model": model_name,
            "api_endpoint": f"{comfy_config.base_url}/prompt",
            "target_type": "shot_video" if render_scope in {"shot", "selection"} else "episode_video",
            "render_scope": render_scope,
            "render_mode": render_mode,
            "render_pass": str((options or {}).get("render_pass") or "final"),
            "prompt_mode": prompt_mode,
            "workflow_id": workflow_id,
            "project_id": project_id,
            "episode_id": episode_id,
            "beat_id": selected_ids[0] if selected_ids else "",
            "beat_ids": selected_ids,
            "episode_number": detail.get("number"),
            "episode_title": detail.get("title") or "",
            "shot_count": len(shots),
            "total_frames": sum(int(shot.get("frame_count") or 192) for shot in shots),
            "total_duration_seconds": sum(float(shot.get("duration_sec") or 8) for shot in shots),
            "llm_model": llm["model"],
            "comfy_base_url": comfy_config.base_url,
            "task_type": task_type,
            "source_shots": shots,
            "shots": program_preview_shots,
            "render_plan": {"status": "queued", "chunks": [], "assembly": None},
        }
        if payload_extra:
            payload.update(payload_extra)
        if prompt_mode == "program":
            payload["prompt_source"] = "program_preview"
            payload["prompt_warning"] = "本次提交使用程序装箱预览，未使用 H3 六段式提示词。"
        execute_sql(
            """
            INSERT INTO ai_project_jobs
            (id, project_id, job_type, title, status, progress, result_url, payload_json,
             created_at, updated_at, worker_id, lease_updated_at)
            VALUES (%s, %s, 'video_generation', %s, 'queued', 0, NULL, %s, %s, %s, %s, %s)
            """,
                (
                    jid,
                    project_id,
                    f"生成{scope_label_text}视频：第 {detail.get('number')} 集 {detail.get('title') or ''}",
                json.dumps(payload, ensure_ascii=False),
                timestamp,
                timestamp,
                worker_id(),
                timestamp,
            ),
        )
        cls._submit_job(jid)
        return {
            "job_id": jid,
            "status": "queued",
            "render_scope": render_scope,
            "render_mode": render_mode,
            "shot_count": len(shots),
        }

    @classmethod
    def _create_cloud_shot_job(
        cls,
        project_id: str,
        episode_id: str,
        *,
        workflow_id: str,
        settings: dict[str, Any],
        options: dict[str, Any],
        selected_ids: list[str],
        render_scope: str,
        prompt_mode: str,
        model_name: str,
    ) -> dict[str, Any]:
        """云端视频逐镜任务：一次任务只出选中镜头的成片，产物按镜回写 take。

        与本地 H3 的差别只在执行器：这里预先校验参考图、把分镜时长取整夹到厂商允许区间，
        并按「档位 × 分辨率 × 秒数」预扣积分；失败在 `_run_cloud_job` 内全额退回。
        """
        if render_scope not in {"shot", "selection"} or not selected_ids:
            raise ValueError(
                "云端视频模型按次计费、一次只出一支片，仅支持「生成本镜」或选中镜头批量生成；"
                "整集直出请改用本地 H3 工作流。",
            )
        definition = workflow_for(workflow_id)
        dashscope_profile = dashscope_profile_for_workflow(workflow_id)
        if dashscope_profile:
            available, reason = CloudVideoService.instance().workflow_availability("dashscope", workflow_id)
            if not available:
                raise ValueError(reason or "百炼视频工作流不可用。")
        cls._assert_can_enqueue(
            project_id,
            episode_id,
            render_scope,
            beat_id=selected_ids[0] if len(selected_ids) == 1 else None,
            beat_ids=selected_ids,
        )
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        assets = ProjectDetailService.list_assets(project_id)
        shots = cls._prepare_shots(detail, assets, beat_ids=selected_ids)

        model = str(settings.get("model") or definition.cloud_model or "")
        min_seconds = 5 if model == "MiniMax-H3-Max" else cls.CLOUD_SHOT_MIN_SECONDS
        reference_limit = min(
            int(definition.max_references or cls.CLOUD_SHOT_MAX_REFERENCES),
            cls.CLOUD_SHOT_MAX_REFERENCES,
        )
        prepared: list[dict[str, Any]] = []
        for shot in shots:
            sequence = shot.get("sequence")
            references = [
                str(url).strip() for url in (shot.get("reference_urls") or [])
                if str(url).strip().startswith(("http://", "https://"))
            ]
            if not references:
                raise ValueError(
                    f"镜 {sequence} 缺少可用的角色/场景参考图：云端参考生视频至少需要 1 张参考图。",
                )
            if len(references) > reference_limit:
                # 官方单次最多 9 张参考图：按角色在前、场景在后的既有顺序截断，避免静默丢主体。
                references = references[:reference_limit]
            requested_seconds = float(shot.get("duration_sec") or 5)
            duration = max(min_seconds, min(cls.CLOUD_SHOT_MAX_SECONDS, int(round(requested_seconds))))
            if dashscope_profile:
                duration = int(clamp_cloud_video_options(workflow_id, {"duration": requested_seconds})["duration"])
            prepared.append({
                **shot,
                "reference_urls": references,
                "cloud_duration": duration,
                "cloud_duration_requested": requested_seconds,
            })

        cloud_base_options = {
            key: value for key, value in settings.items()
            if key in {"model", "resolution", "aspect_ratio", "generate_audio"}
            and value not in (None, "")
        }
        cloud_base_options.setdefault("model", model)
        if dashscope_profile:
            cloud_base_options = normalize_options(
                workflow_id, clamp_cloud_video_options(workflow_id, cloud_base_options),
            )
        total_seconds = sum(int(shot["cloud_duration"]) for shot in prepared)

        jid = f"job-{uuid.uuid4().hex[:12]}"
        timestamp = now_str()
        owner_row = query_one("SELECT owner_user_id FROM ai_projects WHERE id = %s", (project_id,)) or {}
        owner_user_id = str(owner_row.get("owner_user_id") or "")
        credits = CreditService(JobStore(workbench_settings.runtime_database()))
        billed = credits.bill_job(
            owner_user_id,
            workflow_id,
            {**cloud_base_options, "duration": total_seconds},
            job_id=jid,
            reference_counts=[len(shot.get("reference_urls") or []) for shot in prepared],
        )

        sequence_label = "、".join(str(shot.get("sequence") or "") for shot in prepared)
        scope_label_text = (
            f"Beat {prepared[0].get('sequence')}" if render_scope == "shot"
            else f"选中 {len(prepared)} 镜（Beat {sequence_label}）"
        )
        payload = {
            **settings,
            **cloud_base_options,
            "model": model_name,
            "model_tier": model,
            "target_type": "shot_video",
            "render_scope": render_scope,
            "render_mode": "shot",
            "render_pass": str(options.get("render_pass") or "final"),
            "prompt_mode": prompt_mode,
            "workflow_id": workflow_id,
            "cloud_provider": definition.cloud_provider or "",
            "cloud_total_seconds": total_seconds,
            "cloud_base_options": cloud_base_options,
            "billing": {
                "user_id": owner_user_id,
                "credits": int(billed.get("total") or 0),
                "wallet_enterprise_id": billed.get("wallet_enterprise_id"),
                "price_key": billed.get("price_key"),
                "billing_channel": billed.get("billing_channel"),
                "billing_enterprise_id": billed.get("billing_enterprise_id"),
            },
            "project_id": project_id,
            "episode_id": episode_id,
            "beat_id": selected_ids[0] if selected_ids else "",
            "beat_ids": selected_ids,
            "episode_number": detail.get("number"),
            "episode_title": detail.get("title") or "",
            "shot_count": len(prepared),
            "total_frames": sum(int(shot.get("frame_count") or 0) for shot in prepared),
            "total_duration_seconds": float(total_seconds),
            "source_shots": prepared,
            "shots": [],
            "render_plan": {"status": "queued", "chunks": [], "assembly": None},
        }
        try:
            execute_sql(
                """
                INSERT INTO ai_project_jobs
                (id, project_id, job_type, title, status, progress, result_url, payload_json,
                 created_at, updated_at, worker_id, lease_updated_at, episode_id)
                VALUES (%s, %s, 'video_generation', %s, 'queued', 0, NULL, %s, %s, %s, %s, %s, %s)
                """,
                (
                    jid,
                    project_id,
                    f"云端生成{scope_label_text}视频：第 {detail.get('number')} 集 {detail.get('title') or ''}",
                    json.dumps(payload, ensure_ascii=False),
                    timestamp,
                    timestamp,
                    worker_id(),
                    timestamp,
                    episode_id,
                ),
            )
        except Exception:
            cls._refund_cloud_job(payload["billing"], jid)
            raise
        cls._submit_job(jid)
        return {
            "job_id": jid,
            "status": "queued",
            "render_scope": render_scope,
            "render_mode": "shot",
            "shot_count": len(prepared),
            "credits": int(billed.get("total") or 0),
        }

    @staticmethod
    def _merge_resumed_cloud_shots(
        shots: list[dict[str, Any]], stored: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """恢复任务：按 beat_id（缺失时按顺序）取回已提交镜头的远端 ID、成片与提示词。"""
        by_beat = {
            str(item.get("beat_id") or ""): item
            for item in stored
            if str(item.get("beat_id") or "").strip()
        }
        merged: list[dict[str, Any]] = []
        for index, shot in enumerate(shots):
            saved = by_beat.get(str(shot.get("beat_id") or "").strip())
            if saved is None and index < len(stored):
                saved = stored[index]
            saved = saved or {}
            item = {**shot, "prompt": str(saved.get("prompt") or "")}
            for field in ("remote_task_id", "video_url"):
                value = str(saved.get(field) or "").strip()
                if value:
                    item[field] = value
            merged.append(item)
        return merged

    @classmethod
    def _resolve_byok_api_key(cls, job_id: str, billing: dict[str, Any], channel: str) -> str | None:
        """BYOK 快照口径解析企业 Key；快照为 byok 但 Key 失效时直接失败，不回退平台 Key。"""
        if str((billing or {}).get("billing_channel") or "") != "byok":
            return None
        from .enterprise_byok import default_service

        service = default_service()
        if service is None:
            raise ValueError(f"任务 {job_id} 为企业自有 Key 任务，但 BYOK 服务未初始化。")
        try:
            config = service.require_active_for_enterprise(
                (billing or {}).get("billing_enterprise_id"), channel,
            )
        except ValueError as error:
            raise ValueError(str(error)) from error
        return str(config.get("api_key") or "")

    @classmethod
    def _run_cloud_job(cls, job_id: str, payload: dict[str, Any]) -> None:
        """云端逐镜执行：生成提示词 → 逐镜提交厂商 → 轮询 → 落七牛 → 回写镜头 take。"""
        workflow_id = str(payload.get("workflow_id") or "")
        definition = workflow_for(workflow_id)
        provider_key = definition.cloud_provider or ""
        billing = payload.get("billing") if isinstance(payload.get("billing"), dict) else {}
        service: CloudVideoService | None = None
        try:
            service = CloudVideoService.instance()
            byok_api_key = cls._resolve_byok_api_key(job_id, billing, "video")
            available, reason = service.availability(provider_key, api_key=byok_api_key)
            if not available:
                raise ValueError(reason or "云端视频服务不可用，请先在管理设置中启用并配置密钥")
            if service.resource_storage is None:
                raise ValueError("服务器未初始化资源存储，无法保存云端成片")

            shots = [dict(shot) for shot in (payload.get("source_shots") or [])]
            if not shots:
                raise ValueError("任务里没有待生成的镜头")
            stored_shots = [
                dict(item) for item in (payload.get("shots") or []) if isinstance(item, dict)
            ]
            resuming = any(
                str(item.get("remote_task_id") or "").strip()
                or str(item.get("video_url") or "").strip()
                for item in stored_shots
            )
            if resuming:
                # 进程重启/实例接管：沿用任务里已提交的远端 ID 与提示词，绝不重复提交付费任务。
                generated = cls._merge_resumed_cloud_shots(shots, stored_shots)
                if any(not str(shot.get("prompt") or "").strip() for shot in generated):
                    prompts = cls._prepare_job_prompts(job_id, payload)
                    for shot, prompt in zip(generated, prompts):
                        if not str(shot.get("prompt") or "").strip():
                            shot["prompt"] = prompt
            else:
                prompts = cls._prepare_job_prompts(job_id, payload)
                generated = [{**shot, "prompt": prompt} for shot, prompt in zip(shots, prompts)]
            payload["shots"] = generated

            base_options = dict(payload.get("cloud_base_options") or {})
            total = max(1, len(generated))
            with tempfile.TemporaryDirectory(prefix=f"zly-cloud-{job_id}-") as directory:
                root = Path(directory)
                for index, shot in enumerate(generated, start=1):
                    remote_task_id = str(shot.get("remote_task_id") or "").strip()
                    if str(shot.get("video_url") or "").strip():
                        # 恢复任务时该镜已下载落库，只需保留结果继续回写。
                        cls._set_state(job_id, payload, "running", 20 + int(index * 65 / total))
                        continue
                    shot_options = {
                        **base_options,
                        "duration": int(shot.get("cloud_duration") or cls.CLOUD_SHOT_MIN_SECONDS),
                    }
                    model = cloud_model_for(workflow_id, shot_options) or definition.cloud_model or ""
                    client_ref = f"{job_id}:{shot.get('beat_id') or index}"
                    if remote_task_id:
                        payload["preparation"] = {
                            "stage": "cloud_poll",
                            "beat_id": shot.get("beat_id"),
                            "message": f"正在恢复查询第 {shot.get('sequence')} 镜的云端结果（{index}/{total}）",
                        }
                        cls._set_state(job_id, payload, "running", 20 + int((index - 1) * 65 / total))
                    else:
                        if dashscope_profile_for_workflow(workflow_id):
                            available, reason = service.workflow_availability(
                                provider_key, workflow_id, api_key=byok_api_key,
                            )
                            if not available:
                                raise ValueError(reason or "百炼视频工作流不可用。")
                        cls._set_state(job_id, payload, "uploading", 20 + int((index - 1) * 65 / total))
                        payload["preparation"] = {
                            "stage": "cloud_submit",
                            "beat_id": shot.get("beat_id"),
                            "message": f"正在提交第 {shot.get('sequence')} 镜到云端（{index}/{total}）",
                        }
                        reference_paths = cls._download_cloud_references(shot, root, index)
                        while True:
                            try:
                                remote_task_id = service.submit_generation(
                                    provider_key,
                                    model=model,
                                    prompt=str(shot.get("prompt") or ""),
                                    references=reference_paths,
                                    options=shot_options,
                                    client_ref=client_ref,
                                    api_key=byok_api_key,
                                )
                                break
                            except ProviderLimitBusy as busy:
                                delay = max(0.25, busy.retry_after)
                            except CloudVideoTemporaryError as error:
                                if isinstance(error, CloudVideoConnectionError):
                                    raise
                                if error.status_code != 429:
                                    raise CloudVideoUncertainSubmitError(
                                        with_cloud_video_billing_caution(str(error)),
                                    ) from error
                                delay = max(1.0, error.retry_after or 5.0)
                            seconds = max(1, math.ceil(delay))
                            payload["preparation"] = {
                                "stage": "provider_wait",
                                "beat_id": shot.get("beat_id"),
                                "message": f"等待供应商额度，{seconds} 秒后继续第 {shot.get('sequence')} 镜",
                            }
                            cls._set_state(job_id, payload, "queued", 20 + int((index - 1) * 65 / total))
                            limits = get_provider_limits()
                            wait_started = time.monotonic()
                            if limits is not None:
                                limits.set_waiting(provider_key, "video", model, client_ref, True)
                            try:
                                time.sleep(delay)
                            finally:
                                if limits is not None:
                                    limits.set_waiting(provider_key, "video", model, client_ref, False)
                                    limits.note_queue_wait(provider_key, "video", model, time.monotonic() - wait_started)
                        shot["remote_task_id"] = remote_task_id
                        payload["preparation"] = {
                            "stage": "cloud_poll",
                            "beat_id": shot.get("beat_id"),
                            "message": f"云端已接单，正在生成第 {shot.get('sequence')} 镜（{index}/{total}）",
                        }
                        cls._set_state(job_id, payload, "running", 20 + int((index - 0.5) * 65 / total))

                    def on_progress(snapshot: Any, *, _index: int = index) -> None:
                        payload["remote_status"] = getattr(snapshot, "remote_status", "") or ""
                        cls._set_state(job_id, payload, "running", 20 + int((_index - 0.5) * 65 / total))

                    snapshot = service.wait_for_task(
                        provider_key,
                        remote_task_id,
                        model=model,
                        client_ref=client_ref,
                        on_progress=on_progress,
                        api_key=byok_api_key,
                    )
                    # 只使用前端已认识的任务状态（preparing/uploading/running/completed），
                    # 落盘与回写期间仍保持 running，避免任务中心出现未翻译的英文状态。
                    cls._set_state(job_id, payload, "running", 20 + int(index * 65 / total))
                    output = service.download_and_store(
                        snapshot.video_urls,
                        prefix=f"cloud_video/{provider_key}",
                        filename=f"{provider_key}_{shot.get('beat_id') or index}_{remote_task_id}.mp4",
                    )
                    video_url = str(output.get("cloud_url") or "")
                    if not video_url:
                        raise ValueError("云端成片已下载，但资源存储未返回可播放地址")
                    shot["video_url"] = video_url
                    payload["shot_video_urls"] = [
                        str(item.get("video_url") or "") for item in generated if item.get("video_url")
                    ]

            first_url = next((str(shot.get("video_url") or "") for shot in generated if shot.get("video_url")), "")
            if not first_url:
                raise ValueError("云端任务完成但没有可回写的成片地址")
            cls._set_state(job_id, payload, "running", 90)
            payload["render_plan"] = payload.get("render_plan") or {}
            payload["render_plan"]["status"] = "succeeded"
            payload["render_plan"]["mode"] = "cloud_shot"
            payload["render_plan"]["total_duration"] = payload.get("total_duration_seconds")
            payload["result_kind"] = "shot_video"
            try:
                cls._write_selected_beat_videos(payload, generated, first_url, job_id=job_id)
            except Exception as beat_update_error:  # noqa: BLE001 — 回写失败不吞掉成片
                payload["beat_update_warning"] = str(beat_update_error)
            timestamp = now_str()
            execute_sql(
                """
                UPDATE ai_project_jobs SET status = 'completed', progress = 100, result_url = %s,
                  payload_json = %s, error_message = NULL, completed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (first_url, json.dumps(payload, ensure_ascii=False), timestamp, timestamp, job_id),
            )
        except CloudVideoRemoteTimeout as error:
            error_text = with_cloud_video_billing_caution(str(error))
            payload["preparation"] = {"stage": "cloud_poll", "message": error_text}
            timestamp = now_str()
            execute_sql(
                """UPDATE ai_project_jobs SET status = 'queued', progress = 0,
                error_message = %s, payload_json = %s, updated_at = %s WHERE id = %s""",
                (error_text[:4000], json.dumps(payload, ensure_ascii=False), timestamp, job_id),
            )
            # The durable task tracker prevents a duplicate submit; the next
            # run resumes polling the same remote ID.
            cls._submit_job(job_id)
            return
        except Exception as error:
            uncertain_submit = isinstance(error, CloudVideoUncertainSubmitError)
            if not uncertain_submit:
                cls._refund_cloud_job(billing, job_id)
            error_text = str(error)[:500]
            if uncertain_submit:
                error_text = with_cloud_video_billing_caution(error_text)
            payload["preparation"] = {"stage": "failed", "message": error_text}
            payload["render_plan"] = payload.get("render_plan") or {}
            payload["render_plan"]["status"] = "failed"
            timestamp = now_str()
            execute_sql(
                """
                UPDATE ai_project_jobs SET status = 'failed', progress = 0, error_message = %s,
                  payload_json = %s, updated_at = %s WHERE id = %s
                """,
                (error_text[:4000], json.dumps(payload, ensure_ascii=False), timestamp, job_id),
            )
            raise

    @classmethod
    def _download_cloud_references(
        cls, shot: dict[str, Any], root: Path, index: int,
    ) -> list[Path]:
        """把镜头参考图（角色造型 + 场景）落到临时目录：云端适配器按本地文件转 data URI 上传。"""
        paths: list[Path] = []
        for ref_index, url in enumerate(shot.get("reference_urls") or [], start=1):
            suffix = PurePosixPath(urlparse(str(url)).path).suffix or ".png"
            target = root / f"shot-{index}-picture-{ref_index}{suffix}"
            response = requests.get(str(url), timeout=cls.CLOUD_SHOT_REFERENCE_TIMEOUT)
            response.raise_for_status()
            if not response.content:
                raise ValueError(f"镜 {shot.get('sequence')} 的参考图 {ref_index} 下载为空")
            target.write_bytes(response.content)
            paths.append(target)
        return paths

    @staticmethod
    def _refund_cloud_job(billing: dict[str, Any], job_id: str) -> None:
        """云端逐镜任务失败：全额退回预扣积分（本地任务不计费，天然跳过）。"""
        user_id = str(billing.get("user_id") or "").strip()
        credits = int(billing.get("credits") or 0)
        if not user_id or credits <= 0:
            return
        try:
            CreditService(JobStore(workbench_settings.runtime_database())).refund_deduction(
                user_id, credits, job_id=job_id, reason="云端视频任务失败，积分全额退回",
                wallet_enterprise_id=billing.get("wallet_enterprise_id"), price_key=billing.get("price_key"),
            )
            billing["refunded"] = True
        except Exception:  # noqa: BLE001 — 退款失败只记录，不掩盖原始失败原因
            billing["refunded"] = False

    @classmethod
    def create_compose_job(        cls,
        project_id: str,
        episode_id: str,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        data = detail.get("data") if isinstance(detail.get("data"), dict) else {}
        beats = sorted(detail.get("beats") or [], key=lambda item: int(item.get("sequence") or 0))
        if not beats:
            raise ValueError("该分集没有 Beat，无法合成。")
        missing = [
            f"Beat {item.get('sequence') or '?'}"
            for item in beats
            if not str(item.get("video_url") or "").strip()
        ]
        if str(data.get("episode_video_source") or "") == "director_direct" and missing:
            raise ValueError("本集已由 H3 Director 加速版一次直出，无需再合成")
        if missing:
            raise ValueError("以下镜头还没有视频，无法合成：\n" + "\n".join(f"- {item}" for item in missing))
        mix_options = dict(options or {})
        cls._assert_dubbing_ready_for_compose(project_id, episode_id, beats)
        cls._assert_can_enqueue(project_id, episode_id, "compose")
        jid = f"job-{uuid.uuid4().hex[:12]}"
        timestamp = now_str()
        source_shots = [
            {
                "beat_id": str(item.get("id") or ""),
                "sequence": int(item.get("sequence") or index + 1),
                "video_url": str(item.get("video_url") or "").strip(),
                "duration_sec": duration_seconds(item),
            }
            for index, item in enumerate(beats)
        ]
        from .dubbing_mix import mix_dubbing_enabled

        payload = {
            **mix_options,
            "model": "ffmpeg concat",
            "target_type": "episode_video",
            "render_scope": "compose",
            "render_mode": "shot",
            "project_id": project_id,
            "episode_id": episode_id,
            "episode_number": detail.get("number"),
            "episode_title": detail.get("title") or "",
            "shot_count": len(source_shots),
            "total_duration_seconds": sum(float(item.get("duration_sec") or 8) for item in source_shots),
            "source_shots": source_shots,
            "shots": source_shots,
            "mix_dubbing": mix_dubbing_enabled(mix_options),
            "render_plan": {"status": "queued", "chunks": [], "assembly": {"status": "queued", "method": "ffmpeg_concat"}},
        }
        execute_sql(
            """
            INSERT INTO ai_project_jobs
            (id, project_id, job_type, title, status, progress, result_url, payload_json,
             created_at, updated_at, worker_id, lease_updated_at)
            VALUES (%s, %s, 'video_generation', %s, 'queued', 0, NULL, %s, %s, %s, %s, %s)
            """,
            (
                jid,
                project_id,
                f"合成整集成片：第 {detail.get('number')} 集 {detail.get('title') or ''}",
                json.dumps(payload, ensure_ascii=False),
                timestamp,
                timestamp,
                worker_id(),
                timestamp,
            ),
        )
        cls._submit_job(jid)
        return {"job_id": jid, "status": "queued", "render_scope": "compose", "render_mode": "shot"}

    @classmethod
    def _assert_dubbing_ready_for_compose(
        cls,
        project_id: str,
        episode_id: str,
        beats: list[dict[str, Any]],
    ) -> None:
        from ...skill_packs import resolve_skill_pack_id
        from .dubbing_lines import expand_episode_lines
        from .dubbing_mix import compose_dubbing_block

        pack_id = ""
        try:
            pack_id = resolve_skill_pack_id(project_id=project_id)
        except Exception:
            pack_id = ""
        reason = compose_dubbing_block(expand_episode_lines(beats, []), pack_id)
        if reason:
            raise ValueError(reason)

    @staticmethod
    def _original_video_url_from_job(row: dict[str, Any] | None, payload: dict[str, Any]) -> str:
        if str(payload.get("render_scope") or "") == "upscale":
            return str(payload.get("source_video_url") or "").strip()
        result = str((row or {}).get("result_url") or "").strip()
        upscaled = str(payload.get("upscaled_video_url") or "").strip()
        if result and result != upscaled:
            return result
        source = str(payload.get("source_video_url") or "").strip()
        if source:
            return source
        shots = payload.get("shots") or payload.get("source_shots") or []
        for shot in shots:
            if not isinstance(shot, dict):
                continue
            url = str(shot.get("video_url") or "").strip()
            if url:
                return url
        return result

    @classmethod
    def _completed_video_url_for_beat(cls, project_id: str, episode_id: str, beat_id: str) -> str:
        wanted = str(beat_id or "").strip()
        if not wanted:
            return ""
        try:
            rows = query_all(
                """
                SELECT result_url, payload_json FROM ai_project_jobs
                WHERE project_id = %s AND job_type = 'video_generation'
                  AND status IN ('completed', 'succeeded')
                ORDER BY updated_at DESC
                LIMIT 80
                """,
                (project_id,),
            )
        except Exception:
            return ""
        for row in rows or []:
            payload = cls._job_payload(row)
            if str(payload.get("episode_id") or "") != str(episode_id):
                continue
            if str(payload.get("render_scope") or "") == "upscale":
                continue
            if wanted not in cls._job_beat_ids(payload):
                continue
            url = cls._original_video_url_from_job(row, payload)
            if url:
                return url
        return ""

    @classmethod
    def _mark_source_job_upscaled(cls, source_job_id: str, upscaled_url: str, original_url: str) -> None:
        job_id = str(source_job_id or "").strip()
        if not job_id or not upscaled_url:
            return
        row = query_one("SELECT payload_json FROM ai_project_jobs WHERE id = %s", (job_id,))
        if not row:
            return
        payload = cls._job_payload(row)
        payload["upscaled_video_url"] = upscaled_url
        if original_url:
            payload["source_video_url"] = original_url
        execute_sql(
            "UPDATE ai_project_jobs SET payload_json = %s, updated_at = %s WHERE id = %s",
            (json.dumps(payload, ensure_ascii=False), now_str(), job_id),
        )

    @staticmethod
    def _job_payload(row: dict[str, Any] | None) -> dict[str, Any]:
        raw = (row or {}).get("payload_json")
        if isinstance(raw, dict):
            return raw
        try:
            return json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _find_episode_beat(beats: list[Any], beat_id: str, sequence: Any = None) -> dict[str, Any] | None:
        wanted = str(beat_id or "").strip()
        seq = str(sequence or "").strip()
        for beat in beats or []:
            if not isinstance(beat, dict):
                continue
            aliases = {
                str(beat.get("id") or "").strip(),
                str(beat.get("beat_id") or "").strip(),
            }
            if wanted and wanted in aliases:
                return beat
        if seq and seq not in {"?", "成片"}:
            for beat in beats or []:
                if isinstance(beat, dict) and str(beat.get("sequence") or "").strip() == seq:
                    return beat
        suffix = wanted[5:] if wanted.startswith("beat-") else ""
        if suffix.isdigit():
            for beat in beats or []:
                if isinstance(beat, dict) and str(beat.get("sequence") or "").strip() == suffix:
                    return beat
        return None

    @staticmethod
    def _job_beat_id(payload: dict[str, Any]) -> str:
        beat_id = str(payload.get("beat_id") or "").strip()
        if beat_id:
            return beat_id
        shots = payload.get("source_shots") or []
        if shots and isinstance(shots[0], dict):
            return str(shots[0].get("beat_id") or "").strip()
        return ""

    @classmethod
    def _job_beat_ids(cls, payload: dict[str, Any]) -> set[str]:
        ids: set[str] = set()
        raw = payload.get("beat_ids")
        if isinstance(raw, list):
            ids.update(str(item).strip() for item in raw if str(item or "").strip())
        one = cls._job_beat_id(payload)
        if one:
            ids.add(one)
        for shot in payload.get("source_shots") or []:
            if isinstance(shot, dict):
                beat_id = str(shot.get("beat_id") or "").strip()
                if beat_id:
                    ids.add(beat_id)
        for shot in payload.get("shots") or []:
            if isinstance(shot, dict):
                beat_id = str(shot.get("beat_id") or "").strip()
                if beat_id:
                    ids.add(beat_id)
        return ids

    @staticmethod
    def _make_video_take_id(job_id: str = "", url: str = "", beat_id: str = "") -> str:
        job = str(job_id or "").strip()
        beat = str(beat_id or "").strip()
        if job and beat:
            return f"take-{job}-{beat}"
        if job:
            return f"take-{job}"
        digest = hashlib.sha1(f"{beat}|{url}".encode("utf-8")).hexdigest()[:12]
        return f"take-local-{digest}"

    @classmethod
    def _normalize_video_takes(cls, raw: Any) -> list[dict[str, Any]]:
        items = raw if isinstance(raw, list) else []
        takes: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url or url in seen:
                continue
            scope = str(item.get("scope") or "shot").strip() or "shot"
            if scope not in _SHOT_TAKE_SCOPES:
                continue
            seen.add(url)
            take: dict[str, Any] = {
                "id": str(item.get("id") or "").strip() or cls._make_video_take_id(
                    str(item.get("job_id") or ""), url, str(item.get("beat_id") or ""),
                ),
                "job_id": str(item.get("job_id") or "").strip(),
                "url": url,
                "created_at": str(item.get("created_at") or "").strip(),
                "scope": scope,
            }
            upscaled = str(item.get("upscaled_url") or "").strip()
            if upscaled:
                take["upscaled_url"] = upscaled
            takes.append(take)
        return takes

    @classmethod
    def _archive_and_adopt_beat_video(
        cls,
        beat: dict[str, Any] | None,
        *,
        url: str,
        job_id: str = "",
        scope: str = "shot",
        created_at: str | None = None,
    ) -> dict[str, Any]:
        url = str(url or "").strip()
        if not url:
            raise ValueError("成片地址为空")
        beat = beat if isinstance(beat, dict) else {}
        beat_id = str(beat.get("id") or beat.get("beat_id") or "").strip()
        takes = cls._normalize_video_takes(beat.get("video_takes"))
        old_url = str(beat.get("video_url") or "").strip()
        old_upscaled = str(beat.get("upscaled_video_url") or "").strip()
        existing_urls = {str(item.get("url") or "") for item in takes}
        take_scope = scope if scope in _SHOT_TAKE_SCOPES else "shot"
        if old_url and old_url not in existing_urls:
            archived = {
                "id": str(beat.get("video_take_id") or "").strip() or cls._make_video_take_id("", old_url, beat_id),
                "job_id": "",
                "url": old_url,
                "created_at": "",
                "scope": "shot",
            }
            if old_upscaled:
                archived["upscaled_url"] = old_upscaled
            takes.append(archived)
            existing_urls.add(old_url)
        take_id = cls._make_video_take_id(job_id, url, beat_id)
        if url not in existing_urls:
            takes.append({
                "id": take_id,
                "job_id": str(job_id or "").strip(),
                "url": url,
                "created_at": created_at or now_str(),
                "scope": take_scope,
            })
        else:
            for item in takes:
                if item.get("url") != url:
                    continue
                take_id = str(item.get("id") or take_id)
                if job_id and not item.get("job_id"):
                    item["job_id"] = str(job_id)
                if not item.get("created_at") and created_at:
                    item["created_at"] = created_at
                break
        return {
            "video_url": url,
            "upscaled_video_url": None,
            "video_take_id": take_id,
            "video_takes": takes,
            "render_status": "completed",
            "status": "completed",
        }

    @classmethod
    def _attach_upscaled_to_adopted_take(cls, beat: dict[str, Any] | None, upscaled_url: str) -> dict[str, Any]:
        upscaled_url = str(upscaled_url or "").strip()
        beat = beat if isinstance(beat, dict) else {}
        takes = cls._normalize_video_takes(beat.get("video_takes"))
        adopted = str(beat.get("video_url") or "").strip()
        beat_id = str(beat.get("id") or beat.get("beat_id") or "").strip()
        if adopted:
            found = False
            for item in takes:
                if item.get("url") == adopted:
                    item["upscaled_url"] = upscaled_url
                    found = True
                    break
            if not found:
                take: dict[str, Any] = {
                    "id": str(beat.get("video_take_id") or "").strip() or cls._make_video_take_id("", adopted, beat_id),
                    "job_id": "",
                    "url": adopted,
                    "created_at": "",
                    "scope": "shot",
                }
                if upscaled_url:
                    take["upscaled_url"] = upscaled_url
                takes.append(take)
        return {
            "upscaled_video_url": upscaled_url,
            "video_takes": takes,
        }

    @classmethod
    def _adopt_take_updates(cls, beat: dict[str, Any] | None, url: str, *, take_id: str = "") -> dict[str, Any]:
        url = str(url or "").strip()
        if not url:
            raise ValueError("成片地址为空")
        beat = beat if isinstance(beat, dict) else {}
        takes = cls._normalize_video_takes(beat.get("video_takes"))
        target = next((item for item in takes if item.get("url") == url), None)
        if target is None:
            target = {
                "id": str(take_id or beat.get("video_take_id") or "").strip()
                or cls._make_video_take_id("", url, str(beat.get("id") or "")),
                "job_id": "",
                "url": url,
                "created_at": "",
                "scope": "shot",
            }
            takes.append(target)
        elif take_id and not target.get("id"):
            target["id"] = take_id
        return {
            "video_url": url,
            "video_take_id": str(target.get("id") or take_id or ""),
            "upscaled_video_url": str(target.get("upscaled_url") or "").strip() or None,
            "video_takes": takes,
        }

    @classmethod
    def _shot_video_url_from_job(cls, row: dict[str, Any] | None, payload: dict[str, Any], beat_id: str) -> str:
        scope = str(payload.get("render_scope") or "")
        if scope in _EXCLUDED_TAKE_SCOPES:
            return ""
        wanted = str(beat_id or "").strip()
        if not wanted or wanted not in cls._job_beat_ids(payload):
            return ""
        shots = [item for item in (payload.get("shots") or []) if isinstance(item, dict)]
        for shot in shots:
            if str(shot.get("beat_id") or "") == wanted:
                url = str(shot.get("video_url") or "").strip()
                if url:
                    return url
        split = payload.get("shot_video_urls")
        if isinstance(split, list) and split:
            order: list[str] = []
            for key in ("shots", "source_shots"):
                ids = [
                    str(item.get("beat_id") or "").strip()
                    for item in (payload.get(key) or [])
                    if isinstance(item, dict) and str(item.get("beat_id") or "").strip()
                ]
                if wanted in ids:
                    order = ids
                    break
            if not order:
                order = [str(item).strip() for item in (payload.get("beat_ids") or []) if str(item or "").strip()]
            if wanted in order:
                index = order.index(wanted)
                if index < len(split):
                    return str(split[index] or "").strip()
        if len(cls._job_beat_ids(payload)) <= 1:
            return cls._original_video_url_from_job(row, payload)
        return ""

    @classmethod
    def _list_completed_video_jobs(cls, project_id: str) -> list[dict[str, Any]]:
        try:
            return query_all(
                """
                SELECT id, result_url, payload_json, created_at, updated_at, status
                FROM ai_project_jobs
                WHERE project_id = %s AND job_type = 'video_generation'
                  AND status IN ('completed', 'succeeded')
                ORDER BY created_at ASC
                LIMIT 200
                """,
                (project_id,),
            ) or []
        except Exception:
            return []

    @classmethod
    def collect_beat_video_takes(
        cls,
        beat: dict[str, Any] | None,
        jobs: list[dict[str, Any]] | None,
        episode_id: str,
    ) -> list[dict[str, Any]]:
        beat = beat if isinstance(beat, dict) else {}
        beat_id = str(beat.get("id") or beat.get("beat_id") or "").strip()
        episode = str(episode_id or "").strip()
        merged: dict[str, dict[str, Any]] = {}

        def upsert(take: dict[str, Any]) -> None:
            url = str(take.get("url") or "").strip()
            if not url:
                return
            current = merged.get(url)
            if current is None:
                merged[url] = take
                return
            created = str(take.get("created_at") or "")
            prev_created = str(current.get("created_at") or "")
            if created and (not prev_created or created < prev_created):
                current["created_at"] = created
            if take.get("job_id") and not current.get("job_id"):
                current["job_id"] = take.get("job_id")
            if take.get("id") and not current.get("id"):
                current["id"] = take.get("id")
            if take.get("upscaled_url"):
                current["upscaled_url"] = take.get("upscaled_url")
            if take.get("scope") and not current.get("scope"):
                current["scope"] = take.get("scope")

        for item in cls._normalize_video_takes(beat.get("video_takes")):
            upsert(item)
        adopted = str(beat.get("video_url") or "").strip()
        if adopted:
            upsert({
                "id": str(beat.get("video_take_id") or "").strip() or cls._make_video_take_id("", adopted, beat_id),
                "job_id": "",
                "url": adopted,
                "created_at": "",
                "scope": "shot",
                **({"upscaled_url": str(beat.get("upscaled_video_url") or "").strip()}
                   if str(beat.get("upscaled_video_url") or "").strip() else {}),
            })
        for row in jobs or []:
            payload = cls._job_payload(row)
            if str(payload.get("episode_id") or "") != episode:
                continue
            scope = str(payload.get("render_scope") or "")
            if scope == "upscale":
                source = str(payload.get("source_video_url") or "").strip()
                upscaled = str(payload.get("upscaled_video_url") or row.get("result_url") or "").strip()
                if source and upscaled and source in merged:
                    merged[source]["upscaled_url"] = upscaled
                continue
            if str(row.get("status") or "") not in _SUCCEEDED_VIDEO_STATUSES:
                continue
            if str(row.get("job_type") or "video_generation") != "video_generation":
                continue
            url = cls._shot_video_url_from_job(row, payload, beat_id)
            if not url:
                continue
            upsert({
                "id": cls._make_video_take_id(str(row.get("id") or ""), url, beat_id),
                "job_id": str(row.get("id") or ""),
                "url": url,
                "created_at": str(row.get("created_at") or ""),
                "scope": scope if scope in _SHOT_TAKE_SCOPES else "shot",
            })
        adopted_upscaled = str(beat.get("upscaled_video_url") or "").strip()
        if adopted and adopted_upscaled and adopted in merged and not merged[adopted].get("upscaled_url"):
            merged[adopted]["upscaled_url"] = adopted_upscaled
        takes = list(merged.values())
        takes.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("url") or "")))
        return takes

    @classmethod
    def _persist_shot_original_video(
        cls,
        project_id: str,
        episode_id: str,
        beat_id: str,
        url: str,
        *,
        job_id: str = "",
        scope: str = "shot",
        beat: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snapshot = dict(beat or {})
        if not snapshot:
            try:
                detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
                snapshot = next(
                    (item for item in (detail.get("beats") or []) if str(item.get("id") or "") == str(beat_id)),
                    {},
                ) or {}
            except Exception:
                snapshot = {}
        if "id" not in snapshot:
            snapshot["id"] = beat_id
        updates = cls._archive_and_adopt_beat_video(
            snapshot, url=url, job_id=job_id, scope=scope,
        )
        ProjectDetailService.update_episode_beat(project_id, episode_id, beat_id, updates)
        return updates

    @classmethod
    def adopt_beat_video_take(
        cls,
        project_id: str,
        episode_id: str,
        beat_id: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = dict(payload or {})
        url = str(body.get("url") or "").strip()
        job_id = str(body.get("job_id") or "").strip()
        if not url and not job_id:
            raise ValueError("请提供要采用的成片地址或任务 ID")
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        beat = next((item for item in (detail.get("beats") or []) if str(item.get("id") or "") == str(beat_id)), None)
        if not beat:
            raise ValueError("分镜不存在")
        jobs = cls._list_completed_video_jobs(project_id)
        if job_id:
            row = next((item for item in jobs if str(item.get("id") or "") == job_id), None)
            if row is None:
                row = query_one(
                    """
                    SELECT id, result_url, payload_json, created_at, updated_at, status, job_type
                    FROM ai_project_jobs WHERE id = %s AND project_id = %s
                    """,
                    (job_id, project_id),
                )
            job_payload = cls._job_payload(row)
            if not row or str(row.get("job_type") or "video_generation") != "video_generation":
                raise ValueError("该任务没有本镜成功成片")
            if str(row.get("status") or "") not in _SUCCEEDED_VIDEO_STATUSES:
                raise ValueError("该任务没有本镜成功成片")
            if str(job_payload.get("episode_id") or "") != str(episode_id):
                raise ValueError("该成片不属于本镜的成功抽卡结果")
            resolved = cls._shot_video_url_from_job(row, job_payload, beat_id)
            if not resolved:
                raise ValueError("该任务没有本镜成功成片")
            if url and url != resolved:
                raise ValueError("该成片不属于本镜的成功抽卡结果")
            url = resolved
        candidates = cls.collect_beat_video_takes(beat, jobs, episode_id)
        target = next((item for item in candidates if item.get("url") == url), None)
        if target is None:
            raise ValueError("该成片不属于本镜的成功抽卡结果")
        updates = cls._adopt_take_updates(
            {**beat, "video_takes": candidates},
            url,
            take_id=str(target.get("id") or ""),
        )
        return ProjectDetailService.update_episode_beat(project_id, episode_id, beat_id, updates)

    @classmethod
    def list_beat_video_takes(cls, project_id: str, episode_id: str, beat_id: str) -> dict[str, Any]:
        detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        beat = next((item for item in detail.get("beats", []) if str(item.get("id")) == beat_id), None)
        if not beat:
            raise ValueError("分镜不存在")
        return {
            "takes": cls.collect_beat_video_takes(beat, cls._list_completed_video_jobs(project_id), episode_id),
            "adopted_id": beat.get("video_take_id"),
            "adopted_url": beat.get("video_url") or "",
        }

    @classmethod
    def _active_video_jobs(cls, project_id: str, episode_id: str) -> list[dict[str, Any]]:
        placeholders = ", ".join(["%s"] * len(_ACTIVE_VIDEO_STATUSES))
        return query_all(
            f"""
            SELECT id, status, payload_json FROM ai_project_jobs
            WHERE project_id = %s AND job_type = 'video_generation'
              AND status IN ({placeholders})
              AND JSON_UNQUOTE(JSON_EXTRACT(payload_json, '$.episode_id')) = %s
            ORDER BY created_at DESC
            """,
            (project_id, *_ACTIVE_VIDEO_STATUSES, episode_id),
        ) or []

    @classmethod
    def _assert_can_enqueue(
        cls,
        project_id: str,
        episode_id: str,
        render_scope: str,
        *,
        beat_id: str | None = None,
        beat_ids: list[str] | None = None,
        source_job_id: str | None = None,
    ) -> None:
        active = cls._active_video_jobs(project_id, episode_id)
        requested = {str(item).strip() for item in (beat_ids or []) if str(item or "").strip()}
        if beat_id:
            requested.add(str(beat_id).strip())
        wanted_source = str(source_job_id or "").strip()
        if render_scope in {"episode", "compose"}:
            if active:
                raise ValueError(f"该分集已有进行中的视频任务：{active[0]['id']}")
            return
        for row in active:
            payload = cls._job_payload(row)
            scope = str(payload.get("render_scope") or "episode")
            if wanted_source and str(payload.get("source_job_id") or "").strip() == wanted_source:
                raise ValueError(f"该成片已有进行中的超分：{row['id']}")
            if scope in {"episode", "compose"}:
                raise ValueError(f"该分集已有进行中的视频任务：{row['id']}")
            occupied = cls._job_beat_ids(payload)
            if requested and occupied & requested:
                raise ValueError(f"该镜头已有进行中的视频任务：{row['id']}")

    @classmethod
    def retry_job(cls, project_id: str, job_id: str) -> dict[str, Any]:
        row = query_one(
            "SELECT * FROM ai_project_jobs WHERE id = %s AND project_id = %s",
            (job_id, project_id),
        )
        if not row or row.get("job_type") != "video_generation":
            raise ValueError("视频任务不存在")
        if row.get("status") not in {"failed", "completed", "succeeded"}:
            raise ValueError("只有失败或已完成的视频任务可以重试")
        payload = json.loads(row.get("payload_json") or "{}")
        cls._assert_can_enqueue(
            project_id, str(payload.get("episode_id") or ""), str(payload.get("render_scope") or "episode"),
            beat_ids=list(cls._job_beat_ids(payload)),
        )
        for key in (
            "shots", "llm_attempts", "prompt_generation_progress", "timeline", "workflow_request",
            "prompt_id", "client_id", "queue_number", "node_errors", "comfy_output",
            "director_report", "storage_warning", "failure_stage", "comfy_submission_count",
            "cloud_resume",
        ):
            payload.pop(key, None)
        payload["shots"] = []
        timestamp = now_str()
        execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'queued', progress = 0, result_url = NULL,
              error_message = NULL, completed_at = NULL, payload_json = %s, updated_at = %s,
              worker_id = %s, lease_updated_at = %s
            WHERE id = %s AND project_id = %s
            """,
            (
                json.dumps(payload, ensure_ascii=False),
                timestamp,
                worker_id(),
                timestamp,
                job_id,
                project_id,
            ),
        )
        cls._submit_job(job_id)
        return query_one("SELECT * FROM ai_project_jobs WHERE id = %s", (job_id,)) or {}

    @classmethod
    def _awaiting_refine_job(cls, project_id: str, job_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        row = query_one(
            "SELECT * FROM ai_project_jobs WHERE id = %s AND project_id = %s",
            (job_id, project_id),
        )
        if not row or row.get("job_type") != "video_generation":
            raise ValueError("视频任务不存在")
        if row.get("status") != "awaiting_refine":
            raise ValueError("当前任务没有待确认的一采预览")
        payload = cls._job_payload(row)
        if str(payload.get("render_scope") or "") not in {"shot", "selection"}:
            raise ValueError("整集直出暂不支持一采预览确认")
        return row, payload

    @classmethod
    def confirm_refine(cls, project_id: str, job_id: str) -> dict[str, Any]:
        row, payload = cls._awaiting_refine_job(project_id, job_id)
        continuation = payload.get("refine_continuation") or {}
        chunks = [item for item in (continuation.get("chunks") or []) if isinstance(item, dict)]
        if not chunks or not all(isinstance(item.get("workflow"), dict) for item in chunks):
            raise ValueError("未找到已保存的二采工作流，请重新生成")
        continuation["status"] = "running"
        payload["refine_continuation"] = continuation
        timestamp = now_str()
        updated = execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'queued', progress = 90, error_message = NULL,
              completed_at = NULL, payload_json = %s, updated_at = %s,
              worker_id = %s, lease_updated_at = %s
            WHERE id = %s AND project_id = %s AND status = 'awaiting_refine'
            """,
            (json.dumps(payload, ensure_ascii=False), timestamp, worker_id(), timestamp, job_id, project_id),
        )
        if not updated:
            raise ValueError("任务状态已变化，请刷新后重试")
        cls._submit_job(job_id)
        return query_one("SELECT * FROM ai_project_jobs WHERE id = %s", (job_id,)) or {}

    @classmethod
    def skip_refine(cls, project_id: str, job_id: str) -> dict[str, Any]:
        row, payload = cls._awaiting_refine_job(project_id, job_id)
        continuation = payload.get("refine_continuation") or {}
        chunks = [item for item in (continuation.get("chunks") or []) if isinstance(item, dict)]
        result_url = str(row.get("result_url") or "").strip()
        if len(chunks) > 1 and not continuation.get("preview_merged"):
            outputs = [
                item.get("preview_output") for item in chunks
                if isinstance(item.get("preview_output"), dict)
            ]
            if len(outputs) != len(chunks):
                raise ValueError("一采预览分段缺失，无法保留，请确认二采或重新生成")
            if not QiniuService.get_config().available:
                raise ValueError("多段一采预览需要合并后才能保留，请先配置七牛云或确认二采")
            comfy = ComfyVideoClient(payload["comfy_base_url"])
            merged = cls._merge_chunk_videos(comfy, outputs)
            _, result_url = QiniuService.store_bytes("video", f"preview-{job_id}.mp4", merged)
        if not result_url:
            raise ValueError("一采预览地址缺失，请确认二采或重新生成")
        shots = payload.get("shots") or []
        if shots:
            try:
                cls._write_selected_beat_videos(payload, shots, result_url, job_id=job_id)
            except Exception as beat_update_error:
                payload["beat_update_warning"] = str(beat_update_error)
        payload["render_plan"] = payload.get("render_plan") or {}
        payload["render_plan"]["status"] = "succeeded"
        payload["result_kind"] = "shot_video"
        continuation["status"] = "skipped"
        continuation["preview_url"] = result_url
        payload["refine_continuation"] = continuation
        timestamp = now_str()
        updated = execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'completed', progress = 100, result_url = %s,
              payload_json = %s, error_message = NULL, completed_at = %s, updated_at = %s
            WHERE id = %s AND project_id = %s AND status = 'awaiting_refine'
            """,
            (result_url, json.dumps(payload, ensure_ascii=False), timestamp, timestamp, job_id, project_id),
        )
        if not updated:
            raise ValueError("任务状态已变化，请刷新后重试")
        return query_one("SELECT * FROM ai_project_jobs WHERE id = %s", (job_id,)) or {}

    @classmethod
    def recover_orphaned_jobs(cls) -> None:
        """可续跑的云端任务先接管续跑，其余只收敛认领进程已经停止心跳的出片任务。"""
        cls._resume_orphaned_cloud_jobs()
        converge_orphaned_jobs(
            "video_generation", _HEARTBEATED_VIDEO_STATUSES, reclaim=cls._reclaim_stale_cloud_job,
        )

    @classmethod
    def _resume_orphaned_cloud_jobs(cls) -> int:
        """同机旧进程退出后立即接管云端任务：远端任务已提交，重跑会重复计费。"""
        resumed = 0
        for row in orphaned_jobs("video_generation", _HEARTBEATED_VIDEO_STATUSES):
            owner = str(row.get("worker_id") or "").strip()
            if not owner or owner == worker_id() or not worker_owned_by_this_host(owner):
                continue
            alive = worker_process_alive(owner)
            if alive is True and not lease_stale_for(row, 60):
                # PID 可能被系统复用；心跳仍新鲜才说明原实例确实还在跑。
                continue
            if alive is None and not lease_stale_for(row, 60):
                continue
            if cls._claim_cloud_job_for_resume(row):
                resumed += 1
        return resumed

    @classmethod
    def _reclaim_stale_cloud_job(cls, row: dict[str, Any]) -> bool:
        owner = str(row.get("worker_id") or "").strip()
        if owner and owner == worker_id():
            return False
        return cls._claim_cloud_job_for_resume(row)

    @staticmethod
    def _cloud_payload_resumable(payload: dict[str, Any]) -> bool:
        if not is_cloud_video_workflow(str(payload.get("workflow_id") or "")):
            return False
        if str(payload.get("render_scope") or "") not in _SHOT_TAKE_SCOPES:
            return False
        shots = payload.get("shots")
        if not isinstance(shots, list):
            return False
        return any(
            isinstance(shot, dict)
            and (str(shot.get("remote_task_id") or "").strip() or str(shot.get("video_url") or "").strip())
            for shot in shots
        )

    @classmethod
    def _claim_cloud_job_for_resume(cls, row: dict[str, Any]) -> bool:
        """原子接管孤儿任务并重新入队；只接管已持久化远端 ID/成片的云端任务。"""
        payload = cls._job_payload(row)
        if not cls._cloud_payload_resumable(payload):
            return False
        owner = str(row.get("worker_id") or "").strip()
        timestamp = now_str()
        payload["cloud_resume"] = {
            "requested_at": timestamp,
            "previous_worker_id": owner,
        }
        payload["runtime_stage"] = "queued"
        payload["preparation"] = {
            "stage": "cloud_poll",
            "message": "检测到云端任务已提交，正在恢复查询远端结果",
        }
        updated = execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'queued', progress = 0, error_message = NULL,
              completed_at = NULL, payload_json = %s, updated_at = %s,
              worker_id = %s, lease_updated_at = %s
            WHERE id = %s AND status = %s AND worker_id = %s
            """,
            (
                json.dumps(payload, ensure_ascii=False),
                timestamp,
                worker_id(),
                timestamp,
                row["id"],
                row["status"],
                owner,
            ),
        )
        if not updated:
            return False
        cls._submit_job(str(row["id"]))
        return True

    @classmethod
    def _prepare_shots(
        cls,
        detail: dict[str, Any],
        assets: list[dict[str, Any]],
        beat_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        from .video_preparation import snapshot_prompt_inputs

        all_beats = sorted(detail.get("beats") or [], key=lambda item: int(item.get("sequence") or 0))
        if not all_beats:
            raise ValueError("该分集没有 Beat，无法生成视频。")
        if beat_ids is not None:
            known = {str(beat.get("id") or "") for beat in all_beats}
            missing_ids = [item for item in beat_ids if item not in known]
            if missing_ids:
                raise ValueError("指定的镜头不存在或无法生成视频：" + "、".join(missing_ids))
            wanted = set(beat_ids)
            beats = [beat for beat in all_beats if str(beat.get("id") or "") in wanted]
        else:
            beats = all_beats
        by_id = {str(asset.get("id")): asset for asset in assets if asset.get("id")}
        protagonist = cls._episode_protagonist(all_beats, assets)
        if not protagonist:
            raise ValueError("无法确定分集主角，请为 Beat 关联主角资产。")
        character_names = [
            str(asset.get("name") or "").strip() for asset in assets if asset.get("kind") == "character"
        ]
        missing: list[str] = []
        shots: list[dict[str, Any]] = []
        for beat in beats:
            sequence = int(beat.get("sequence") or len(shots) + 1)
            action = str(beat.get("video_prompt_zh") or beat.get("action") or "").strip()
            if not action:
                missing.append(f"Beat {sequence} 缺少动作或视频提示词")
            if not str(beat.get("camera") or "").strip():
                missing.append(f"Beat {sequence} 缺少运镜描述")
            spoken_text = str(beat.get("dialogue") or "").strip()
            if spoken_text and not str(beat.get("speaker") or "").strip():
                if H3PromptBuilder.is_stage_note(spoken_text):
                    beat = {**beat, "dialogue": ""}
                else:
                    beat = {**beat, **H3PromptBuilder.resolve_beat_speakers(beat, character_names)}
            if (
                str(beat.get("dialogue") or "").strip()
                and not str(beat.get("speaker") or "").strip()
            ):
                missing.append(f"Beat {sequence} 有对白但缺少说话人")
            scene = resolve_scene_asset(beat, assets)
            scene_url = scene_master_url(scene)
            if not scene:
                missing.append(f"Beat {sequence} 未绑定场景，请在镜头检视器选择场景")
            elif not scene_url:
                missing.append(f"Beat {sequence} 缺少场景「{scene.get('name') or beat.get('scene') or ''}」的主视图")
            beat_characters = [
                by_id[str(asset_id)] for asset_id in (beat.get("character_ids") or [])
                if str(asset_id) in by_id and by_id[str(asset_id)].get("kind") == "character"
            ]
            if not beat_characters:
                beat_characters = [protagonist]
            character_references: list[dict[str, str]] = []
            for character in beat_characters:
                look = cls._select_character_look(character, beat)
                selected_ids = beat.get("character_look_ids") if isinstance(beat.get("character_look_ids"), dict) else {}
                selected_look_id = str(selected_ids.get(str(character.get("id") or "")) or "").strip()
                if not look:
                    if selected_look_id:
                        missing.append(f"Beat {sequence} 为「{character.get('name')}」选择的造型无效，请重新选择")
                    else:
                        missing.append(f"Beat {sequence} 缺少符合时代/年龄/服装的「{character.get('name')}」造型图")
                    continue
                character_url = str(look.get("image_url") or "").strip()
                if not character_url.startswith(("http://", "https://")):
                    missing.append(f"Beat {sequence} 的「{character.get('name')}」造型没有有效图片")
                    continue
                character_references.append({
                    "character_id": str(character.get("id") or ""),
                    "character_name": str(character.get("name") or ""),
                    "look_id": str(look.get("id") or ""),
                    "description": str(look.get("appearance_details") or look.get("description") or ""),
                    "url": character_url,
                })
            reference_urls = [item["url"] for item in character_references] + ([scene_url] if scene_url else [])
            ref_images: list[dict[str, Any]] = []
            scene_picture_index = len(character_references) + 1
            pack_id = ""
            recipe = None
            try:
                from ...skill_packs import get_pack, resolve_skill_pack_id
                from ...skill_packs.handlers import bind_r2v_slot_images, r2v_upload_urls

                pack_id = resolve_skill_pack_id(
                    beat=beat,
                    project_id=str(detail.get("project_id") or ""),
                ) or ""
                recipe = get_pack(pack_id)
            except Exception:
                recipe = None
            if recipe is not None and not recipe.is_default and recipe.r2v_slots:
                bind_beat = {
                    **beat,
                    "character_ids": [],
                    "characters": [
                        {
                            "id": item.get("character_id"),
                            "name": item.get("character_name"),
                            "url": item.get("url"),
                        }
                        for item in character_references
                    ],
                    "scene": str(beat.get("scene") or (scene or {}).get("name") or ""),
                    "scene_id": str((scene or {}).get("id") or beat.get("scene_id") or ""),
                }
                slots = bind_r2v_slot_images(recipe, bind_beat, assets)
                packed_urls = r2v_upload_urls(recipe, bind_beat, assets)
                if packed_urls:
                    reference_urls = packed_urls
                    ref_images = slots
                    scene_picture_index = next(
                        (
                            int(item.get("index") or 0)
                            for item in slots
                            if item.get("source") == "scene"
                        ),
                        scene_picture_index,
                    )
            if recipe is None or recipe.is_default:
                ref_images = [
                    {"index": index, "url": item["url"], "name": item["character_name"], "category": "character", "character_id": item["character_id"]}
                    for index, item in enumerate(character_references, 1)
                ]
                if scene_url:
                    ref_images.append({"index": len(ref_images) + 1, "url": scene_url, "name": str((scene or {}).get("name") or beat.get("scene") or "场景"), "category": "scene"})
            shot = {
                "beat_id": str(beat.get("id") or f"beat-{sequence}"),
                "sequence": sequence,
                "heading": str(beat.get("heading") or ""),
                "action": action,
                "camera": str(beat.get("camera") or ""),
                "dialogue": str(beat.get("dialogue") or "").strip(),
                "dialogue_turns": beat.get("dialogue_turns") if isinstance(beat.get("dialogue_turns"), list) else [],
                "visible_text": str(beat.get("visible_text") or "").strip(),
                "h3_prompt": str(beat.get("h3_prompt") or "").strip(),
                "h3_prompt_source": str(beat.get("h3_prompt_source") or "").strip(),
                "h3_prompt_input_signature": beat.get("h3_prompt_input_signature") or "",
                "skill_pack_id": pack_id,
                "narration": str(beat.get("narration") or beat.get("voiceover") or "").strip(),
                "speaker": str(beat.get("speaker") or "").strip(),
                "characters": [item["character_name"] for item in character_references],
                "props": beat.get("props") or [],
                "prop_ids": beat.get("prop_ids") or [],
                "scene": str(beat.get("scene") or (scene or {}).get("name") or ""),
                "scene_id": str((scene or {}).get("id") or beat.get("scene_id") or ""),
                "scene_description": str((scene or {}).get("description") or (scene or {}).get("visual_prompt") or ""),
                "character_id": str(protagonist.get("id") or ""),
                "character_name": str(protagonist.get("name") or ""),
                "character_look_id": next(
                    (item["look_id"] for item in character_references if item["character_id"] == str(protagonist.get("id") or "")),
                    "",
                ),
                "character_description": next(
                    (item["description"] for item in character_references if item["character_id"] == str(protagonist.get("id") or "")),
                    "",
                ),
                "visual_prompt": str(beat.get("visual_prompt") or "").strip(),
                "audio": str(beat.get("audio") or beat.get("soundscape") or "").strip(),
                "video_prompt_zh": str(beat.get("video_prompt_zh") or beat.get("timestamped_zh_prompt") or "").strip(),
                "timestamped_zh_prompt": str(beat.get("timestamped_zh_prompt") or "").strip(),
                "time_of_day": beat.get("time_of_day") or "",
                "take_role": beat.get("take_role") or "",
                "prompt_cache_base": snapshot_prompt_inputs(beat),
                "character_references": character_references,
                "scene_picture_index": scene_picture_index,
                "reference_urls": reference_urls,
                "ref_images": ref_images,
                "duration_sec": duration_seconds(beat),
                "duration_seconds": duration_seconds(beat),
                "frame_count": frame_count(beat),
                "continuity": {"sceneId": str((scene or {}).get("id") or beat.get("scene_id") or ""), "sequence": sequence},
            }
            shots.append(shot)
        if missing:
            raise ValueError("视频生成前置检查失败：\n" + "\n".join(f"- {item}" for item in missing))
        return shots

    @staticmethod
    def _episode_protagonist(beats: list[dict[str, Any]], assets: list[dict[str, Any]]) -> dict[str, Any] | None:
        characters = [asset for asset in assets if asset.get("kind") == "character"]
        by_id = {str(asset.get("id")): asset for asset in characters}
        for beat in beats:
            for asset_id in beat.get("character_ids") or []:
                if str(asset_id) in by_id:
                    return by_id[str(asset_id)]
        searchable = " ".join(
            str(beat.get(key) or "") for beat in beats
            for key in ("heading", "speaker", "action", "dialogue")
        )
        return next((asset for asset in characters if str(asset.get("name") or "") in searchable), None)

    @staticmethod
    def _select_character_look(character: dict[str, Any], beat: dict[str, Any]) -> dict[str, Any] | None:
        extra = character.get("extra") if isinstance(character.get("extra"), dict) else {}
        looks = [item for item in (extra.get("identities") or []) if isinstance(item, dict) and item.get("image_url")]
        selected_ids = beat.get("character_look_ids") if isinstance(beat.get("character_look_ids"), dict) else {}
        selected_look_id = str(selected_ids.get(str(character.get("id") or "")) or "").strip()
        if selected_look_id:
            return next((item for item in looks if str(item.get("id") or "") == selected_look_id), None)
        legacy_look_id = str(beat.get("character_look_id") or "").strip()
        if legacy_look_id:
            legacy = next((item for item in looks if str(item.get("id") or "") == legacy_look_id), None)
            if legacy:
                return legacy
        context = " ".join(str(beat.get(key) or "") for key in (
            "heading", "action", "visual_prompt", "video_prompt_zh", "scene", "speaker"
        ))
        modern = bool(re.search(r"现代|大学|图书馆|电脑|西装|衬衫|研究生|26岁", context))
        ancient = bool(re.search(r"古代|茅屋|长衫|粗布|发髻|陶碗|木床|土墙|米缸|17岁", context))
        def description(item: dict[str, Any]) -> str:
            return " ".join(str(item.get(key) or "") for key in ("name", "description", "appearance_details"))

        modern_look = r"现代|西装|衬衫|研究生|26岁"
        ancient_look = r"古代|长衫|粗布|发髻|17岁"
        # 只有一条造型时（资产刚建好，通常是「日常/初始造型」）无从按时代甄别：
        # 描述里没有相反时代的线索就先用它，否则整集都会被判成缺造型图而出不了片。
        only = looks[0] if len(looks) == 1 else None

        def single_look_without_conflict(conflict: str) -> dict[str, Any] | None:
            if only is None or re.search(conflict, description(only)):
                return None
            return only

        if modern:
            return next(
                (item for item in looks if re.search(modern_look, description(item))), None
            ) or single_look_without_conflict(ancient_look)
        if ancient:
            return next(
                (item for item in looks if re.search(ancient_look, description(item))), None
            ) or single_look_without_conflict(modern_look)
        return only

    @classmethod
    @staticmethod
    def _is_manual_h3_prompt(shot: dict[str, Any]) -> bool:
        return str(shot.get("h3_prompt_source") or "").strip().lower() == "manual"

    @classmethod
    def _skip_program_pack(cls, shot: dict[str, Any]) -> bool:
        from ...skill_packs import skip_program_pack_enabled

        return skip_program_pack_enabled(str(shot.get("skill_pack_id") or "").strip())

    @classmethod
    def _workshop_prompt_for_shot(cls, shot: dict[str, Any]) -> str | None:
        saved = str(shot.get("h3_prompt") or "").strip()
        if not saved:
            return None
        if cls._is_manual_h3_prompt(shot):
            return H3PromptBuilder.normalize_authored_ref2va(saved)
        signature = shot.get("h3_prompt_input_signature")
        if signature:
            from .video_preparation import video_prompt_signature
            if signature != video_prompt_signature(shot):
                return None
        if cls._skip_program_pack(shot):
            if str(shot.get("skill_pack_id") or "").strip():
                return H3PromptBuilder.canonicalize_authored_ref2va(saved, shot)
            prepared = H3PromptBuilder.prepare_generated_prompt(saved, shot, pad_thickness=False)
            if H3PromptBuilder.validate_prompts([shot], [prepared]):
                return None
            return prepared
        prepared = H3PromptBuilder.prepare_generated_prompt(saved, shot)
        if H3PromptBuilder.validate_prompts([shot], [prepared]):
            return None
        return prepared

    @classmethod
    def _assert_h3_prompts_ready(cls, shots: list[dict[str, Any]]) -> None:
        missing = [
            f"Beat {shot.get('sequence') or '?'}"
            for shot in shots
            if cls._workshop_prompt_for_shot(shot) is None
        ]
        if not missing:
            return
        raise ValueError(
            "以下镜头还没有可用的 H3 六段式提示词：" + "、".join(missing)
            + "。请先在剧集工坊为这些镜头生成 H3 提示词；"
            "如果只想快速预览画面，可在视频设置中开启「程序装箱预览」。"
        )

    @classmethod
    def _workshop_prompts_usable(cls, source_shots: list[dict[str, Any]]) -> list[str] | None:
        if not source_shots:
            return None
        prepared: list[str] = []
        for shot in source_shots:
            item = cls._workshop_prompt_for_shot(shot)
            if item is None:
                return None
            prepared.append(item)
        return prepared

    @classmethod
    def _prepare_job_prompts(cls, job_id: str, payload: dict[str, Any]) -> list[str]:
        from .video_preparation import author_video_prompt, cache_video_prompt

        shots = payload.get("source_shots") or []
        progress = {"completed": 0, "total": len(shots)}
        payload["prompt_generation_progress"] = progress
        generated = False
        prompts: list[str] = []
        for index, shot in enumerate(shots):
            prompt = cls._workshop_prompt_for_shot(shot)
            if prompt is None:
                payload["preparation"] = {"stage": "prompt", "beat_id": shot["beat_id"], "message": "正在整理生成指令"}

                def on_status(_info: dict[str, Any]) -> None:
                    cls._set_state(job_id, payload, "prompt_generation", 20 + index * 9 // max(1, len(shots)))  # noqa: B023 —— 回调为同步流式，且仅在当前迭代内被调用（已逐点审查）

                on_status({})
                try:
                    prepared, updates = author_video_prompt(shot, payload, on_status)
                    prompt = cls._workshop_prompt_for_shot(prepared)
                    if not prompt:
                        raise ValueError("自动生成的 H3 提示词未通过校验")
                except Exception as err:
                    from .llm_service import AUTHOR_DRAFT_LIMIT, DualShotAuthorError

                    if isinstance(err, DualShotAuthorError):
                        payload.update(err.payload_fields(limit=AUTHOR_DRAFT_LIMIT))
                    payload["preparation"]["error"] = str(err)[:1000]
                    cls._set_state(job_id, payload, "prompt_generation", 20 + index * 9 // max(1, len(shots)))
                    raise
                shots[index] = prepared
                generated = True
                # Save the task snapshot first so a later failure can reuse this exact draft.
                progress["completed"] = index + 1
                cls._set_state(job_id, payload, "prompt_generation", 20 + (index + 1) * 9 // max(1, len(shots)))
                if not cache_video_prompt(prepared, payload, updates):
                    payload.setdefault("prompt_cache_warnings", []).append(
                        f"片段 {shot['sequence']} 已有新修改，本次提示词仅保留在任务中"
                    )
            progress["completed"] = index + 1
            prompts.append(prompt)
        payload["prompt_source"] = "auto_h3" if generated else "workshop_material"
        payload["preparation"] = {"stage": "ready", "message": "生成指令已就绪"}
        return prompts

    @classmethod
    def _run_job(cls, job_id: str) -> None:
        gpu_cm = None
        model_cm = None
        try:
            row = query_one("SELECT * FROM ai_project_jobs WHERE id = %s", (job_id,)) or {}
            payload = json.loads(row.get("payload_json") or "{}")
            from ...director_assistant.model_context import model_scope
            model_cm = model_scope(payload.get("assistant_model_id"))
            model_cm.__enter__()
            if str(payload.get("render_scope") or "") == "compose":
                cls._run_compose_job(job_id, payload)
                return
            if str(payload.get("render_scope") or "") == "upscale" or (payload.get("refine_continuation") or {}).get("status") == "running":
                gpu_cm = occupy_gpu("comfy")
                gpu_cm.__enter__()
                if str(payload.get("render_scope") or "") == "upscale":
                    cls._run_upscale_job(job_id, payload)
                else:
                    cls._run_refine_continuation(job_id, payload)
                return
            cls._set_state(job_id, payload, "preparing", 10)
            requested_workflow = payload.get("workflow_id") or cls.DEFAULTS["workflow"]
            if is_cloud_video_workflow(requested_workflow):
                # 云端视频走厂商异步 API（提交 → 轮询 → 落七牛），不占用本地 GPU 与 ComfyUI 队列。
                cls._run_cloud_job(job_id, payload)
                return
            try:
                definition = workflow_for(requested_workflow)
            except KeyError:
                definition = None
                payload["workflow_fallback"] = {
                    "requested": str(requested_workflow),
                    "resolved": cls.DEFAULTS["workflow"],
                    "reason": "workflow_not_registered",
                }
            resolved_workflow_id = definition.id if definition else cls.DEFAULTS["workflow"]
            timeline_job = uses_director_timeline(resolved_workflow_id)
            comfy = ComfyVideoClient(payload["comfy_base_url"])
            task_type = comfy.preflight(require_director=timeline_job)
            source_shots = payload.get("source_shots") or []

            payload["llm_attempts"] = []
            payload["prompt_generation_progress"] = {"completed": 0, "total": len(source_shots)}
            prompt_mode = str(payload.get("prompt_mode") or "h3").strip().lower()
            if prompt_mode == "program":
                payload["prompt_source"] = "program_preview"
                payload["prompt_warning"] = "本次提交使用程序装箱预览，未使用 H3 六段式提示词。"
                cls._set_state(job_id, payload, "prompt_generation", 20)

                def record_attempt(attempt: dict[str, Any]) -> None:
                    payload["llm_attempts"].append(attempt)
                    if attempt.get("status") == "passed":
                        payload["prompt_generation_progress"]["completed"] += 1
                    total = max(1, int(payload["prompt_generation_progress"]["total"]))
                    completed = int(payload["prompt_generation_progress"]["completed"])
                    cls._set_state(job_id, payload, "prompt_generation", 20 + (completed * 9 // total))

                prompts = H3PromptBuilder.build_prompts(
                    source_shots,
                    on_attempt=record_attempt,
                    aspect_ratio=str(payload.get("aspect_ratio") or ""),
                )
            else:
                prompts = cls._prepare_job_prompts(job_id, payload)

            generated_shots = [{**shot, "prompt": prompt} for shot, prompt in zip(source_shots, prompts)]
            payload["shots"] = generated_shots
            gpu_cm = occupy_gpu("comfy")
            gpu_cm.__enter__()
            cls._set_state(job_id, payload, "uploading", 30)

            uploaded_cache: dict[str, dict[str, str]] = {}
            subfolder = f"zly-ai-media/{payload['project_id']}/{payload['episode_id']}/{job_id}"
            for shot in generated_shots:
                uploaded_refs = []
                for ref_index, url in enumerate(shot["reference_urls"], start=1):
                    if url not in uploaded_cache:
                        suffix = PurePosixPath(urlparse(url).path).suffix or ".png"
                        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
                        uploaded_cache[url] = comfy.upload_image(
                            url,
                            subfolder=subfolder,
                            preferred_name=f"beat-{shot['sequence']}-picture-{ref_index}-{digest}{suffix}",
                        )
                    uploaded_refs.append(uploaded_cache[url])
                shot["uploaded_refs"] = uploaded_refs

            # 尾帧锚定（B2 gap_fill / B3 continue 共用同一原语）：抽尾帧 → 上传 → 注入区间首镜。
            cls._prepare_anchor_frame(payload, comfy, generated_shots, subfolder)

            if timeline_job:
                result_url = cls._run_timeline_job(
                    job_id, payload, comfy, task_type, generated_shots, definition, resolved_workflow_id,
                )
            else:
                result_url = cls._run_shot_graph_job(
                    job_id, payload, comfy, generated_shots, resolved_workflow_id,
                )
            if result_url is None:
                return
            payload["render_plan"] = payload.get("render_plan") or {}
            payload["render_plan"]["status"] = "succeeded"
            payload["render_plan"]["total_duration"] = payload.get("total_duration_seconds")
            payload["result_kind"] = "episode_video" if payload.get("render_scope") == "episode" else "shot_video"
            if payload.get("render_scope") in {"shot", "selection"} and generated_shots:
                try:
                    cls._write_selected_beat_videos(payload, generated_shots, result_url, job_id=job_id)
                except Exception as beat_update_error:
                    payload["beat_update_warning"] = str(beat_update_error)
            if payload.get("render_scope") == "episode":
                try:
                    cls._write_episode_video(
                        payload["project_id"],
                        payload["episode_id"],
                        url=result_url,
                        source="director_direct",
                        job_id=job_id,
                    )
                except Exception as episode_update_error:
                    payload["episode_update_warning"] = str(episode_update_error)
            timestamp = now_str()
            execute_sql(
                """
                UPDATE ai_project_jobs SET status = 'completed', progress = 100, result_url = %s,
                  payload_json = %s, error_message = NULL, completed_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (result_url, json.dumps(payload, ensure_ascii=False), timestamp, timestamp, job_id),
            )
        except Exception as err:
            timestamp = now_str()
            try:
                row = query_one("SELECT payload_json FROM ai_project_jobs WHERE id = %s", (job_id,)) or {}
                failed_payload = json.loads(row.get("payload_json") or "{}")
                failed_payload["failure_stage"] = failed_payload.get("runtime_stage") or "unknown"
                continuation = failed_payload.get("refine_continuation")
                if isinstance(continuation, dict) and continuation.get("status") == "running":
                    continuation["status"] = "failed"
                if isinstance(failed_payload.get("render_plan"), dict):
                    failed_payload["render_plan"]["status"] = "failed"
                execute_sql(
                    """
                    UPDATE ai_project_jobs SET status = 'failed', progress = 0, error_message = %s,
                      payload_json = %s, updated_at = %s WHERE id = %s
                    """,
                    (str(err)[:4000], json.dumps(failed_payload, ensure_ascii=False), timestamp, job_id),
                )
            except Exception:
                execute_sql(
                    "UPDATE ai_project_jobs SET status = 'failed', progress = 0, error_message = %s, updated_at = %s WHERE id = %s",
                    (str(err)[:4000], timestamp, job_id),
                )
        finally:
            try:
                if gpu_cm is not None:
                    gpu_cm.__exit__(None, None, None)
            finally:
                if model_cm is not None:
                    model_cm.__exit__(None, None, None)

    @classmethod
    def _prepare_anchor_frame(
        cls,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        generated_shots: list[dict[str, Any]],
        subfolder: str,
    ) -> str:
        """尾帧锚定原语（gap_fill / continue 共用，禁止两处复制实现）。

        抽取前置成片尾帧 PNG 并上传到 ComfyUI input，注入任务首镜（区间首镜）；
        B0 spike 结论：锚定段在 timeline 中转为 fl2v 严格首帧（见计划文档 4.3 节）。
        锚定失败只降级为无锚定补跑（记录 anchor_warning），不推翻整个任务。
        """
        anchor_source_url = str(payload.get("anchor_source_url") or "").strip()
        if not anchor_source_url or not generated_shots:
            return ""
        try:
            tail_png = extract_video_tail_frame(anchor_source_url)
            digest = hashlib.sha1(anchor_source_url.encode("utf-8")).hexdigest()[:12]
            anchor_beat_id = str(payload.get("anchor_beat_id") or "prev")
            uploaded = comfy.upload_image_bytes(
                tail_png,
                subfolder=subfolder,
                preferred_name=f"anchor-{anchor_beat_id}-{digest}.png",
            )
        except Exception as anchor_error:
            payload["anchor_warning"] = f"锚定尾帧抽取/上传失败，本次按无锚定补跑：{anchor_error}"[:1000]
            return ""
        image_file = str(uploaded.get("imageFile") or "")
        if image_file:
            first_shot = generated_shots[0]
            first_shot["anchor_image_file"] = image_file
            first_shot["prompt"] = strip_picture_tags(str(first_shot.get("prompt") or ""))
            payload["anchor_image_file"] = image_file
        return image_file

    @classmethod
    def _run_timeline_job(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        task_type: str,
        generated_shots: list[dict[str, Any]],
        definition: Any,
        resolved_workflow_id: str,
    ) -> str:
        capabilities = TimelineRenderCapabilities(
            supports_timeline=bool(definition and definition.supports_timeline),
            supports_multi_segment=bool(definition and definition.supports_multi_segment),
            max_segments=(definition.max_segments if definition else 1) or 1,
            max_total_frames=(definition.max_total_frames if definition else 192) or 192,
            supports_segment_continuity=bool(definition and definition.supports_segment_continuity),
            supports_audio_batch=bool(definition and definition.supports_audio_batch),
        )
        chunks = plan_timeline_chunks(generated_shots, capabilities)
        preview = cls._refine_preview_enabled(payload)
        previous_chunks = {} if preview else {
            tuple(item.get("shot_ids") or []): item
            for item in (payload.get("render_plan") or {}).get("chunks", [])
            if isinstance(item, dict)
        }
        render_chunks = []
        output_start = 0.0
        for index, chunk in enumerate(chunks):
            shot_ids = [str(shot.get("beat_id")) for shot in chunk]
            previous = previous_chunks.get(tuple(shot_ids)) or {}
            cached = bool(previous.get("output"))
            output_duration = sum(float(shot.get("duration_sec") or 8) for shot in chunk)
            render_chunks.append({
                "index": index, "shot_ids": shot_ids,
                "status": "succeeded" if cached else "queued",
                "output_start": output_start, "output_duration": output_duration,
                **({key: previous[key] for key in ("output", "timeline", "render_request", "director_report", "shots_published") if key in previous} if cached else {}),
            })
            output_start += output_duration
        payload["render_plan"] = {
            "status": "running",
            "mode": "timeline",
            "capabilities": capabilities.as_dict(),
            "chunk_count": len(chunks),
            "chunks": render_chunks,
            "assembly": None,
        }
        chunk_outputs: list[dict[str, str]] = []
        preview_outputs: list[dict[str, str]] = []
        continuations: list[dict[str, Any]] = []
        beats_by_id: dict[str, dict[str, Any]] = {}
        clip_urls = payload.get("shot_clip_urls")
        clip_urls = clip_urls if isinstance(clip_urls, dict) else {}
        total_chunks = len(chunks)
        for index, chunk in enumerate(chunks):
            if payload["render_plan"]["chunks"][index].get("status") == "succeeded":
                output_start = payload["render_plan"]["chunks"][index]["output_start"]
                for shot in generated_shots:
                    if str(shot.get("beat_id")) in set(payload["render_plan"]["chunks"][index]["shot_ids"]):
                        shot.update({
                            "segmentIndex": index,
                            "renderStatus": "succeeded",
                            "promptSnapshot": shot.get("prompt") or "",
                            "outputStart": output_start,
                            "outputDuration": float(shot.get("duration_sec") or 8),
                        })
                        # 复用已渲染分段时把上次段级发布的地址带回来，否则收尾会重切整片并多出重复 take。
                        cached_url = str(clip_urls.get(str(shot.get("beat_id") or "")) or "").strip()
                        if cached_url:
                            shot["video_url"] = cached_url
                chunk_outputs.append(payload["render_plan"]["chunks"][index]["output"])
                # 复用分段同样按镜落地：旧批次没有逐镜地址时，重试也能一边下载一边出片，而不是等整批收尾。
                cls._publish_chunk_shots(job_id, payload, comfy, index, generated_shots, beats_by_id)
                continue
            render_request = comfy.build_render_request(
                chunk,
                task_type,
                render_scope=str(payload.get("render_scope") or "episode"),
                episode_id=str(payload.get("episode_id") or ""),
                workflow_id=str(resolved_workflow_id),
                render_pass=str(payload.get("render_pass") or "final"),
                options=payload,
            )
            timeline = render_request["timeline_data"]
            workflow = comfy.build_workflow(
                timeline, task_type,
                f"video/{payload['project_id']}/{payload['episode_id']}/{job_id}/segment-{index + 1}",
                options=payload,
            )
            payload["render_plan"]["chunks"][index]["timeline"] = timeline
            payload["render_plan"]["chunks"][index]["render_request"] = render_request
            payload["render_plan"]["chunks"][index]["status"] = "submitted"
            payload["timeline"] = timeline if len(chunks) == 1 else None
            payload["workflow_request"] = workflow if len(chunks) == 1 else None
            history, output = cls._await_comfy(
                job_id, payload, comfy, workflow, submission_index=index + 1,
                completed_units=index, total_units=total_chunks,
            )
            chunk_shot_ids = set(payload["render_plan"]["chunks"][index]["shot_ids"])
            if preview:
                payload["render_plan"]["chunks"][index].update({
                    "status": "awaiting_refine",
                    "preview_output": output,
                    "director_report": cls._director_report(history.get("outputs") or {}),
                })
                for shot in generated_shots:
                    if str(shot.get("beat_id")) in chunk_shot_ids:
                        shot["segmentIndex"] = index
                        shot["renderStatus"] = "awaiting_refine"
                        shot["promptSnapshot"] = shot.get("prompt") or ""
                        shot["outputStart"] = payload["render_plan"]["chunks"][index]["output_start"]
                        shot["outputDuration"] = float(shot.get("duration_sec") or 8)
                continuations.append({
                    "index": index,
                    "shot_ids": list(chunk_shot_ids),
                    "workflow": continuation_workflow(workflow, video_node="16", output_node="17"),
                    "preview_output": output,
                })
                preview_outputs.append(output)
                cls._set_state(job_id, payload, "running", 90)
                continue
            payload["render_plan"]["chunks"][index].update({
                "status": "succeeded",
                "output": output,
                "director_report": cls._director_report(history.get("outputs") or {}),
            })
            for shot in generated_shots:
                if str(shot.get("beat_id")) in chunk_shot_ids:
                    shot["segmentIndex"] = index
                    shot["renderStatus"] = "succeeded"
                    shot["promptSnapshot"] = shot.get("prompt") or ""
                    shot["continuityIn"] = shot.get("continuity") or {}
                    shot["continuityOut"] = shot.get("continuity") or {}
                    shot["outputStart"] = payload["render_plan"]["chunks"][index]["output_start"]
                    shot["outputDuration"] = float(shot.get("duration_sec") or 8)
            chunk_outputs.append(output)
            cls._publish_chunk_shots(job_id, payload, comfy, index, generated_shots, beats_by_id)
            cls._set_state(job_id, payload, "running", cls._overall_render_progress(0, completed_units=index + 1, total_units=total_chunks))

        if preview:
            preview_url, merged = cls._publish_preview_result(job_id, payload, comfy, preview_outputs)
            payload["refine_continuation"] = {
                "status": "awaiting",
                "mode": "timeline",
                "quality": str(payload.get("refine_quality") or "1.0"),
                "quality_mode": str(payload.get("refine_quality_mode") or "auto"),
                "preview_url": preview_url,
                "preview_merged": merged,
                "chunks": continuations,
            }
            cls._mark_awaiting_refine(job_id, payload, preview_url)
            return None
        return cls._publish_timeline_result(job_id, payload, comfy, chunk_outputs)

    @classmethod
    def _run_shot_graph_job(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        generated_shots: list[dict[str, Any]],
        resolved_workflow_id: str,
    ) -> str | None:
        if not generated_shots:
            raise RuntimeError("逐镜任务没有可生成的镜头")
        preview = cls._refine_preview_enabled(payload)
        payload["render_plan"] = {
            "status": "running",
            "mode": "shot_graph",
            "workflow_id": resolved_workflow_id,
            "chunk_count": len(generated_shots),
            "chunks": [],
            "assembly": None,
        }
        result_url = ""
        preview_outputs: list[dict[str, str]] = []
        continuations: list[dict[str, Any]] = []
        for index, shot in enumerate(generated_shots):
            shot_options = {**payload, "duration": float(shot.get("duration_sec") or 8)}
            workflow = comfy.build_shot_workflow(
                resolved_workflow_id,
                str(shot.get("prompt") or ""),
                shot.get("uploaded_refs") or [],
                f"video/{payload['project_id']}/{payload['episode_id']}/{job_id}/shot-{index + 1}",
                options=shot_options,
            )
            payload["workflow_request"] = workflow if len(generated_shots) == 1 else payload.get("workflow_request")
            payload["render_plan"]["chunks"].append({
                "index": index,
                "shot_ids": [str(shot.get("beat_id") or "")],
                "status": "submitted",
            })
            _history, output = cls._await_comfy(
                job_id, payload, comfy, workflow, submission_index=index + 1,
                completed_units=index, total_units=len(generated_shots),
            )
            if preview:
                payload["render_plan"]["chunks"][index].update({
                    "status": "awaiting_refine",
                    "preview_output": output,
                })
                shot["renderStatus"] = "awaiting_refine"
                shot["promptSnapshot"] = shot.get("prompt") or ""
                continuations.append({
                    "index": index,
                    "shot_ids": [str(shot.get("beat_id") or "")],
                    "beat_id": str(shot.get("beat_id") or ""),
                    "workflow": continuation_workflow(workflow),
                    "preview_output": output,
                })
                preview_outputs.append(output)
                cls._set_state(job_id, payload, "running", 90)
                continue
            payload["render_plan"]["chunks"][index].update({"status": "succeeded", "output": output})
            shot["renderStatus"] = "succeeded"
            shot["promptSnapshot"] = shot.get("prompt") or ""
            result_url = cls._publish_single_output(comfy, output, job_id=job_id, payload=payload)
            if len(generated_shots) > 1:
                try:
                    updates = cls._persist_shot_original_video(
                        payload["project_id"],
                        payload["episode_id"],
                        str(shot.get("beat_id")),
                        result_url,
                        job_id=job_id,
                        scope=str(payload.get("render_scope") or "shot"),
                    )
                    shot["video_url"] = result_url
                    shot["video_takes"] = updates.get("video_takes")
                    shot["video_take_id"] = updates.get("video_take_id")
                except Exception as beat_update_error:
                    payload["beat_update_warning"] = str(beat_update_error)
            cls._set_state(
                job_id, payload, "running",
                cls._overall_render_progress(0, completed_units=index + 1, total_units=len(generated_shots)),
            )
        if preview:
            preview_url, merged = cls._publish_preview_result(job_id, payload, comfy, preview_outputs)
            payload["refine_continuation"] = {
                "status": "awaiting",
                "mode": "shot_graph",
                "quality": str(payload.get("refine_quality") or "1.0"),
                "quality_mode": str(payload.get("refine_quality_mode") or "auto"),
                "preview_url": preview_url,
                "preview_merged": merged,
                "chunks": continuations,
            }
            cls._mark_awaiting_refine(job_id, payload, preview_url)
            return None
        return result_url

    @classmethod
    def _run_compose_job(cls, job_id: str, payload: dict[str, Any]) -> None:
        from .dubbing_lines import expand_episode_lines
        from .dubbing_mix import contributing_lines_for_beat, mix_dubbing_enabled, mix_shot_with_lines

        cls._set_state(job_id, payload, "downloading", 20)
        shots = sorted(payload.get("source_shots") or [], key=lambda item: int(item.get("sequence") or 0))
        if not shots:
            raise RuntimeError("合成任务没有镜头视频")
        mix_dubbing = mix_dubbing_enabled(payload)
        dubbing_lines: list[dict[str, Any]] = []
        if mix_dubbing:
            project_id = str(payload.get("project_id") or "")
            episode_id = str(payload.get("episode_id") or "")
            detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
            dubbing_lines = expand_episode_lines(detail.get("beats") or [], [])
        chunks: list[bytes] = []
        mixed_beats: list[str] = []
        muted_beats: list[str] = []
        for index, shot in enumerate(shots):
            url = str(shot.get("video_url") or "").strip()
            if not url:
                raise RuntimeError(f"Beat {shot.get('sequence') or index + 1} 缺少视频地址")
            response = requests.get(url, timeout=600)
            response.raise_for_status()
            if not response.content:
                raise RuntimeError(f"Beat {shot.get('sequence') or index + 1} 视频下载为空")
            clip = response.content
            beat_id = str(shot.get("beat_id") or "")
            overlay_lines = contributing_lines_for_beat(dubbing_lines, beat_id) if mix_dubbing else []
            if overlay_lines:
                clip = mix_shot_with_lines(clip, overlay_lines, cls._fetch_mix_audio)
                mixed_beats.append(beat_id)
                if any(str(item.get("mix") or "") == "replace" for item in overlay_lines):
                    muted_beats.append(beat_id)
            chunks.append(clip)
            cls._set_state(job_id, payload, "downloading", min(70, 20 + (index + 1) * 40 // max(1, len(shots))))
        payload["render_plan"] = payload.get("render_plan") or {}
        payload["render_plan"]["assembly"] = {"status": "running", "method": "ffmpeg_concat"}
        payload["dubbing_mix"] = {
            "enabled": mix_dubbing,
            "mixed_beats": mixed_beats,
            "muted_beats": muted_beats,
        }
        cls._set_state(job_id, payload, "assembling", 80)
        merged = concat_video_bytes(chunks)
        payload["render_plan"]["assembly"] = {"status": "succeeded", "method": "ffmpeg_concat"}
        if not QiniuService.get_config().available:
            raise RuntimeError("各镜视频已就绪，但七牛云存储未配置，无法发布合成成片")
        _, result_url = QiniuService.store_bytes("video", f"episode-{job_id}.mp4", merged)
        payload["render_plan"]["status"] = "succeeded"
        payload["result_kind"] = "episode_video"
        cls._write_episode_video(
            payload["project_id"],
            payload["episode_id"],
            url=result_url,
            source="composed",
            job_id=job_id,
        )
        timestamp = now_str()
        execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'completed', progress = 100, result_url = %s,
              payload_json = %s, error_message = NULL, completed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (result_url, json.dumps(payload, ensure_ascii=False), timestamp, timestamp, job_id),
        )

    @staticmethod
    def _fetch_mix_audio(url: str) -> bytes:
        response = requests.get(url, timeout=120)
        response.raise_for_status()
        content = response.content or b""
        if not content:
            raise RuntimeError("配音下载为空")
        return content

    @staticmethod
    def _episode_beats_by_id(project_id: str, episode_id: str) -> dict[str, dict[str, Any]]:
        try:
            detail = ProjectDetailService.get_episode_detail(project_id, episode_id)
        except Exception:
            return {}
        return {
            str(item.get("id") or ""): item
            for item in (detail.get("beats") or [])
            if isinstance(item, dict) and item.get("id")
        }

    @classmethod
    def _persist_beat_shot(
        cls,
        payload: dict[str, Any],
        shot: dict[str, Any],
        url: str,
        *,
        job_id: str,
        scope: str,
        beats_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        cache = beats_by_id if beats_by_id is not None else {}
        beat_id = str(shot.get("beat_id") or "")
        updates = cls._persist_shot_original_video(
            str(payload.get("project_id") or ""),
            str(payload.get("episode_id") or ""),
            beat_id,
            url,
            job_id=job_id,
            scope=scope,
            beat=cache.get(beat_id),
        )
        shot["video_url"] = url
        shot["video_takes"] = updates.get("video_takes")
        shot["video_take_id"] = updates.get("video_take_id")
        current = cache.get(beat_id)
        if current is not None:
            current.update(updates)

    @classmethod
    def _split_and_publish_shots(
        cls,
        payload: dict[str, Any],
        shots: list[dict[str, Any]],
        content: bytes,
        *,
        job_id: str,
        scope: str,
        beats_by_id: dict[str, dict[str, Any]],
    ) -> list[str]:
        """把一段成片按镜切开并逐镜采纳；单镜段直接整段落地，不进 ffmpeg。"""
        durations = timeline_output_durations(payload, shots)
        frame_rate = timeline_output_frame_rate(payload)
        split_options = {"frame_rate": frame_rate} if frame_rate is not None else {}
        clips = split_timeline_bytes(content, durations, **split_options)
        if len(clips) != len(shots):
            raise RuntimeError("Timeline 分段数量与选中镜头数不一致")
        urls: list[str] = []
        for shot, clip in zip(shots, clips):
            _, url = QiniuService.store_bytes(
                "video",
                f"beat-{shot.get('sequence')}-{payload.get('episode_id')}-{secrets.token_hex(4)}.mp4",
                clip,
            )
            urls.append(url)
            cls._persist_beat_shot(payload, shot, url, job_id=job_id, scope=scope, beats_by_id=beats_by_id)
        return urls

    @classmethod
    def _publish_chunk_shots(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        chunk_index: int,
        shots: list[dict[str, Any]],
        beats_by_id: dict[str, dict[str, Any]],
    ) -> None:
        """段一出片就按镜落地，让工坊逐镜可播；整批收尾会复用这些地址不再重切。"""
        scope = str(payload.get("render_scope") or "")
        if scope not in _CHUNK_SHOT_PUBLISH_SCOPES:
            return
        chunks = (payload.get("render_plan") or {}).get("chunks") or []
        if not isinstance(chunks, list) or not 0 <= chunk_index < len(chunks):
            return
        if len(chunks) == 1 and scope in _SHOT_TAKE_SCOPES:
            # 单段选镜下一步就是整批收尾，收尾会按镜落地；提前发布只会把同一片子再传一次、多出一条 Take。
            # 整集直出的收尾只产一条 episode_video，不拆镜，所以单段也必须在这里按镜落地。
            return
        chunk = chunks[chunk_index] or {}
        if chunk.get("shots_published"):
            # 本段已经按镜落地过，重试复用时不得再传一次、再采纳一条 Take。
            return
        output = chunk.get("output")
        if not isinstance(output, dict) or not output:
            return
        shot_ids = {str(item or "") for item in (chunk.get("shot_ids") or [])}
        chunk_shots = [item for item in shots if str(item.get("beat_id") or "") in shot_ids]
        if not chunk_shots:
            return
        if not QiniuService.get_config().available:
            payload["storage_warning"] = "七牛云存储未配置，本段暂不能提前按镜发布"
            return
        if not beats_by_id:
            beats_by_id.update(cls._episode_beats_by_id(
                str(payload.get("project_id") or ""), str(payload.get("episode_id") or ""),
            ))
        try:
            urls = cls._split_and_publish_shots(
                payload, chunk_shots, comfy.download_output(output),
                job_id=job_id, scope=scope, beats_by_id=beats_by_id,
            )
        except Exception as publish_error:
            # 提前发布只是让工坊更早可看，失败不能推翻已经成功的远端分段。
            payload["beat_update_warning"] = str(publish_error)[:1000]
            return
        chunk["shots_published"] = True
        clips = payload.get("shot_clip_urls")
        if not isinstance(clips, dict):
            clips = {}
            payload["shot_clip_urls"] = clips
        clips.update({
            str(shot.get("beat_id") or ""): url for shot, url in zip(chunk_shots, urls)
        })

    @classmethod
    def _write_selected_beat_videos(
        cls,
        payload: dict[str, Any],
        shots: list[dict[str, Any]],
        result_url: str,
        job_id: str = "",
    ) -> None:
        scope = str(payload.get("render_scope") or "shot")
        if not shots:
            return
        durations = timeline_output_durations(payload, shots)
        plan = payload.get("render_plan") or {}
        if plan.get("mode") == "timeline":
            output_start = 0.0
            spans = {}
            for shot, length in zip(shots, durations):
                shot.update({"outputStart": output_start, "outputDuration": length})
                spans[str(shot.get("beat_id") or "")] = length
                output_start += length
            plan["total_duration"] = output_start
            chunk_start = 0.0
            for chunk in plan.get("chunks") or []:
                length = sum(spans.get(str(beat_id), 0.0) for beat_id in chunk.get("shot_ids") or [])
                if length:
                    chunk.update({"output_start": chunk_start, "output_duration": length})
                    chunk_start += length
        beats_by_id = cls._episode_beats_by_id(
            str(payload.get("project_id") or ""), str(payload.get("episode_id") or ""),
        )

        if len(shots) == 1:
            cls._persist_beat_shot(payload, shots[0], result_url, job_id=job_id, scope=scope, beats_by_id=beats_by_id)
            return
        if all(str(shot.get("video_url") or "").strip() for shot in shots):
            split_urls = [str(shot.get("video_url") or "").strip() for shot in shots]
            for shot, url in zip(shots, split_urls):
                cls._persist_beat_shot(payload, shot, url, job_id=job_id, scope=scope, beats_by_id=beats_by_id)
            payload["shot_video_urls"] = split_urls
            return
        if not QiniuService.get_config().available:
            raise RuntimeError("Timeline 已生成，但七牛云存储未配置，无法写入各镜成片")
        response = requests.get(result_url, timeout=600)
        response.raise_for_status()
        if not response.content:
            raise RuntimeError("Timeline 成片下载为空，无法按镜拆分")
        frame_rate = timeline_output_frame_rate(payload)
        split_options = {"frame_rate": frame_rate} if frame_rate is not None else {}
        clips = split_timeline_bytes(response.content, durations, **split_options)
        if len(clips) != len(shots):
            raise RuntimeError("Timeline 分段数量与选中镜头数不一致")
        published: list[str] = []
        for shot, clip in zip(shots, clips):
            # 段级发布可能已落地部分镜头，重切整片时沿用这些地址，避免同一镜重复生成 take。
            existing = str(shot.get("video_url") or "").strip()
            if existing:
                published.append(existing)
                continue
            _, url = QiniuService.store_bytes(
                "video",
                f"beat-{shot.get('sequence')}-{payload.get('episode_id')}-{secrets.token_hex(4)}.mp4",
                clip,
            )
            published.append(url)
            cls._persist_beat_shot(payload, shot, url, job_id=job_id, scope=scope, beats_by_id=beats_by_id)
        payload["shot_video_urls"] = published

    @classmethod
    def _write_episode_video(
        cls,
        project_id: str,
        episode_id: str,
        *,
        url: str,
        source: str,
        job_id: str,
    ) -> None:
        timestamp = now_str()
        with transaction_cursor() as cursor:
            cursor.execute(
                "SELECT data_json FROM ai_project_episodes WHERE id = %s AND project_id = %s FOR UPDATE",
                (episode_id, project_id),
            )
            episode_row = cursor.fetchone()
            if not episode_row:
                raise ValueError("分集不存在")
            try:
                data = json.loads(episode_row.get("data_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            data["episode_video_url"] = url
            data["episode_video_source"] = source
            data["episode_video_job_id"] = job_id
            cursor.execute(
                "UPDATE ai_project_episodes SET data_json = %s, updated_at = %s WHERE id = %s AND project_id = %s",
                (json.dumps(data, ensure_ascii=False), timestamp, episode_id, project_id),
            )

    @staticmethod
    def _merge_chunk_videos(
        comfy: ComfyVideoClient,
        outputs: list[dict[str, str]],
        *,
        prefix_clips: list[bytes] | None = None,
    ) -> bytes:
        # prefix_clips：B3 续写时排在最前面的已有成片（按 sequence 顺序）。
        return concat_video_bytes([
            *(prefix_clips or []),
            *(comfy.download_output(output) for output in outputs),
        ])

    @staticmethod
    def _apply_render_scope_settings(settings: dict[str, Any], render_scope: str) -> None:
        # Two-pass always stops after the first pass; a whole-episode render cannot pause.
        if render_scope == "episode":
            settings["refine_preview"] = False

    @staticmethod
    def _refine_preview_enabled(options: dict[str, Any] | None) -> bool:
        values = dict(options or {})
        if not coerce_bool_option(values.get("refine_enabled", False), label="二采精修"):
            return False
        return coerce_bool_option(values.get("refine_preview", False), label="先预览一采")

    @classmethod
    def _publish_single_output(
        cls,
        comfy: ComfyVideoClient,
        output: dict[str, str],
        *,
        job_id: str,
        payload: dict[str, Any],
        filename: str | None = None,
    ) -> str:
        payload["comfy_output"] = output
        url = comfy.view_url(output)
        try:
            if QiniuService.get_config().available:
                content = comfy.download_output(output)
                _, url = QiniuService.store_bytes("video", filename or output["filename"], content)
        except Exception as upload_error:
            payload["storage_warning"] = str(upload_error)
        return url

    @classmethod
    def _publish_preview_result(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        outputs: list[dict[str, str]],
    ) -> tuple[str, bool]:
        if not outputs:
            raise RuntimeError("一采预览没有返回视频")
        if len(outputs) == 1:
            url = cls._publish_single_output(
                comfy, outputs[0], job_id=job_id, payload=payload, filename=f"preview-{job_id}.mp4",
            )
            return url, True
        payload.setdefault("render_plan", {})["assembly"] = {"status": "running", "method": "ffmpeg_concat"}
        cls._set_state(job_id, payload, "assembling", 94)
        merged = cls._merge_chunk_videos(comfy, outputs)
        payload["render_plan"]["assembly"] = {"status": "succeeded", "method": "ffmpeg_concat"}
        if not QiniuService.get_config().available:
            payload["storage_warning"] = "七牛云存储未配置，多段一采预览只能显示第一段"
            return comfy.view_url(outputs[0]), False
        _, url = QiniuService.store_bytes("video", f"preview-{job_id}.mp4", merged)
        return url, True

    @classmethod
    def _publish_timeline_result(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        chunk_outputs: list[dict[str, str]],
    ) -> str:
        if not chunk_outputs:
            raise RuntimeError("Timeline 任务没有可发布的视频")
        # B3 续写：前缀已有成片参与合并，整集成片 = 前缀片段 + 本次分段。
        prefix_clips = cls._download_anchor_prefix_clips(payload)
        if len(chunk_outputs) == 1 and not prefix_clips:
            return cls._publish_single_output(comfy, chunk_outputs[0], job_id=job_id, payload=payload)
        assembly_extra = {"prefix_clips": len(prefix_clips)} if prefix_clips else {}
        payload.setdefault("render_plan", {})["assembly"] = {"status": "running", "method": "ffmpeg_concat", **assembly_extra}
        cls._set_state(job_id, payload, "assembling", 96)
        merged = cls._merge_chunk_videos(comfy, chunk_outputs, prefix_clips=prefix_clips)
        payload["render_plan"]["assembly"] = {"status": "succeeded", "method": "ffmpeg_concat", **assembly_extra}
        if not QiniuService.get_config().available:
            raise RuntimeError("整集分段已经生成，但七牛云存储未配置，无法发布 ffmpeg 合成结果")
        _, result_url = QiniuService.store_bytes("video", f"episode-{job_id}.mp4", merged)
        return result_url

    @staticmethod
    def _download_anchor_prefix_clips(payload: dict[str, Any]) -> list[bytes]:
        """下载续写前缀的已有成片字节；任一前缀下载失败直接失败任务（禁止拼出缺前缀的假整集）。"""
        raw = payload.get("anchor_prefix_urls")
        if not isinstance(raw, list) or not raw:
            return []
        clips: list[bytes] = []
        for url in raw:
            clean = str(url or "").strip()
            if not clean:
                continue
            response = requests.get(clean, timeout=600)
            response.raise_for_status()
            if not response.content:
                raise RuntimeError(f"续写前缀成片下载为空：{clean}")
            clips.append(response.content)
        return clips

    @classmethod
    def _mark_awaiting_refine(cls, job_id: str, payload: dict[str, Any], preview_url: str) -> None:
        payload["runtime_stage"] = "awaiting_refine"
        payload["render_plan"] = payload.get("render_plan") or {}
        payload["render_plan"]["status"] = "awaiting_refine"
        payload["result_kind"] = "episode_video" if payload.get("render_scope") == "episode" else "shot_video"
        timestamp = now_str()
        execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'awaiting_refine', progress = 90, result_url = %s,
              payload_json = %s, error_message = NULL, completed_at = NULL, updated_at = %s
            WHERE id = %s
            """,
            (preview_url, json.dumps(payload, ensure_ascii=False), timestamp, job_id),
        )

    @classmethod
    def _run_refine_continuation(cls, job_id: str, payload: dict[str, Any]) -> None:
        continuation = payload.get("refine_continuation") or {}
        chunks = [item for item in (continuation.get("chunks") or []) if isinstance(item, dict)]
        if not chunks:
            raise RuntimeError("没有已保存的二采工作流，请重新生成")
        mode = str(continuation.get("mode") or "timeline")
        shots = payload.get("shots") or []
        render_plan_chunks = (payload.get("render_plan") or {}).get("chunks") or []
        comfy = ComfyVideoClient(payload["comfy_base_url"])
        comfy.ping()
        cls._set_state(job_id, payload, "preparing", 10)
        final_outputs: list[dict[str, str]] = []
        base_submissions = int(payload.get("comfy_submission_count") or 0)
        for position, chunk in enumerate(chunks):
            workflow = chunk.get("workflow")
            if not isinstance(workflow, dict) or not workflow:
                raise RuntimeError("二采工作流缺失，请重新生成")
            _history, output = cls._await_comfy(
                job_id, payload, comfy, workflow, submission_index=base_submissions + position + 1,
                completed_units=position, total_units=len(chunks),
            )
            final_outputs.append(output)
            chunk["output"] = output
            index = chunk.get("index")
            if isinstance(index, int) and 0 <= index < len(render_plan_chunks):
                render_plan_chunks[index].update({"status": "succeeded", "output": output})
                render_plan_chunks[index].pop("preview_output", None)
            if mode == "shot_graph":
                shot = cls._find_shot(shots, chunk)
                if shot is not None:
                    shot["renderStatus"] = "succeeded"
                    shot["promptSnapshot"] = shot.get("prompt") or ""
            cls._set_state(job_id, payload, "running", min(95, 60 + 35 * (position + 1) // len(chunks)))

        if mode == "shot_graph":
            result_url = ""
            for position, output in enumerate(final_outputs):
                chunk = chunks[position]
                shot = cls._find_shot(shots, chunk)
                result_url = cls._publish_single_output(comfy, output, job_id=job_id, payload=payload)
                if shot is not None:
                    shot["video_url"] = result_url
                if len(chunks) > 1 and shot is not None:
                    try:
                        updates = cls._persist_shot_original_video(
                            payload["project_id"],
                            payload["episode_id"],
                            str(shot.get("beat_id")),
                            result_url,
                            job_id=job_id,
                            scope=str(payload.get("render_scope") or "shot"),
                        )
                        shot["video_takes"] = updates.get("video_takes")
                        shot["video_take_id"] = updates.get("video_take_id")
                    except Exception as beat_update_error:
                        payload["beat_update_warning"] = str(beat_update_error)
        else:
            result_url = cls._publish_timeline_result(job_id, payload, comfy, final_outputs)

        payload["render_plan"] = payload.get("render_plan") or {}
        payload["render_plan"]["status"] = "succeeded"
        payload["render_plan"]["total_duration"] = payload.get("total_duration_seconds")
        payload["result_kind"] = "shot_video"
        continuation["status"] = "succeeded"
        payload["refine_continuation"] = continuation
        if shots:
            try:
                cls._write_selected_beat_videos(payload, shots, result_url, job_id=job_id)
            except Exception as beat_update_error:
                payload["beat_update_warning"] = str(beat_update_error)
        timestamp = now_str()
        execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'completed', progress = 100, result_url = %s,
              payload_json = %s, error_message = NULL, completed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (result_url, json.dumps(payload, ensure_ascii=False), timestamp, timestamp, job_id),
        )

    @staticmethod
    def _find_shot(shots: list[dict[str, Any]], chunk: dict[str, Any]) -> dict[str, Any] | None:
        beat_id = str(chunk.get("beat_id") or "").strip()
        if not beat_id:
            ids = [str(item) for item in (chunk.get("shot_ids") or []) if str(item or "").strip()]
            beat_id = ids[0] if len(ids) == 1 else ""
        if not beat_id:
            return None
        return next((item for item in shots if str(item.get("beat_id") or "") == beat_id), None)

    @staticmethod
    def _overall_render_progress(segment_percent: float, *, completed_units: int, total_units: int) -> int:
        """把单段采样百分比折算进整批进度，避免多段任务每段都从 0 重新爬。"""
        total = max(1, int(total_units or 1))
        done = max(0, min(total, int(completed_units or 0)))
        frac = max(0.0, min(1.0, float(segment_percent or 0) / 100))
        ratio = min(1.0, (done + frac) / total)
        return int(40 + 55 * ratio)

    @classmethod
    def _await_comfy(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        workflow: dict[str, Any],
        *,
        submission_index: int,
        completed_units: int = 0,
        total_units: int = 1,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        def on_progress(value: int) -> None:
            percent = cls._overall_render_progress(
                value, completed_units=completed_units, total_units=total_units,
            )
            cls._set_state(job_id, payload, "running", percent)

        def on_submitted(submitted: dict[str, Any]) -> None:
            payload["comfy_submission_count"] = submission_index
            payload.update({
                "client_id": submitted["client_id"],
                "prompt_id": submitted["prompt_id"],
                "queue_number": submitted.get("number"),
                "node_errors": submitted.get("node_errors") or {},
            })
            cls._set_state(job_id, payload, "comfy_queued", 5)

        _submitted, history, output = comfy.submit_and_wait(
            workflow,
            progress=on_progress,
            on_submitted=on_submitted,
        )
        return history, output

    @staticmethod
    def _set_state(job_id: str, payload: dict[str, Any], status: str, progress: int) -> None:
        payload["runtime_stage"] = status
        timestamp = now_str()
        execute_sql(
            "UPDATE ai_project_jobs SET status = %s, progress = %s, payload_json = %s, updated_at = %s,"
            " worker_id = %s, lease_updated_at = %s WHERE id = %s",
            (status, progress, json.dumps(payload, ensure_ascii=False), timestamp, worker_id(), timestamp, job_id),
        )

    @classmethod
    def _store_upscaled_video(
        cls, comfy: ComfyVideoClient, output: dict[str, str], job_id: str, beat_id: str,
    ) -> str:
        result_url = comfy.view_url(output)
        if QiniuService.get_config().available:
            content = comfy.download_output(output)
            _, result_url = QiniuService.store_bytes(
                "video",
                f"clarify-{beat_id or job_id}-{secrets.token_hex(4)}.mp4",
                content,
            )
        return result_url

    @classmethod
    def _run_smart_clarify(
        cls,
        job_id: str,
        payload: dict[str, Any],
        comfy: ComfyVideoClient,
        shot: dict[str, Any],
    ) -> str:
        workflow = payload.get("clarify_workflow")
        if not isinstance(workflow, dict) or not workflow:
            raise RuntimeError("智能超清任务缺少可复放的生成图，请重新提交该镜头。")
        cls._set_state(job_id, payload, "upscaling", 30)

        def on_progress(value: int) -> None:
            cls._set_state(job_id, payload, "upscaling", 30 + max(0, min(99, value)) * 69 // 100)

        def on_submitted(submitted: dict[str, Any]) -> None:
            payload.update({
                "clarify_client_id": submitted.get("client_id"),
                "clarify_prompt_id": submitted.get("prompt_id"),
            })
            cls._set_state(job_id, payload, "upscaling", 30)

        output = comfy.run_director_refine(
            workflow,
            progress=on_progress,
            on_submitted=on_submitted,
            filename_prefix=(
                f"video/{payload.get('project_id')}/{payload.get('episode_id')}/{job_id}/clarify"
            ),
        )
        return cls._store_upscaled_video(comfy, output, job_id, str(shot.get("beat_id") or ""))

    @classmethod
    def _run_upscale_job(cls, job_id: str, payload: dict[str, Any]) -> None:
        cls._set_state(job_id, payload, "preparing", 10)
        comfy = ComfyVideoClient(payload["comfy_base_url"])
        comfy.ping()
        source_url = str(payload.get("source_video_url") or "").strip()
        shots = payload.get("source_shots") or []
        shot = shots[0] if shots else {"beat_id": payload.get("beat_id"), "sequence": 1, "duration_sec": payload.get("duration_per_beat")}
        if not source_url:
            source_url = str(shot.get("video_url") or "").strip()
        if not source_url:
            raise RuntimeError("智能超清任务缺少原片地址")
        payload["shots"] = [shot]
        upscaled_url = cls._run_smart_clarify(job_id, payload, comfy, shot)
        beat_id = str(payload.get("beat_id") or shot.get("beat_id") or "")
        if beat_id:
            beat_like: dict[str, Any] = {
                "id": beat_id,
                "video_url": source_url,
                "video_takes": shot.get("video_takes") or [],
                "video_take_id": shot.get("video_take_id"),
            }
            try:
                detail = ProjectDetailService.get_episode_detail(
                    str(payload.get("project_id") or ""),
                    str(payload.get("episode_id") or ""),
                )
                live = next(
                    (item for item in (detail.get("beats") or []) if str(item.get("id") or "") == beat_id),
                    None,
                )
                if isinstance(live, dict):
                    beat_like = live
                    if not beat_like.get("video_url"):
                        beat_like = {**live, "video_url": source_url}
            except Exception:
                pass
            updates = cls._attach_upscaled_to_adopted_take(beat_like, upscaled_url)
            ProjectDetailService.update_episode_beat(
                str(payload.get("project_id") or ""),
                str(payload.get("episode_id") or ""),
                beat_id,
                updates,
            )
        payload["upscaled_video_url"] = upscaled_url
        payload["upscaled_video_urls"] = [upscaled_url]
        payload["source_video_url"] = source_url
        payload["result_kind"] = "shot_upscale" if beat_id else "episode_upscale"
        payload["render_plan"] = payload.get("render_plan") or {}
        payload["render_plan"]["status"] = "succeeded"
        timestamp = now_str()
        execute_sql(
            """
            UPDATE ai_project_jobs SET status = 'completed', progress = 100, result_url = %s,
              payload_json = %s, error_message = NULL, completed_at = %s, updated_at = %s
            WHERE id = %s
            """,
            (upscaled_url, json.dumps(payload, ensure_ascii=False), timestamp, timestamp, job_id),
        )
        cls._mark_source_job_upscaled(str(payload.get("source_job_id") or ""), upscaled_url, source_url)

    @staticmethod
    def _director_report(outputs: dict[str, Any]) -> str:
        node = outputs.get("8") or {}
        values = node.get("text") or node.get("string") or []
        if isinstance(values, list):
            return "\n".join(str(value) for value in values)
        return str(values or "")
