"""OpenAI 官方生图供应商的目录与能力档定义。

与 GRS 图片服务并存：GRS 走私有异步网关（/v1/api/generate + 轮询），
本供应商走官方同步接口：无参考图时 `POST {base_url}/images/generations`，
带参考图时 `POST {base_url}/images/edits`（multipart）。能力档只覆盖官方
模型真实支持的尺寸、画质、单次张数与参考图上限。
"""

from __future__ import annotations

import re
from typing import Any

OPENAI_WORKFLOW_PREFIX = "openai-image:"
OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"

OPENAI_PROFILE_GPT_IMAGE = "openai_gpt_image"
OPENAI_PROFILE_DALL_E_3 = "openai_dall_e_3"
OPENAI_PROFILE_DALL_E_2 = "openai_dall_e_2"

PROFILE_LABELS: dict[str, str] = {
    OPENAI_PROFILE_GPT_IMAGE: "GPT Image 官方",
    OPENAI_PROFILE_DALL_E_3: "DALL·E 3",
    OPENAI_PROFILE_DALL_E_2: "DALL·E 2",
}

# 官方接口的 size 是固定像素档，不接受比例字符串。
_PROFILE_SIZES: dict[str, list[dict[str, str]]] = {
    OPENAI_PROFILE_GPT_IMAGE: [
        {"value": "auto", "label": "自动"},
        {"value": "1024x1024", "label": "1:1 方形", "ratio": "1:1"},
        {"value": "1536x1024", "label": "3:2 横向", "ratio": "3:2"},
        {"value": "1024x1536", "label": "2:3 竖向", "ratio": "2:3"},
    ],
    OPENAI_PROFILE_DALL_E_3: [
        {"value": "1024x1024", "label": "1:1 方形", "ratio": "1:1"},
        {"value": "1792x1024", "label": "7:4 横向", "ratio": "7:4"},
        {"value": "1024x1792", "label": "4:7 竖向", "ratio": "4:7"},
    ],
    OPENAI_PROFILE_DALL_E_2: [
        {"value": "256x256", "label": "256×256"},
        {"value": "512x512", "label": "512×512"},
        {"value": "1024x1024", "label": "1024×1024 方形"},
    ],
}

_PROFILE_QUALITY: dict[str, dict[str, Any]] = {
    OPENAI_PROFILE_GPT_IMAGE: {"enum": ["auto", "low", "medium", "high"], "default": "auto"},
    OPENAI_PROFILE_DALL_E_3: {"enum": ["standard", "hd"], "default": "standard"},
}

_PROFILE_MAX_COUNT = {
    OPENAI_PROFILE_GPT_IMAGE: 4,
    OPENAI_PROFILE_DALL_E_3: 1,
    OPENAI_PROFILE_DALL_E_2: 10,
}

# 参考图走官方 /images/edits：GPT Image 单次最多 16 张，DALL·E 2 只收 1 张，
# DALL·E 3 没有 edits 接口，仍只支持文本生成。
_PROFILE_MAX_REFERENCES = {
    OPENAI_PROFILE_GPT_IMAGE: 16,
    OPENAI_PROFILE_DALL_E_3: 0,
    OPENAI_PROFILE_DALL_E_2: 1,
}

PROVIDER_MODEL_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def workflow_id_for(provider_model: str) -> str:
    return f"{OPENAI_WORKFLOW_PREFIX}{provider_model}"


def provider_model_from_workflow(workflow_id: str) -> str:
    value = str(workflow_id or "")
    if not value.startswith(OPENAI_WORKFLOW_PREFIX):
        return ""
    return value[len(OPENAI_WORKFLOW_PREFIX):]


def validate_provider_model(value: str) -> str:
    text = str(value or "").strip()
    if not PROVIDER_MODEL_PATTERN.fullmatch(text):
        raise ValueError("模型 ID 只能包含字母、数字、点、下划线和连字符")
    return text


def is_image_model_id(provider_model: str | None) -> bool:
    """OpenAI /v1/models 把对话、向量、语音混在一起，这里只识别官方生图家族。"""
    value = str(provider_model or "").strip().lower()
    if not value:
        return False
    return value.startswith("gpt-image") or value.startswith("dall-e")


def guess_profile(provider_model: str) -> str:
    value = provider_model.strip().lower()
    if value.startswith("dall-e-3"):
        return OPENAI_PROFILE_DALL_E_3
    if value.startswith("dall-e-2"):
        return OPENAI_PROFILE_DALL_E_2
    return OPENAI_PROFILE_GPT_IMAGE


def profile_sizes(profile: str) -> list[dict[str, str]]:
    return [dict(item) for item in _PROFILE_SIZES.get(profile, _PROFILE_SIZES[OPENAI_PROFILE_GPT_IMAGE])]


def profile_quality(profile: str) -> dict[str, Any] | None:
    value = _PROFILE_QUALITY.get(profile)
    return dict(value) if value else None


def profile_max_count(profile: str) -> int:
    return int(_PROFILE_MAX_COUNT.get(profile, 4))


def profile_max_references(profile: str) -> int:
    return int(_PROFILE_MAX_REFERENCES.get(profile, 0))


def profile_description(profile: str) -> str:
    return {
        OPENAI_PROFILE_GPT_IMAGE: "OpenAI 官方图像模型，支持 1024 级尺寸与画质档位；可带最多 16 张参考图改图。",
        OPENAI_PROFILE_DALL_E_3: "OpenAI DALL·E 3，支持标准/高清画质与三种尺寸；仅文本生成，不支持参考图。",
        OPENAI_PROFILE_DALL_E_2: "OpenAI DALL·E 2，支持小尺寸与多张生成；可带 1 张参考图改图。",
    }.get(profile, "OpenAI 官方生图模型。")


def builtin_models() -> list[dict[str, Any]]:
    return [
        {
            "provider_model": "gpt-image-1",
            "display_name": "GPT Image 1（OpenAI 官方）",
            "profile": OPENAI_PROFILE_GPT_IMAGE,
            "description": profile_description(OPENAI_PROFILE_GPT_IMAGE),
            "enabled": True,
            "is_default": True,
            "sort_order": 10,
            "builtin": True,
        },
        {
            "provider_model": "gpt-image-1-mini",
            "display_name": "GPT Image 1 Mini（OpenAI 官方）",
            "profile": OPENAI_PROFILE_GPT_IMAGE,
            "description": profile_description(OPENAI_PROFILE_GPT_IMAGE),
            "enabled": False,
            "is_default": False,
            "sort_order": 20,
            "builtin": True,
        },
        {
            "provider_model": "dall-e-3",
            "display_name": "DALL·E 3（OpenAI 官方）",
            "profile": OPENAI_PROFILE_DALL_E_3,
            "description": profile_description(OPENAI_PROFILE_DALL_E_3),
            "enabled": False,
            "is_default": False,
            "sort_order": 30,
            "builtin": True,
        },
        {
            "provider_model": "dall-e-2",
            "display_name": "DALL·E 2（OpenAI 官方）",
            "profile": OPENAI_PROFILE_DALL_E_2,
            "description": profile_description(OPENAI_PROFILE_DALL_E_2),
            "enabled": False,
            "is_default": False,
            "sort_order": 40,
            "builtin": True,
        },
    ]


def catalog_record(
    spec: dict[str, Any], *, enabled: bool | None = None, builtin: bool = False,
) -> dict[str, Any]:
    provider_model = validate_provider_model(spec["provider_model"])
    profile = spec.get("profile") or guess_profile(provider_model)
    if profile not in PROFILE_LABELS:
        raise ValueError(f"未知 OpenAI 生图能力档: {profile}")
    return {
        "workflow_id": workflow_id_for(provider_model),
        "provider_model": provider_model,
        "display_name": str(spec.get("display_name") or provider_model).strip()[:80],
        "description": str(spec.get("description") or profile_description(profile)),
        "profile": profile,
        "enabled": bool(spec.get("enabled", False)) if enabled is None else enabled,
        "sort_order": int(spec.get("sort_order", 100)),
        "is_default": bool(spec.get("is_default", False)),
        "builtin": builtin,
    }


def platform_entry(provider_model: str, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """把上游模型 ID 转成目录条目；已存在的行保留管理员配置。"""
    value = validate_provider_model(provider_model)
    profile = (existing or {}).get("profile") or guess_profile(value)
    record = catalog_record(
        {
            "provider_model": value,
            "display_name": (existing or {}).get("display_name") or value,
            "profile": profile,
            "description": (existing or {}).get("description") or profile_description(profile),
            "sort_order": (existing or {}).get("sort_order", 300),
        },
        enabled=bool((existing or {}).get("enabled", False)),
        builtin=bool((existing or {}).get("builtin", False)),
    )
    return {**record, "profile_source": "guess" if existing is None else "catalog"}
