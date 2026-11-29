"""阿里云百炼 DashScope 万相 3.0 视频（华北2）。"""

from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import requests
from PIL import Image, ImageOps

from .base import (
    CloudTaskSnapshot,
    CloudVideoError,
    CloudVideoSubmitRequest,
    CloudVideoUncertainSubmitError,
    cloud_video_provider_spec,
    normalize_cloud_task_status,
    normalize_video_urls,
    with_cloud_video_billing_caution,
)
from .dashscope_profiles import (
    DASHSCOPE_AUDIO_URL_OPTION,
    DASHSCOPE_MEDIA_URLS_OPTION,
    DashScopeVideoProfile,
    get_dashscope_profile,
)
from .dashscope_pixverse import PIXVERSE_I2V_MODELS, build_pixverse_request
from .http import CloudVideoHttpClient, POLL_TIMEOUT, SUBMIT_TIMEOUT

DASHSCOPE_WAN_MODEL = "wan3.0-video"
DASHSCOPE_WAN_PRIME_MODEL = "wan3.0-video-prime"
DASHSCOPE_WAN_RESOLUTIONS = ("480p", "720p", "1080p")
DASHSCOPE_WAN_RATIOS = ("16:9", "9:16", "21:9", "4:3", "1:1", "3:4", "adaptive")
DASHSCOPE_WAN_MIN_DURATION = 2
DASHSCOPE_WAN_MAX_DURATION = 30
DASHSCOPE_WAN_MAX_REFERENCES = 10
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_WORKSPACE_HOST = re.compile(r"[a-z0-9][a-z0-9-]*\.cn-beijing\.maas\.aliyuncs\.com")
_PICTURE_TOKEN = re.compile(r"<Picture (\d+)>", re.IGNORECASE)
_PICTURE_OR_LABEL_TOKEN = re.compile(r"(?:<Picture\s+(\d+)>|图\s*(\d+))", re.IGNORECASE)


def dashscope_video_base_url(value: str) -> str | None:
    """将同一官方业务空间的兼容接口地址转换为 DashScope 原生地址。"""
    try:
        parsed = urlsplit(value.strip())
        host = parsed.hostname or ""
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc.lower() != host or parsed.query or parsed.fragment:
        return None
    if host != "dashscope.aliyuncs.com" and not _WORKSPACE_HOST.fullmatch(host):
        return None
    if parsed.path.rstrip("/") not in {"", "/api/v1", "/compatible-mode/v1"}:
        return None
    return f"https://{host}/api/v1"


class DashScopeVideoClient:
    def __init__(self, base_url: str, api_key: str, *, session: requests.Session | None = None) -> None:
        native_url = dashscope_video_base_url(base_url or cloud_video_provider_spec("dashscope").default_base_url)
        if native_url is None:
            raise CloudVideoError("百炼视频服务地址必须使用华北2（北京）的官方 DashScope 地址。")
        self.http = CloudVideoHttpClient(native_url, session=session, provider_label="阿里云百炼视频")
        self.api_key = api_key

    @property
    def headers(self) -> dict[str, str]:
        if not self.api_key:
            raise CloudVideoError("请先保存同一百炼业务空间的 LLM API Key，或填写百炼视频 API Key。")
        return {"Authorization": f"Bearer {self.api_key}"}

    def submit(self, request: CloudVideoSubmitRequest) -> str:
        profile = _profile_for(request.model)
        prompt = request.prompt.strip()
        if profile.prompt_reference_syntax:
            prompt = _normalize_reference_prompt(prompt, profile)
        if not prompt and profile.prompt_required:
            raise CloudVideoError("请输入视频提示词。")
        if request.model in PIXVERSE_I2V_MODELS:
            body = build_pixverse_request(request)
            return self._submit_body(body)

        model_input: dict[str, Any] = {"prompt": prompt}
        if profile.supports_negative_prompt and request.negative_prompt:
            model_input["negative_prompt"] = request.negative_prompt.strip()
        media = _request_media(request, profile)
        if media:
            model_input["media"] = media
        if profile.task == "t2v" and profile.family == "wan-2.7":
            audio_url = _dashscope_audio_url(request)
            if audio_url:
                model_input["audio_url"] = audio_url

        options = request.options
        body = {"model": request.model, "input": model_input,
                "parameters": _parameters(request, profile)}
        return self._submit_body(body)

    def _submit_body(self, body: dict[str, Any]) -> str:
        response = self.http.request(
            "post", f"{self.http.base_url}/services/aigc/video-generation/video-synthesis",
            action="提交", timeout=SUBMIT_TIMEOUT, uncertain_on_read=True, uncertain_on_disconnect=True,
            allow_redirects=False, headers={**self.headers, "X-DashScope-Async": "enable"}, json=body,
        )
        if response.status_code >= 500 or response.status_code == 408:
            raise _uncertain_submit(f"HTTP {response.status_code}")
        payload = self._payload(response, "提交")
        output = payload.get("output")
        task_id = str(output.get("task_id") or "").strip() if isinstance(output, dict) else ""
        if not task_id:
            raise _uncertain_submit("未返回远端任务 ID")
        return task_id

    def poll(self, remote_task_id: str) -> CloudTaskSnapshot:
        response = self.http.request(
            "get", f"{self.http.base_url}/tasks/{quote(remote_task_id, safe='')}",
            action="查询", timeout=POLL_TIMEOUT, allow_redirects=False, headers=self.headers,
        )
        output = self._payload(response, "查询").get("output")
        if not isinstance(output, dict) or not output.get("task_status"):
            raise CloudVideoError("百炼视频查询未返回任务状态。")
        remote_status = str(output["task_status"]).strip().upper()
        if remote_status == "UNKNOWN":
            return CloudTaskSnapshot(status="failed", remote_status=remote_status, message="任务不存在或已过期。")
        status = normalize_cloud_task_status(remote_status)
        if status == "completed":
            videos = normalize_video_urls([str(output.get("video_url") or "")])
            if not videos:
                raise CloudVideoError("百炼视频已生成，但未返回成片地址。")
            return CloudTaskSnapshot(status=status, progress=100, video_urls=videos, remote_status=remote_status)
        if status == "failed":
            return CloudTaskSnapshot(status=status, remote_status=remote_status, message=self._error_detail(output))
        return CloudTaskSnapshot(status=status, remote_status=remote_status)

    def test_connection(self) -> str:
        response = self.http.request(
            "get", f"{self.http.base_url}/models/permissions", action="查询模型权限",
            timeout=POLL_TIMEOUT, allow_redirects=False, headers=self.headers,
            params={"model": DASHSCOPE_WAN_MODEL, "authorization_scope": "AUTHORIZED", "action": "INFERENCE"},
        )
        output = self._payload(response, "查询模型权限").get("output")
        permissions = output.get("permissions") if isinstance(output, dict) else None
        if not isinstance(permissions, list):
            raise CloudVideoError("百炼模型权限查询返回格式无效。")
        for item in permissions:
            if isinstance(item, dict) and item.get("model") == DASHSCOPE_WAN_MODEL:
                actions = item.get("permissions")
                if isinstance(actions, dict) and actions.get("inference") is True:
                    return "API Key 鉴权通过，已查到万相 3.0 标准版推理授权。"
        return "API Key 鉴权通过，暂未查到万相 3.0 标准版推理授权。请在百炼控制台核对模型开通及业务空间权限。"

    def balance(self) -> float | None:
        return None

    def _payload(self, response: requests.Response, action: str) -> dict[str, Any]:
        try:
            payload = self.http.parse_json(response, action, allow_client_error=True)
        except CloudVideoError as error:
            if action == "提交" and 200 <= response.status_code < 300:
                raise _uncertain_submit("返回格式无效") from error
            raise
        if response.status_code >= 300 or payload.get("code") or payload.get("success") is False:
            detail = self._error_detail(payload) or f"HTTP {response.status_code}"
            if response.status_code in {401, 403}:
                detail = f"请核对 API Key、地域和业务空间权限（{detail}）"
            raise CloudVideoError(f"{self.http.label(action)}失败：{detail}")
        return payload

    def _error_detail(self, payload: dict[str, Any]) -> str:
        detail = " ".join(str(payload[field]) for field in ("code", "message") if payload.get(field))
        return detail.replace(self.api_key, "***")[:400] if self.api_key else detail[:400]


def _uncertain_submit(detail: str) -> CloudVideoUncertainSubmitError:
    return CloudVideoUncertainSubmitError(with_cloud_video_billing_caution(f"百炼视频提交结果不确定（{detail}）"))


def _profile_for(model: str) -> DashScopeVideoProfile:
    try:
        return get_dashscope_profile(model)
    except KeyError as error:
        raise CloudVideoError(str(error).split(": ", 1)[-1]) from error


def _normalize_reference_prompt(prompt: str, profile: DashScopeVideoProfile) -> str:
    if not prompt:
        return prompt
    syntax = profile.prompt_reference_syntax
    if syntax == "wan3-picture":
        return _PICTURE_TOKEN.sub(r"图\1", prompt)
    if syntax == "happyhorse-image-brackets":
        return _PICTURE_OR_LABEL_TOKEN.sub(
            lambda match: f"[Image {match.group(1) or match.group(2)}]", prompt,
        )
    if syntax == "wan-image-video":
        return _PICTURE_OR_LABEL_TOKEN.sub(
            lambda match: f"Image {match.group(1) or match.group(2)}", prompt,
        )
    return prompt


def _parameters(request: CloudVideoSubmitRequest, profile: DashScopeVideoProfile) -> dict[str, Any]:
    options = request.options
    resolution = str(options.get("resolution") or profile.default_resolution).upper()
    if resolution not in profile.resolutions:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 不支持 {resolution} 分辨率。")
    try:
        duration = int(options.get("duration", profile.duration_default))
    except (TypeError, ValueError) as error:
        raise CloudVideoError("视频时长必须是整数秒。") from error
    if not profile.duration_min <= duration <= profile.duration_max:
        raise CloudVideoError(
            f"百炼模型 {profile.model_id} 的视频时长须为 {profile.duration_min}–{profile.duration_max} 秒。"
        )
    if profile.max_duration_with_video is not None and _has_reference_video(request):
        if duration > profile.max_duration_with_video:
            raise CloudVideoError(f"百炼模型 {profile.model_id} 带参考视频时最长 {profile.max_duration_with_video} 秒。")
    if profile.max_duration_without_video is not None and not _has_reference_video(request):
        if duration > profile.max_duration_without_video:
            raise CloudVideoError(f"百炼模型 {profile.model_id} 不带参考视频时最长 {profile.max_duration_without_video} 秒。")
    parameters: dict[str, Any] = {"resolution": resolution, "duration": duration}
    if profile.ratios is not None:
        ratio = str(options.get("aspect_ratio") or profile.ratios[0])
        if ratio not in profile.ratios:
            raise CloudVideoError(f"百炼模型 {profile.model_id} 不支持 {ratio} 画幅。")
        parameters["ratio"] = ratio
    if profile.supports_audio_toggle:
        parameters["audio"] = bool(options.get("generate_audio", True))
    if profile.supports_prompt_extend and "prompt_extend" in options:
        parameters["prompt_extend"] = bool(options["prompt_extend"])
    if profile.supports_watermark and "watermark" in options:
        parameters["watermark"] = bool(options["watermark"])
    if profile.supports_seed and options.get("seed") is not None:
        parameters["seed"] = options["seed"]
    return parameters


def _request_images(request: CloudVideoSubmitRequest) -> list[dict[str, str]]:
    """兼容旧内部调用点，按请求模型选择图片媒资协议。"""
    return _request_media(request, _profile_for(request.model))


def _request_media(request: CloudVideoSubmitRequest, profile: DashScopeVideoProfile) -> list[dict[str, str]]:
    override = request.options.get(DASHSCOPE_MEDIA_URLS_OPTION)
    if override is not None:
        return _validate_media_override(override, profile)

    if profile.family == "happyhorse-1.1":
        if profile.task == "t2v":
            _reject_local_media(request, "HappyHorse 文生视频")
            return []
        if profile.task == "i2v":
            if request.last_frame is not None or request.references:
                raise CloudVideoError("HappyHorse 图生视频只支持一张首帧图片。")
            if request.first_frame is None:
                raise CloudVideoError("HappyHorse 图生视频需要一张首帧图片。")
            return [{
                "type": "first_frame",
                "url": _image_or_remote(
                    request.first_frame, request, min_side=300, max_side=None, max_ratio=2.5,
                ),
            }]
        if request.first_frame is not None or request.last_frame is not None or request.video_references:
            raise CloudVideoError("HappyHorse 参考生视频只支持参考图片。")
        if not request.references:
            raise CloudVideoError("HappyHorse 参考生视频至少需要一张参考图片。")
        if len(request.references) > profile.max_reference_images:
            raise CloudVideoError(f"HappyHorse 参考生视频最多支持 {profile.max_reference_images} 张参考图片。")
        return [{"type": "reference_image", "url": _image_or_remote(
                    path, request, min_side=400, max_side=None, max_ratio=None,
                )}
                for path in request.references]

    if profile.family == "wan-2.7":
        if profile.task == "t2v":
            if request.first_frame or request.last_frame or request.references or request.video_references:
                raise CloudVideoError("万相 2.7 文生视频不支持图像或视频参考素材。")
            return []
        if profile.task == "i2v":
            if request.references or request.video_references:
                raise CloudVideoError("万相 2.7 图生视频请使用首帧、尾帧或续写视频输入。")
            if request.first_frame is None and request.last_frame is not None:
                raise CloudVideoError("请同时提供首帧与尾帧。")
            if request.first_frame is None:
                raise CloudVideoError("万相 2.7 图生视频需要首帧图片。")
            media = [{"type": "first_frame", "url": _image_or_remote(request.first_frame, request)}]
            if request.last_frame is not None:
                media.append({"type": "last_frame", "url": _image_or_remote(request.last_frame, request)})
            if request.audio_references:
                if len(request.audio_references) > 1:
                    raise CloudVideoError("万相 2.7 图生视频最多支持一个驱动音频。")
                media.append({"type": "driving_audio", "url": _remote_required(request.audio_references[0], request)})
            return media
        if request.last_frame is not None and request.first_frame is None:
            raise CloudVideoError("万相 2.7 参考生视频的首帧必须先于尾帧提供。")
        if len(request.references) > profile.max_reference_images:
            raise CloudVideoError(f"万相 2.7 参考生视频最多支持 {profile.max_reference_images} 张参考图片。")
        if len(request.video_references) > profile.max_reference_videos:
            raise CloudVideoError(f"万相 2.7 参考生视频最多支持 {profile.max_reference_videos} 个参考视频。")
        if len(request.references) + len(request.video_references) > 5:
            raise CloudVideoError("万相 2.7 参考生视频的参考图和参考视频合计最多 5 个。")
        media: list[dict[str, str]] = []
        if request.first_frame is not None:
            media.append({"type": "first_frame", "url": _image_or_remote(request.first_frame, request)})
        media.extend({"type": "reference_image", "url": _image_or_remote(path, request)}
                     for path in request.references)
        media.extend({"type": "reference_video", "url": _remote_required(path, request)}
                     for path in request.video_references)
        if request.audio_references:
            raise CloudVideoError("万相 2.7 参考音色请通过 dashscope_media_urls 绑定到参考图或视频。")
        if not media:
            raise CloudVideoError("万相 2.7 参考生视频至少需要一份参考素材。")
        return media

    # Wan 3.0 preserves the old image-only local path behavior.
    if request.last_frame is not None and request.first_frame is None:
        raise CloudVideoError("请同时提供首帧与尾帧。")
    if request.first_frame is not None and request.references:
        raise CloudVideoError("首尾帧与参考图不能同时使用。")
    if len(request.references) > DASHSCOPE_WAN_MAX_REFERENCES:
        raise CloudVideoError(f"百炼视频最多支持 {DASHSCOPE_WAN_MAX_REFERENCES} 张参考图。")
    if request.audio_references or request.video_references:
        raise CloudVideoError("百炼视频的音频或视频参考素材需要由服务层提供签名 URL。")
    if request.first_frame is not None:
        frames = [("first_frame", request.first_frame)]
        if request.last_frame is not None:
            frames.append(("last_frame", request.last_frame))
    else:
        frames = [("reference_image", image) for image in request.references]
    return [{"type": role, "url": _image_or_remote(path, request)} for role, path in frames]


def _validate_media_override(raw: Any, profile: DashScopeVideoProfile) -> list[dict[str, str]]:
    if not isinstance(raw, (list, tuple)):
        raise CloudVideoError(f"{DASHSCOPE_MEDIA_URLS_OPTION} 必须是媒资对象列表。")
    media: list[dict[str, str]] = []
    counts: dict[str, int] = {}
    voice_count = 0
    for item in raw:
        if not isinstance(item, dict):
            raise CloudVideoError("百炼媒资对象必须是字典。")
        media_type = str(item.get("type") or "").strip()
        url = str(item.get("url") or "").strip()
        if media_type not in profile.media_types:
            raise CloudVideoError(f"百炼模型 {profile.model_id} 不支持 {media_type or '空'} 媒资类型。")
        if not url:
            raise CloudVideoError(f"百炼媒资 {media_type} 缺少签名 URL。")
        entry = {"type": media_type, "url": url}
        if item.get("reference_voice"):
            entry["reference_voice"] = str(item["reference_voice"])
            voice_count += 1
        media.append(entry)
        counts[media_type] = counts.get(media_type, 0) + 1
    if len(media) > profile.max_media:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 最多支持 {profile.max_media} 份媒资。")
    if counts.get("first_frame", 0) > 1 or counts.get("last_frame", 0) > 1:
        raise CloudVideoError("百炼首帧和尾帧各只能提供一份。")
    if counts.get("reference_image", 0) > profile.max_reference_images:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 最多支持 {profile.max_reference_images} 张参考图片。")
    if counts.get("reference_video", 0) > profile.max_reference_videos:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 最多支持 {profile.max_reference_videos} 个参考视频。")
    if counts.get("reference_audio", 0) > profile.max_reference_audios:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 最多支持 {profile.max_reference_audios} 个参考音频。")
    if voice_count > profile.max_reference_voice:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 最多支持 {profile.max_reference_voice} 个参考音色。")
    media_types = {item["type"] for item in media}
    if profile.family == "wan-2.7" and profile.task == "i2v":
        # The new I2V protocol only accepts the documented combinations;
        # first_clip is an alternative continuation input, not a fourth
        # media item that can be mixed with first/last frames or audio.
        valid_combinations = {
            frozenset({"first_frame"}),
            frozenset({"first_frame", "driving_audio"}),
            frozenset({"first_frame", "last_frame"}),
            frozenset({"first_frame", "last_frame", "driving_audio"}),
            frozenset({"first_clip"}),
            frozenset({"first_clip", "last_frame"}),
        }
        if frozenset(media_types) not in valid_combinations or len(media_types) != len(media):
            raise CloudVideoError("万相 2.7 图生视频的媒资组合不受支持。")
    elif profile.family == "wan-2.7" and profile.task == "r2v":
        # A R2V request needs at least one reference image/video; first_frame
        # alone is only a starting frame and is not a reference subject.
        if not ("reference_image" in media_types or "reference_video" in media_types):
            raise CloudVideoError("万相 2.7 参考生视频至少需要一张参考图或一个参考视频。")
    if profile.task in {"i2v", "r2v"} and not media:
        raise CloudVideoError(f"百炼模型 {profile.model_id} 需要参考媒资。")
    return media


def _dashscope_audio_url(request: CloudVideoSubmitRequest) -> str | None:
    explicit = str(request.options.get(DASHSCOPE_AUDIO_URL_OPTION) or "").strip()
    if explicit:
        return explicit
    if not request.audio_references:
        return None
    if len(request.audio_references) > 1:
        raise CloudVideoError("万相 2.7 文生视频最多支持一个参考音频。")
    return _remote_required(request.audio_references[0], request)


def _has_reference_video(request: CloudVideoSubmitRequest) -> bool:
    if request.video_references:
        return True
    raw = request.options.get(DASHSCOPE_MEDIA_URLS_OPTION)
    return isinstance(raw, (list, tuple)) and any(
        isinstance(item, dict) and item.get("type") in {"reference_video", "first_clip", "video"}
        for item in raw
    )


def _reject_local_media(request: CloudVideoSubmitRequest, label: str) -> None:
    if request.first_frame or request.last_frame or request.references or request.audio_references or request.video_references:
        raise CloudVideoError(f"{label}不支持当前请求中的参考素材。")


def _image_or_remote(
    path: Path,
    request: CloudVideoSubmitRequest,
    *,
    min_side: int = 240,
    max_side: int | None = 8000,
    max_ratio: float | None = 8.0,
) -> str:
    if request.media_url is not None:
        _validate_image_file(path, min_side=min_side, max_side=max_side, max_ratio=max_ratio)
        return _remote_required(path, request)
    return _image_data_uri(path, min_side=min_side, max_side=max_side, max_ratio=max_ratio)


def _remote_required(path: Path, request: CloudVideoSubmitRequest) -> str:
    if request.media_url is None:
        raise CloudVideoError(f"百炼需要公网媒资 URL，请由服务层为 {Path(path).name} 提供 media_url。")
    try:
        url = str(request.media_url(Path(path)) or "").strip()
    except Exception as error:  # callback belongs to the service layer
        raise CloudVideoError(f"百炼媒资上传失败：{Path(path).name}") from error
    if not url:
        raise CloudVideoError(f"百炼媒资未返回公网 URL：{Path(path).name}")
    return url


def _validate_image_file(
    path: Path,
    *,
    min_side: int,
    max_side: int | None,
    max_ratio: float | None,
) -> None:
    path = Path(path)
    try:
        if path.stat().st_size > _MAX_IMAGE_BYTES:
            raise CloudVideoError(f"百炼视频参考图必须小于或等于 20 MB：{path.name}")
        with Image.open(path) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise CloudVideoError(f"百炼视频参考图仅支持 JPEG、PNG 或 WEBP：{path.name}")
            short, long = sorted(source.size)
            if short < min_side or (max_side is not None and long > max_side):
                raise CloudVideoError(
                    f"百炼视频参考图短边至少为 {min_side} 像素"
                    + (f"、长边最多为 {max_side} 像素" if max_side is not None else "")
                    + f"：{path.name}"
                )
            if max_ratio is not None and long > max_ratio * short:
                raise CloudVideoError(f"百炼视频参考图长短边之比最多 {max_ratio}:1：{path.name}")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise CloudVideoError(f"无法读取百炼视频参考图：{path.name}") from error


def _image_data_uri(
    path: Path,
    *,
    min_side: int = 240,
    max_side: int | None = 8000,
    max_ratio: float | None = 8.0,
) -> str:
    path = Path(path)
    try:
        if path.stat().st_size > _MAX_IMAGE_BYTES:
            raise CloudVideoError(f"百炼视频参考图必须小于或等于 20 MB：{path.name}")
        with Image.open(path) as source:
            short, long = sorted(source.size)
            if short < min_side or (max_side is not None and long > max_side):
                raise CloudVideoError(
                    f"百炼视频参考图短边至少为 {min_side} 像素"
                    + (f"、长边最多为 {max_side} 像素" if max_side is not None else "")
                    + f"：{path.name}"
                )
            if max_ratio is not None and long > max_ratio * short:
                raise CloudVideoError(f"百炼视频参考图长短边之比最多 {max_ratio}:1：{path.name}")
            oriented = ImageOps.exif_transpose(source)
            if "A" in oriented.getbands() or "transparency" in oriented.info:
                rgba = oriented.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = oriented.convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=95)
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise CloudVideoError(f"无法读取百炼视频参考图：{path.name}") from error
    if buffer.tell() > _MAX_IMAGE_BYTES:
        raise CloudVideoError(f"百炼视频参考图编码后超过 20 MB：{path.name}")
    return f"data:image/jpeg;base64,{base64.b64encode(buffer.getbuffer()).decode('ascii')}"
