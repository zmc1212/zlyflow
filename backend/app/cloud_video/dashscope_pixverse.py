"""PixVerse 首帧生视频请求（阿里云百炼北京）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from .base import CloudVideoError, CloudVideoSubmitRequest

PIXVERSE_C1_I2V = "pixverse/pixverse-c1-it2v"
PIXVERSE_V6_MAX_I2V = "pixverse/pixverse-v6-max-it2v"
PIXVERSE_V56_I2V = "pixverse/pixverse-v5.6-it2v"
PIXVERSE_I2V_MODELS = (PIXVERSE_C1_I2V, PIXVERSE_V6_MAX_I2V, PIXVERSE_V56_I2V)
PIXVERSE_RESOLUTIONS = ("360p", "540p", "720p", "1080p")


def build_pixverse_request(request: CloudVideoSubmitRequest) -> dict[str, Any]:
    if request.first_frame is None or request.last_frame is not None or (
        request.references or request.audio_references or request.video_references
    ):
        raise CloudVideoError("百炼 PixVerse 图生视频需要 1 张首帧图片。")
    if request.media_url is None:
        raise CloudVideoError("百炼 PixVerse 需要公网可访问的首帧，请配置七牛云存储。")
    prompt = request.prompt.strip()
    max_prompt_length = 2048 if request.model == PIXVERSE_V56_I2V else 5000
    if len(prompt) > max_prompt_length:
        raise CloudVideoError(f"百炼 PixVerse 提示词最长为 {max_prompt_length} 字符。")
    options = request.options
    resolution = str(options["resolution"]).lower()
    duration = int(options["duration"])
    if resolution not in PIXVERSE_RESOLUTIONS:
        raise CloudVideoError("请选择 PixVerse 支持的分辨率。")
    if request.model == PIXVERSE_V56_I2V:
        durations = (5, 8) if resolution == "1080p" else (5, 8, 10)
        if duration not in durations:
            raise CloudVideoError(f"PixVerse V5.6 {resolution} 支持 {', '.join(map(str, durations))} 秒。")
    elif not 1 <= duration <= 15:
        raise CloudVideoError("PixVerse C1 和 V6 Max 支持 1–15 秒。")
    first_frame = Path(request.first_frame)
    _validate_pixverse_image(first_frame)
    parameters = {
        "resolution": resolution.upper(),
        "duration": duration,
        "audio": options["generate_audio"],
        "seed": options["seed"],
    }
    return {
        "model": request.model,
        "input": {
            "prompt": prompt,
            "media": [{"type": "image_url", "url": request.media_url(first_frame)}],
        },
        "parameters": parameters,
    }


def _validate_pixverse_image(path: Path) -> None:
    try:
        if path.stat().st_size > 20 * 1024 * 1024:
            raise CloudVideoError("百炼 PixVerse 首帧图片最大为 20 MB。")
        with Image.open(path) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise CloudVideoError("百炼 PixVerse 首帧支持 JPG、PNG 或 WebP 图片。")
            if max(image.size) > 10000:
                raise CloudVideoError("百炼 PixVerse 首帧单边最多为 10000 像素。")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise CloudVideoError("无法读取百炼 PixVerse 的首帧图片。") from error
