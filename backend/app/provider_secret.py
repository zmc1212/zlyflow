"""管理设置「一键复制 Key」的明文出口。

各 provider 的 ``public_config()`` 一律只回显掩码；本模块是服务端唯一把已保存
凭据解密成明文的入口，只允许被超级管理员 + CSRF 鉴权、且每次调用都写审计日志的
那条路由调用，不得被其他模块复用。
"""

from __future__ import annotations

from typing import Any

SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "llm": ("api_key",),
    "vlm": ("api_key",),
    "tts": ("api_key",),
    "grs": ("api_key",),
    "openai_image": ("api_key",),
    "qiniu": ("access_key", "secret_key"),
    "mail": ("password",),
    # 云端视频是一张表承载多家厂商，所以要额外带上 provider_key 才能定位到具体一行。
    "cloud_video": ("api_key", "api_secret"),
}


def reveal_secret(
    app_state: Any, provider: str, field: str, *, provider_key: str | None = None,
) -> str | None:
    if field not in SECRET_FIELDS.get(provider, ()):
        raise ValueError("该服务商不支持复制此凭据字段")
    if provider == "cloud_video":
        from .cloud_video_service import CloudVideoService

        if not str(provider_key or "").strip():
            raise ValueError("请指定要复制的云端视频供应商")
        try:
            return CloudVideoService.instance().reveal_secret(str(provider_key).strip(), field)
        except ValueError:
            raise
        except Exception as error:  # noqa: BLE001 — 供应商未初始化等错误统一转 422
            raise ValueError(str(error) or "云端视频服务尚未初始化") from error
    service = getattr(app_state, f"{provider}_provider", None)
    if service is None:
        raise ValueError("服务商尚未初始化，请重启工作台后端")
    return service.reveal_secret(field)
