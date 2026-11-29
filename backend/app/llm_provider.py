from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

from .credentials import CredentialManager
from .llm_client import OpenAICompatibleClient, LlmError, normalize_api_key
from .storage import JobStore

DEFAULT_MODELSCOPE_BASE_URL = "https://api-inference.modelscope.cn/v1"
DEFAULT_MODELSCOPE_MODEL = "deepseek-ai/DeepSeek-V4-Flash-0731"
DEFAULT_ASR_MODEL = "XingChenAGI/XingChenASR-V3.2-Ultra"
ASR_MODEL_ENV = "ZLY_AI_VIDEO_STUDIO_ASR_MODEL"
ASR_TIMEOUT_SECONDS = 300.0


def is_local_base_url(base_url: str) -> bool:
    parsed = urlparse(base_url)
    hostname = (parsed.hostname or "").lower()
    return hostname in {"127.0.0.1", "localhost", "0.0.0.0", "::1"}


class LlmProviderService:
    def __init__(self, store: JobStore, credential_key: str | None) -> None:
        self.store = store
        self.credentials = CredentialManager(credential_key)

    def api_key(self) -> str | None:
        decrypted = self.credentials.decrypt(self.store.get_llm_settings().get("api_key_encrypted"))
        if not decrypted:
            config = self.store.get_llm_settings()
            if is_local_base_url(config.get("base_url", "")):
                return "ollama"  # 本地服务默认虚拟 key
        return decrypted

    def availability(self) -> tuple[bool, str | None]:
        config = self.store.get_llm_settings()
        if not config["enabled"]:
            return False, "大模型服务尚未启用，请联系超级管理员配置。"
        if not is_local_base_url(config.get("base_url", "")) and not self.credentials.ready:
            return False, self.credentials.error or "凭证主密钥不可用"
        if not self.api_key():
            return False, "大模型 API Key / Token 未配置或无法解密。"
        if not config.get("model"):
            return False, "未配置大模型名称 (Model Name)。"
        return True, None

    def public_config(self) -> dict[str, Any]:
        config = self.store.get_llm_settings()
        api_key = self.api_key()
        available, reason = self.availability()
        masked = None
        if api_key:
            masked = (
                f"{api_key[:3]}{'*' * max(5, min(16, len(api_key) - 5))}{api_key[-2:]}"
                if len(api_key) > 5
                else "*****"
            )
        return {
            "enabled": config["enabled"],
            "base_url": config["base_url"],
            "model": config["model"],
            "api_key_masked": masked,
            "has_api_key": bool(config.get("api_key_encrypted")),
            "credential_ready": self.credentials.ready,
            "last_test_status": config.get("last_test_status"),
            "last_test_message": config.get("last_test_message"),
            "last_test_at": config.get("last_test_at"),
            "available": available,
            "unavailable_reason": reason,
        }

    def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = {key: value for key, value in payload.items() if key != "api_key"}
        base_url_str = str(values.get("base_url", "")).strip()
        if not base_url_str:
            base_url_str = DEFAULT_MODELSCOPE_BASE_URL
        parsed = urlparse(base_url_str)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("Base URL 必须是有效的 HTTP 或 HTTPS 地址")
        values["base_url"] = base_url_str.rstrip("/")

        model_name = str(values.get("model", "")).strip()
        if not model_name:
            model_name = DEFAULT_MODELSCOPE_MODEL
        values["model"] = model_name

        api_key = normalize_api_key(payload.get("api_key"))
        previous = self.store.get_llm_settings()
        changed_endpoint = values["base_url"] != str(previous.get("base_url") or "").rstrip("/")
        if changed_endpoint or values["model"] != previous.get("model") or (api_key and api_key != self.api_key()):
            values.update(last_test_status=None, last_test_message=None, last_test_at=None)
        if changed_endpoint and not api_key:
            if previous.get("api_key_encrypted") and not is_local_base_url(values["base_url"]):
                raise ValueError("切换服务地址后请填写对应的 API Key；已保存凭据仅用于原地址。")
            values["api_key_encrypted"] = None
        if api_key:
            if not self.credentials.ready:
                raise ValueError(self.credentials.error or "凭证主密钥不可用")
            values["api_key_encrypted"] = self.credentials.encrypt(api_key)

        self.store.update_llm_settings(**values)
        return self.public_config()

    def transcription_model(self) -> str | None:
        return (os.getenv(ASR_MODEL_ENV) or "").strip() or DEFAULT_ASR_MODEL

    def transcription_availability(self) -> tuple[bool, str | None]:
        """Audio transcription reuses the LLM endpoint and credential; no separate provider table."""
        config = self.store.get_llm_settings()
        if not config["enabled"]:
            return False, "大模型服务尚未启用，请联系超级管理员配置。"
        if not is_local_base_url(config.get("base_url", "")) and not self.credentials.ready:
            return False, self.credentials.error or "凭证主密钥不可用"
        if not self.api_key():
            return False, "大模型 API Key / Token 未配置或无法解密。"
        if not self.transcription_model():
            return False, "未配置语音转写模型。"
        return True, None

    def transcribe_audio(self, audio_path: Any, *, timeout: float = ASR_TIMEOUT_SECONDS) -> dict[str, Any]:
        available, reason = self.transcription_availability()
        if not available:
            raise LlmError(reason or "语音转写服务不可用")
        config = self.store.get_llm_settings()
        client = OpenAICompatibleClient(base_url=config["base_url"], api_key=self.api_key())
        return client.transcribe(audio_path=audio_path, model=self.transcription_model(), timeout=timeout)
