"""阿里云百炼视频模型的协议与能力快照。

该模块只保存服务端已经核实过的模型能力，不负责调用百炼接口，也不负责
决定工作台里显示哪些工作流。模型目录接口可以在上层动态刷新，提交适配器
则通过 :func:`get_dashscope_profile` 对已支持的模型做严格能力校验。

价格是华北 2（北京）官方原价，单位为元/成片秒。地域和促销价格由计费层
单独处理，避免把一个地域的价格误用于另一个地域。
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


# 请求 options 中由资源服务填入的远程媒资约定。值是按百炼 ``input.media``
# 顺序排列的对象列表，例如 ``[{"type": "reference_video", "url": "https://..."}]``。
# 每个对象可额外带 ``reference_voice``，用于 Wan 2.7 R2V 的参考音色。
DASHSCOPE_MEDIA_URLS_OPTION = "dashscope_media_urls"
DASHSCOPE_AUDIO_URL_OPTION = "dashscope_audio_url"


@dataclass(frozen=True, slots=True)
class DashScopeVideoProfile:
    """一个可直接映射到百炼新视频协议的不可变能力描述。"""

    model_id: str
    family: str
    task: str
    protocol: str
    display_name: str
    resolutions: tuple[str, ...]
    duration_min: int
    duration_max: int
    duration_default: int
    ratios: tuple[str, ...] | None
    media_types: tuple[str, ...]
    max_media: int
    max_reference_images: int
    max_reference_videos: int
    max_reference_audios: int
    max_reference_voice: int
    max_duration_with_video: int | None
    max_duration_without_video: int | None
    prompt_reference_syntax: str | None
    prompt_required: bool
    supports_negative_prompt: bool
    supports_prompt_extend: bool
    supports_watermark: bool
    supports_seed: bool
    supports_audio_toggle: bool
    bill_input_video_seconds: bool
    prices_cny_per_second: Mapping[str, float]

    @property
    def duration_range(self) -> tuple[int, int]:
        return self.duration_min, self.duration_max

    @property
    def default_resolution(self) -> str:
        return self.resolutions[-1]

    @property
    def price_by_resolution(self) -> Mapping[str, float]:
        """兼容计费层的语义别名，返回只读映射。"""
        return self.prices_cny_per_second

    @property
    def task_modes(self) -> tuple[str, ...]:
        """工作台可从同一 Model ID 派生的创作模式。"""
        if self.model_id in {"wan2.7-i2v", "wan2.7-i2v-2026-04-25"}:
            return ("i2v", "kf2v", "continuation")
        if self.family == "wan-3.0":
            return ("t2v", "i2v", "fl2v", "r2v")
        return (self.task,)


def _prices(**values: float) -> Mapping[str, float]:
    return MappingProxyType(dict(values))


def _profile(
    model_id: str,
    *,
    family: str,
    task: str,
    display_name: str,
    resolutions: tuple[str, ...],
    duration_min: int,
    duration_max: int,
    duration_default: int,
    ratios: tuple[str, ...] | None,
    media_types: tuple[str, ...],
    max_media: int,
    max_reference_images: int = 0,
    max_reference_videos: int = 0,
    max_reference_audios: int = 0,
    max_reference_voice: int = 0,
    max_duration_with_video: int | None = None,
    max_duration_without_video: int | None = None,
    prompt_reference_syntax: str | None = None,
    prompt_required: bool = True,
    supports_negative_prompt: bool = False,
    supports_prompt_extend: bool = True,
    supports_watermark: bool = True,
    supports_seed: bool = True,
    supports_audio_toggle: bool = False,
    bill_input_video_seconds: bool = False,
    prices: Mapping[str, float],
    protocol: str = "video-synthesis-v2",
) -> DashScopeVideoProfile:
    return DashScopeVideoProfile(
        model_id=model_id,
        family=family,
        task=task,
        protocol=protocol,
        display_name=display_name,
        resolutions=resolutions,
        duration_min=duration_min,
        duration_max=duration_max,
        duration_default=duration_default,
        ratios=ratios,
        media_types=media_types,
        max_media=max_media,
        max_reference_images=max_reference_images,
        max_reference_videos=max_reference_videos,
        max_reference_audios=max_reference_audios,
        max_reference_voice=max_reference_voice,
        max_duration_with_video=max_duration_with_video,
        max_duration_without_video=max_duration_without_video,
        prompt_reference_syntax=prompt_reference_syntax,
        prompt_required=prompt_required,
        supports_negative_prompt=supports_negative_prompt,
        supports_prompt_extend=supports_prompt_extend,
        supports_watermark=supports_watermark,
        supports_seed=supports_seed,
        supports_audio_toggle=supports_audio_toggle,
        bill_input_video_seconds=bill_input_video_seconds,
        prices_cny_per_second=prices,
    )


_HH_RESOLUTIONS = ("480P", "720P", "1080P")
_HH_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4", "4:5", "5:4", "9:21", "21:9")
_HH_PRICES = _prices(**{"480P": 0.45, "720P": 0.90, "1080P": 1.20})
_WAN27_RESOLUTIONS = ("720P", "1080P")
_WAN27_RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4")
_WAN27_PRICES = _prices(**{"720P": 0.60, "1080P": 1.00})
_WAN3_RESOLUTIONS = ("480P", "720P", "1080P")
_WAN3_RATIOS = ("16:9", "9:16", "21:9", "4:3", "1:1", "3:4", "adaptive")
_WAN3_PRICES = _prices(**{"480P": 0.30, "720P": 0.60, "1080P": 1.20})
_WAN3_PRIME_PRICES = _prices(**{"480P": 0.45, "720P": 0.90, "1080P": 1.80})


# HappyHorse 1.1. The Beijing API reference documents 3–15 seconds, and R2V
# accepts at most nine reference images.
HAPPYHORSE_11_T2V = _profile(
    "happyhorse-1.1-t2v", family="happyhorse-1.1", task="t2v",
    display_name="HappyHorse 1.1 文生视频", resolutions=_HH_RESOLUTIONS,
    duration_min=3, duration_max=15, duration_default=5, ratios=_HH_RATIOS,
    media_types=(), max_media=0, supports_audio_toggle=False, prices=_HH_PRICES,
)
HAPPYHORSE_11_I2V = _profile(
    "happyhorse-1.1-i2v", family="happyhorse-1.1", task="i2v",
    display_name="HappyHorse 1.1 图生视频", resolutions=_HH_RESOLUTIONS,
    duration_min=3, duration_max=15, duration_default=5, ratios=None,
    media_types=("first_frame",), max_media=1, max_reference_images=1,
    prompt_required=False, supports_audio_toggle=False, prices=_HH_PRICES,
)
HAPPYHORSE_11_R2V = _profile(
    "happyhorse-1.1-r2v", family="happyhorse-1.1", task="r2v",
    display_name="HappyHorse 1.1 参考生视频", resolutions=_HH_RESOLUTIONS,
    duration_min=3, duration_max=15, duration_default=5, ratios=_HH_RATIOS,
    media_types=("reference_image",), max_media=9, max_reference_images=9,
    prompt_reference_syntax="happyhorse-image-brackets", prices=_HH_PRICES,
)


def _wan27_t2v(model_id: str, display_name: str) -> DashScopeVideoProfile:
    return _profile(
        model_id, family="wan-2.7", task="t2v", display_name=display_name,
        resolutions=_WAN27_RESOLUTIONS, duration_min=2, duration_max=15,
        duration_default=5, ratios=_WAN27_RATIOS, media_types=(),
        # T2V audio is carried by ``input.audio_url`` rather than
        # ``input.media``; keep the media list empty so callers cannot build
        # an invalid ``audio_url`` media object through the generic override.
        max_media=0, max_reference_audios=1, supports_negative_prompt=True, prices=_WAN27_PRICES,
    )


WAN27_T2V = _wan27_t2v("wan2.7-t2v", "万相 2.7 文生视频")
WAN27_T2V_2026_06_12 = _wan27_t2v("wan2.7-t2v-2026-06-12", "万相 2.7 文生视频（2026-06-12 快照）")
WAN27_T2V_2026_04_25 = _wan27_t2v("wan2.7-t2v-2026-04-25", "万相 2.7 文生视频（2026-04-25 快照）")


def _wan27_i2v(model_id: str, display_name: str) -> DashScopeVideoProfile:
    return _profile(
        model_id, family="wan-2.7", task="i2v", display_name=display_name,
        resolutions=_WAN27_RESOLUTIONS, duration_min=2, duration_max=15,
        duration_default=5, ratios=None,
        media_types=("first_frame", "last_frame", "driving_audio", "first_clip"),
        # The new I2V protocol accepts first_frame + last_frame + driving_audio
        # together.  ``first_clip`` is an alternative continuation input, so
        # the adapter still rejects incompatible combinations separately.
        max_media=3, max_reference_images=2, max_reference_audios=1,
        supports_negative_prompt=True,
        prices=_WAN27_PRICES,
    )


WAN27_I2V = _wan27_i2v("wan2.7-i2v", "万相 2.7 图生视频")
WAN27_I2V_2026_04_25 = _wan27_i2v("wan2.7-i2v-2026-04-25", "万相 2.7 图生视频（2026-04-25 快照）")


WAN27_R2V = _profile(
    "wan2.7-r2v", family="wan-2.7", task="r2v", display_name="万相 2.7 参考生视频",
    resolutions=_WAN27_RESOLUTIONS, duration_min=2, duration_max=15,
    duration_default=5, ratios=_WAN27_RATIOS,
    media_types=("first_frame", "reference_image", "reference_video"), max_media=6,
    max_reference_images=5, max_reference_videos=5, max_reference_voice=5,
    max_duration_with_video=10, max_duration_without_video=15,
    prompt_reference_syntax="wan-image-video", supports_negative_prompt=True,
    bill_input_video_seconds=True,
    prices=_WAN27_PRICES,
)
WAN27_R2V_2026_06_12 = _profile(
    "wan2.7-r2v-2026-06-12", family="wan-2.7", task="r2v",
    display_name="万相 2.7 参考生视频（2026-06-12 快照）",
    resolutions=_WAN27_RESOLUTIONS, duration_min=2, duration_max=15,
    duration_default=5, ratios=_WAN27_RATIOS,
    media_types=("first_frame", "reference_image", "reference_video"), max_media=6,
    max_reference_images=5, max_reference_videos=5, max_reference_voice=5,
    max_duration_with_video=10, max_duration_without_video=15,
    prompt_reference_syntax="wan-image-video", supports_negative_prompt=True,
    bill_input_video_seconds=True,
    prices=_WAN27_PRICES,
)


# Keep the already supported Wan 3 profiles in the same registry so callers can
# use one lookup function while preserving the old adapter's payload semantics.
WAN3_VIDEO = _profile(
    "wan3.0-video", family="wan-3.0", task="all", display_name="万相 3.0",
    protocol="video-synthesis-v3", resolutions=_WAN3_RESOLUTIONS,
    duration_min=2, duration_max=30, duration_default=5, ratios=_WAN3_RATIOS,
    media_types=("first_frame", "last_frame", "reference_image", "reference_video", "reference_audio"),
    max_media=10, max_reference_images=10, max_reference_videos=10,
    max_reference_audios=10, supports_audio_toggle=True, prices=_WAN3_PRICES,
    prompt_reference_syntax="wan3-picture",
)
WAN3_VIDEO_PRIME = _profile(
    "wan3.0-video-prime", family="wan-3.0", task="all", display_name="万相 3.0 Prime",
    protocol="video-synthesis-v3", resolutions=_WAN3_RESOLUTIONS,
    duration_min=2, duration_max=30, duration_default=5, ratios=_WAN3_RATIOS,
    media_types=("first_frame", "last_frame", "reference_image", "reference_video", "reference_audio"),
    max_media=10, max_reference_images=10, max_reference_videos=10,
    max_reference_audios=10, supports_audio_toggle=True, prices=_WAN3_PRIME_PRICES,
    prompt_reference_syntax="wan3-picture",
)


# PixVerse models are exposed by Bailian under the provider/model namespace.
# Their request body is handled by ``dashscope_pixverse.py`` but they share the
# same asynchronous task endpoint and polling response as the other profiles.
PIXVERSE_C1_I2V = _profile(
    "pixverse/pixverse-c1-it2v", family="pixverse-c1", task="i2v",
    display_name="PixVerse C1", protocol="pixverse-image-to-video",
    resolutions=("360P", "540P", "720P", "1080P"), duration_min=1,
    duration_max=15, duration_default=5, ratios=None,
    media_types=("image_url",), max_media=1, max_reference_images=1,
    supports_audio_toggle=True, prices=MappingProxyType({}),
)
PIXVERSE_V6_MAX_I2V = _profile(
    "pixverse/pixverse-v6-max-it2v", family="pixverse-v6-max", task="i2v",
    display_name="PixVerse V6 Max", protocol="pixverse-image-to-video",
    resolutions=("360P", "540P", "720P", "1080P"), duration_min=1,
    duration_max=15, duration_default=5, ratios=None,
    media_types=("image_url",), max_media=1, max_reference_images=1,
    supports_audio_toggle=True, prices=MappingProxyType({}),
)
PIXVERSE_V56_I2V = _profile(
    "pixverse/pixverse-v5.6-it2v", family="pixverse-v5.6", task="i2v",
    display_name="PixVerse V5.6", protocol="pixverse-image-to-video",
    resolutions=("360P", "540P", "720P", "1080P"), duration_min=5,
    duration_max=10, duration_default=5, ratios=None,
    media_types=("image_url",), max_media=1, max_reference_images=1,
    supports_audio_toggle=True, prices=MappingProxyType({}),
)


# Stable aliases for registry code that prefers explicit model constants.
DASHSCOPE_HAPPYHORSE_11_T2V_MODEL = HAPPYHORSE_11_T2V.model_id
DASHSCOPE_HAPPYHORSE_11_I2V_MODEL = HAPPYHORSE_11_I2V.model_id
DASHSCOPE_HAPPYHORSE_11_R2V_MODEL = HAPPYHORSE_11_R2V.model_id
DASHSCOPE_WAN27_T2V_MODEL = WAN27_T2V.model_id
DASHSCOPE_WAN27_I2V_MODEL = WAN27_I2V.model_id
DASHSCOPE_WAN27_R2V_MODEL = WAN27_R2V.model_id


DASHSCOPE_VIDEO_PROFILES: Mapping[str, DashScopeVideoProfile] = MappingProxyType({
    profile.model_id: profile
    for profile in (
        HAPPYHORSE_11_T2V,
        HAPPYHORSE_11_I2V,
        HAPPYHORSE_11_R2V,
        WAN27_T2V,
        WAN27_T2V_2026_06_12,
        WAN27_T2V_2026_04_25,
        WAN27_I2V,
        WAN27_I2V_2026_04_25,
        WAN27_R2V,
        WAN27_R2V_2026_06_12,
        WAN3_VIDEO,
        WAN3_VIDEO_PRIME,
        PIXVERSE_C1_I2V,
        PIXVERSE_V6_MAX_I2V,
        PIXVERSE_V56_I2V,
    )
})


def get_dashscope_profile(model_id: str) -> DashScopeVideoProfile:
    """按精确 Model ID 返回 profile，未知模型显式拒绝。"""
    key = str(model_id or "").strip()
    try:
        return DASHSCOPE_VIDEO_PROFILES[key]
    except KeyError as error:
        raise KeyError(f"未支持的百炼视频模型: {model_id}") from error


# Short alias for callers that use the registry terminology.
dashscope_profile = get_dashscope_profile


__all__ = [
    "DASHSCOPE_AUDIO_URL_OPTION",
    "DASHSCOPE_MEDIA_URLS_OPTION",
    "DASHSCOPE_HAPPYHORSE_11_I2V_MODEL",
    "DASHSCOPE_HAPPYHORSE_11_R2V_MODEL",
    "DASHSCOPE_HAPPYHORSE_11_T2V_MODEL",
    "DASHSCOPE_WAN27_I2V_MODEL",
    "DASHSCOPE_WAN27_R2V_MODEL",
    "DASHSCOPE_WAN27_T2V_MODEL",
    "DASHSCOPE_VIDEO_PROFILES",
    "DashScopeVideoProfile",
    "HAPPYHORSE_11_I2V",
    "HAPPYHORSE_11_R2V",
    "HAPPYHORSE_11_T2V",
    "PIXVERSE_C1_I2V",
    "PIXVERSE_V56_I2V",
    "PIXVERSE_V6_MAX_I2V",
    "WAN27_I2V",
    "WAN27_I2V_2026_04_25",
    "WAN27_R2V",
    "WAN27_R2V_2026_06_12",
    "WAN27_T2V",
    "WAN27_T2V_2026_04_25",
    "WAN27_T2V_2026_06_12",
    "WAN3_VIDEO",
    "WAN3_VIDEO_PRIME",
    "dashscope_profile",
    "get_dashscope_profile",
]
