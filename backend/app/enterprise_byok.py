"""企业级 BYOK（自带 API Key）服务。

存储与解析职责：
- ``enterprise_byok_settings`` 表按（企业, 渠道）保存企业自有凭据，渠道 = llm / video。
- ``active_for_user`` 是计费侧的判定入口：企业开启且 Key 齐备 → 该渠道调用改走
  企业 Key 且不扣积分；否则一律回退平台 Key（现状行为）。
- 执行链（worker）用 ``config_for_enterprise`` 按提交时快照的
  ``billing_enterprise_id`` 解析，成员后续换企业不影响已受理任务的 Key 口径。

安全边界：
- 明文 Key 只在本模块内存中出现，对外一律掩码回显；
- 不接入 provider_secret.reveal_secret 的明文复制出口（企业 Key 平台不提供复制）；
- 保存/测试由管理路由写审计日志，本模块不做审计。
"""

from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import urlparse

from .grs_provider import CredentialManager
from .storage import JobStore

BYOK_CHANNELS: tuple[str, ...] = ("llm", "video")
BYOK_CHANNEL_LABELS: dict[str, str] = {"llm": "大模型 (LLM)", "video": "云端视频"}
BYOK_BILLING_CHANNEL = "byok"

# 保存/读取的短暂缓存：LLM 调用链路每次请求都会问一次 active_for_user，
# 配置变更频率极低，缓存 10 秒足够消除热点查询。
_CACHE_TTL_SECONDS = 10.0


def _mask_key(api_key: str | None) -> str | None:
    if not api_key:
        return None
    if len(api_key) > 5:
        return f"{api_key[:3]}{'*' * max(5, min(16, len(api_key) - 5))}{api_key[-2:]}"
    return "*****"


def validate_base_url(base_url: str | None) -> str | None:
    cleaned = str(base_url or "").strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("自定义端点必须是有效的 http(s) 地址")
    return cleaned


class EnterpriseByokService:
    def __init__(self, store: JobStore, credential_key: str | None) -> None:
        self.store = store
        self.credentials = CredentialManager(credential_key)
        self._cache: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
        self._cache_lock = threading.Lock()

    # ------------------------------------------------------------------
    # 配置读写
    # ------------------------------------------------------------------

    def config_for_enterprise(self, enterprise_id: str, channel: str) -> dict[str, Any] | None:
        """解密后的单渠道配置（enabled 任意）；未配置返回 None。带短缓存。"""
        if channel not in BYOK_CHANNELS:
            raise ValueError(f"未知的 BYOK 渠道：{channel or '(空)'}")
        cache_key = (str(enterprise_id or ""), channel)
        with self._cache_lock:
            cached = self._cache.get(cache_key)
            if cached and (now_ts() - cached[0]) < _CACHE_TTL_SECONDS:
                return cached[1]
        row = self.store.get_enterprise_byok_settings(cache_key[0]).get(channel)
        config: dict[str, Any] | None = None
        if row:
            decrypted = self.credentials.decrypt(row.get("api_key_encrypted"))
            config = {
                "enterprise_id": cache_key[0],
                "channel": channel,
                "enabled": bool(row.get("enabled")),
                "base_url": str(row.get("base_url") or "").strip() or None,
                "model": str(row.get("model") or "").strip() or None,
                "api_key": decrypted,
                "has_api_key": bool(row.get("api_key_encrypted")),
                "api_key_masked": _mask_key(decrypted),
                "credential_ready": self.credentials.ready,
                "last_test_status": row.get("last_test_status"),
                "last_test_message": row.get("last_test_message"),
                "last_test_at": row.get("last_test_at"),
                "updated_at": row.get("updated_at"),
            }
        with self._cache_lock:
            self._cache[cache_key] = (now_ts(), config)
        return config

    def invalidate_cache(self, enterprise_id: str | None = None) -> None:
        with self._cache_lock:
            if enterprise_id is None:
                self._cache.clear()
            else:
                self._cache.pop((str(enterprise_id), "llm"), None)
                self._cache.pop((str(enterprise_id), "video"), None)

    def save_channel(
        self, enterprise_id: str, channel: str, *, enabled: bool,
        base_url: str | None = None, model: str | None = None, api_key: str | None = "__keep__",
    ) -> dict[str, Any]:
        """保存单渠道配置；api_key="__keep__" 保留旧值，None/空串清空，其余视为新明文。"""
        if channel not in BYOK_CHANNELS:
            raise ValueError(f"未知的 BYOK 渠道：{channel or '(空)'}")
        cleaned_url = validate_base_url(base_url)
        cleaned_model = str(model or "").strip() or None
        if api_key == "__keep__":
            stored = "__keep__"
        else:
            plain = str(api_key or "").strip()
            stored = self.credentials.encrypt(plain) if plain else None
        self.store.set_enterprise_byok_channel(
            enterprise_id, channel, enabled=bool(enabled), base_url=cleaned_url,
            model=cleaned_model, api_key_encrypted=stored,
        )
        self.invalidate_cache(enterprise_id)
        config = self.config_for_enterprise(enterprise_id, channel) or {}
        return self._public_channel(config)

    def set_test_result(self, enterprise_id: str, channel: str, *, ok: bool, message: str | None) -> None:
        self.store.set_enterprise_byok_test_result(
            enterprise_id, channel, status="ok" if ok else "failed", message=message,
        )
        self.invalidate_cache(enterprise_id)

    # ------------------------------------------------------------------
    # 解析与判定
    # ------------------------------------------------------------------

    def enterprise_id_for_user(self, user_id: str | None) -> str | None:
        if not user_id:
            return None
        return self.store.get_user_enterprise_id(str(user_id))

    def active_config_for_enterprise(self, enterprise_id: str | None, channel: str) -> dict[str, Any] | None:
        """BYOK 生效配置：开启 + Key 齐备 + 主密钥可用 + 企业状态 active；否则 None。"""
        config = self.config_for_enterprise(str(enterprise_id or ""), channel)
        if config is None or not config["enabled"] or not config["api_key"]:
            return None
        if not self.credentials.ready:
            return None
        enterprise = self.store.get_enterprise(str(enterprise_id or ""))
        if not enterprise or str(enterprise.get("status") or "active") != "active":
            return None
        return config

    def active_for_user(self, user_id: str | None, channel: str) -> dict[str, Any] | None:
        return self.active_config_for_enterprise(self.enterprise_id_for_user(user_id), channel)

    def is_active_for_user(self, user_id: str | None, channel: str) -> bool:
        return self.active_for_user(user_id, channel) is not None

    def require_active_for_enterprise(self, enterprise_id: str | None, channel: str) -> dict[str, Any]:
        """执行链口径：提交时已标记 BYOK 的任务必须能解析到企业 Key，否则明确失败。"""
        config = self.active_config_for_enterprise(enterprise_id, channel)
        if config is None:
            raise ValueError("企业自有 Key 已失效或未配置，请联系企业管理员重新配置后再试。")
        return config

    def billing_snapshot(self, user_id: str | None, channel: str) -> tuple[str, str] | None:
        """提交侧口径：BYOK 生效返回 ("byok", enterprise_id)，否则 None（走平台计费）。"""
        config = self.active_for_user(user_id, channel)
        if config is None:
            return None
        return BYOK_BILLING_CHANNEL, str(config["enterprise_id"])

    def resolve_test_inputs(
        self, enterprise_id: str, channel: str, *, submitted_api_key: str | None = None,
        submitted_base_url: str | None = None, submitted_model: str | None = None,
    ) -> dict[str, Any]:
        """连通测试入参：提交值优先，否则用已保存的企业配置。"""
        config = self.config_for_enterprise(enterprise_id, channel) or {}
        return {
            "base_url": str(submitted_base_url or "").strip() or config.get("base_url"),
            "api_key": str(submitted_api_key or "").strip() or config.get("api_key"),
            "model": str(submitted_model or "").strip() or config.get("model"),
        }

    # ------------------------------------------------------------------
    # 对外（掩码）
    # ------------------------------------------------------------------

    def public_settings(self, enterprise_id: str) -> dict[str, Any]:
        channels: dict[str, Any] = {}
        for channel in BYOK_CHANNELS:
            config = self.config_for_enterprise(enterprise_id, channel)
            channels[channel] = self._public_channel(config) if config else None
        return {"channels": channels, "channel_labels": BYOK_CHANNEL_LABELS}

    @staticmethod
    def _public_channel(config: dict[str, Any]) -> dict[str, Any]:
        return {
            "channel": config.get("channel"),
            "enabled": bool(config.get("enabled")),
            "base_url": config.get("base_url"),
            "model": config.get("model"),
            "has_api_key": bool(config.get("api_key")),
            "api_key_masked": config.get("api_key_masked"),
            "credential_ready": config.get("credential_ready"),
            "last_test_status": config.get("last_test_status"),
            "last_test_message": config.get("last_test_message"),
            "last_test_at": config.get("last_test_at"),
            "updated_at": config.get("updated_at"),
        }


def now_ts() -> float:
    """单调时间戳，仅用于本地缓存过期判断（与 storage.now 的墙上时间无关）。"""
    return time.monotonic()


# ------------------------------------------------------------------
# 全局装配点（与 set_catalog_lookup / install_provider_limits 同一惯用法）：
# main.py lifespan 安装一次，跨模块（llm_provider / credit_service / worker /
# director_jobs）通过 default_service() 取用，测试可 install_default_service(None) 复位。
# ------------------------------------------------------------------

_default_service: "EnterpriseByokService | None" = None


def install_default_service(service: "EnterpriseByokService | None") -> "EnterpriseByokService | None":
    global _default_service
    _default_service = service
    return service


def default_service() -> "EnterpriseByokService | None":
    return _default_service
