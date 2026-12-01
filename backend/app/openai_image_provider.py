"""OpenAI 官方生图供应商：配置、模型目录与管理端操作。"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from .grs_provider import CredentialManager
from .models import JobMode
from .openai_image_catalog import (
    OPENAI_DEFAULT_BASE_URL, PROFILE_LABELS, catalog_record, is_image_model_id,
    platform_entry, profile_description, validate_provider_model,
)
from .openai_image_client import OpenAIImageClient, OpenAIImageError
from .storage import JobStore, now
from .workflow_registry import image_workflow_from_openai_catalog, mode_key


class OpenAIImageProviderService:
    def __init__(self, store: JobStore, credential_key: str | None) -> None:
        self.store = store
        self.credentials = CredentialManager(credential_key)

    def api_key(self) -> str | None:
        return self.credentials.decrypt(self.store.get_openai_image_settings().get("api_key_encrypted"))

    def reveal_secret(self, field: str) -> str | None:
        if field != "api_key":
            raise ValueError("OpenAI 生图供应商只支持复制 API Key")
        return self.api_key()

    def availability(self, mode: JobMode | str | None = None) -> tuple[bool, str | None]:
        config = self.store.get_openai_image_settings()
        if not config["enabled"]:
            return False, "OpenAI 官方生图尚未启用，请在管理设置的「AI 供应商 → OpenAI 生图」中开启。"
        if not self.credentials.ready:
            return False, self.credentials.error
        if not self.api_key():
            return False, "OpenAI API Key 未配置或无法使用当前主密钥解密。"
        if mode is not None:
            entry = self.store.get_openai_image_model(mode_key(mode))
            if entry is None or not entry["enabled"]:
                return False, "该 OpenAI 生图模型已被管理员停用或不存在。"
        return True, None

    def enabled_image_workflows(self):
        # 供应商默认关闭：未启用时不向创作页投放空工作流，避免出现整排不可用模型。
        if not self.store.get_openai_image_settings()["enabled"]:
            return []
        models = [item for item in self.store.list_openai_image_models() if item["enabled"]]
        models.sort(key=lambda item: (item["sort_order"], item["display_name"]))
        return [image_workflow_from_openai_catalog(item) for item in models]

    def catalog_payload(self) -> dict[str, Any]:
        return {
            "models": self.store.list_openai_image_models(),
            "profiles": [{"value": key, "label": label} for key, label in PROFILE_LABELS.items()],
        }

    def public_config(self) -> dict[str, Any]:
        config = self.store.get_openai_image_settings()
        api_key = self.api_key()
        available, reason = self.availability()
        masked = None
        if api_key:
            masked = (
                f"{api_key[:3]}{'*' * max(5, min(16, len(api_key) - 5))}{api_key[-2:]}"
                if len(api_key) > 5 else "*****"
            )
        return {
            "enabled": config["enabled"],
            "base_url": config["base_url"],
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
        values = {key: value for key, value in payload.items() if key not in {"api_key"}}
        values["base_url"] = self._validate_base_url(str(values.get("base_url") or OPENAI_DEFAULT_BASE_URL))
        api_key = payload.get("api_key")
        if api_key is not None and api_key.strip():
            values["api_key_encrypted"] = self.credentials.encrypt(api_key.strip())
        self.store.update_openai_image_settings(**values)
        return self.public_config()

    @staticmethod
    def _validate_base_url(base_url: str) -> str:
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("OpenAI Base URL 必须是无内嵌凭证的 HTTPS 地址（如 https://api.openai.com/v1）")
        return base_url.rstrip("/")

    def client(self, *, base_url: str | None = None, api_key: str | None = None) -> OpenAIImageClient:
        config = self.store.get_openai_image_settings()
        effective_key = api_key.strip() if api_key and api_key.strip() else self.api_key()
        if not effective_key:
            if not self.credentials.ready:
                raise OpenAIImageError(self.credentials.error or "凭证主密钥不可用")
            raise OpenAIImageError("尚未保存 OpenAI API Key，请输入 API Key 后测试或保存配置")
        effective_url = self._validate_base_url(
            (base_url or config["base_url"] or OPENAI_DEFAULT_BASE_URL).strip()
        )
        return OpenAIImageClient(effective_url, effective_key)

    def test_connection(self, *, base_url: str | None = None, api_key: str | None = None) -> dict[str, Any]:
        timestamp = now()
        try:
            models = self.client(base_url=base_url, api_key=api_key).list_models()
            message = f"连接成功，模型目录 {len(models)} 个"
            self.store.update_openai_image_settings(
                last_test_status="success", last_test_message=message, last_test_at=timestamp,
            )
        except Exception as error:
            self.store.update_openai_image_settings(
                last_test_status="failed", last_test_message=str(error), last_test_at=timestamp,
            )
            raise
        return self.public_config()

    def fetch_platform_models(
        self, *, base_url: str | None = None, api_key: str | None = None,
    ) -> dict[str, Any]:
        client = self.client(base_url=base_url, api_key=api_key)
        remote = client.list_models()
        catalog = {item["provider_model"]: item for item in self.store.list_openai_image_models()}
        listed: set[str] = set()
        models: list[dict[str, Any]] = []
        for provider_model in remote:
            if not is_image_model_id(provider_model) or provider_model in listed:
                continue
            listed.add(provider_model)
            row = catalog.get(provider_model)
            entry = platform_entry(provider_model, row)
            models.append({
                **entry,
                "in_catalog": row is not None,
                "enabled": bool(row["enabled"]) if row else False,
                "is_default": bool(row["is_default"]) if row else False,
            })
        models.sort(key=lambda item: (not item["in_catalog"], item["provider_model"]))
        off_platform = [
            {
                "workflow_id": row["workflow_id"], "provider_model": row["provider_model"],
                "display_name": row["display_name"], "profile": row["profile"],
                "enabled": row["enabled"], "builtin": row["builtin"],
            }
            for row in catalog.values() if row["provider_model"] not in listed
        ]
        message = None
        if not models:
            message = "OpenAI /v1/models 没有返回可识别的生图模型（gpt-image 或 dall-e 家族）。"
        return {
            "models": models, "off_platform": off_platform,
            "total": len(remote), "fetched_at": now(), "message": message,
        }

    def import_platform_models(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        created: list[str] = []
        skipped: list[str] = []
        for item in items:
            provider_model = validate_provider_model(item["provider_model"])
            profile = item.get("profile") or platform_entry(provider_model)["profile"]
            if profile not in PROFILE_LABELS:
                raise ValueError(f"未知 OpenAI 生图能力档: {profile}")
            display_name = str(item.get("display_name") or provider_model).strip()[:80]
            try:
                saved = self.store.add_openai_image_model(catalog_record({
                    "provider_model": provider_model,
                    "display_name": display_name,
                    "profile": profile,
                    "description": str(item.get("description") or "").strip() or profile_description(profile),
                    "enabled": bool(item.get("enabled", True)),
                }))
            except ValueError as error:
                if "已存在" in str(error):
                    skipped.append(provider_model)
                    continue
                raise ValueError(f"{provider_model}: {error}") from error
            created.append(saved["workflow_id"])
        if not created and not skipped:
            raise ValueError("没有可导入的模型")
        return {"created": created, "skipped": skipped, **self.catalog_payload()}
