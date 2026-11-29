"""云端视频模型共享执行服务。

职责（供 worker 云端视频执行器与剧集工坊共用）：
- 连接配置：读取 ``cloud_video_provider_settings`` 多行表，凭据经 ``CredentialManager``（Fernet）加解密；
- 管理设置：public_config / update / test（回写 last_test_*，响应必含 available/unavailable_reason）；
- 执行：submit（提交→立即返回 remote_task_id）、wait_for_task（轮询 + 临时错误退避 + 超时）、
  download_and_store（下载成片 → 资源存储（七牛）→ 产出 outputs payload）。

线程模型：所有方法为阻塞实现，调用方用 ``asyncio.to_thread`` 包装（与 GrsClient/MusicJobService 一致）。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from .cloud_video.base import (
    CLOUD_VIDEO_MAX_VIDEO_BYTES,
    CloudTaskSnapshot,
    CloudVideoAdapter,
    CloudVideoConnectionError,
    CloudVideoError,
    CloudVideoProviderSpec,
    CloudVideoRemoteTimeout,
    CloudVideoSubmitRequest,
    CloudVideoTemporaryError,
    CloudVideoUncertainSubmitError,
    cloud_video_provider_keys,
    cloud_video_provider_spec,
    normalize_cloud_task_status,
    with_cloud_video_billing_caution,
)
from .cloud_video import build_adapter
from .cloud_video.dashscope import dashscope_video_base_url
from .cloud_video.dashscope_pixverse import PIXVERSE_I2V_MODELS
from .dashscope_video_catalog import DashScopeVideoCatalogService
from .cloud_video.http import CloudVideoHttpClient
from .config import settings
from .grs_provider import CredentialManager
from .provider_video_capacity import (
    ProviderVideoCapacity,
    ProviderVideoTaskConflict,
    VideoSubmitLease,
)
from .provider_limits import ProviderLimitBusy
from .resource_storage import ResourceStorage, resource_object_url

POLL_INTERVAL_SECONDS = 6.0
POLL_MAX_INTERVAL_SECONDS = 30.0
TASK_TIMEOUT_SECONDS = 45 * 60.0
DOWNLOAD_CHUNK_BYTES = 1024 * 1024


class CloudVideoService:
    _instance: "CloudVideoService | None" = None
    _CONFIGURE_LOCK = threading.Lock()

    def __init__(
        self, store, credential_key: str | None, resource_storage: ResourceStorage | None,
        provider_limits: Any | None = None, video_capacity: ProviderVideoCapacity | None = None,
    ) -> None:
        self.store = store
        self.credentials = CredentialManager(credential_key)
        self.resource_storage = resource_storage
        self._archive_slots = threading.BoundedSemaphore(max(1, settings.cloud_video_max_concurrency))
        self.video_capacity = video_capacity or ProviderVideoCapacity(store, provider_limits)
        # The tracker is idempotent.  Calling it here makes the cloud service
        # safe for legacy callers that do not explicitly initialize capacity
        # before the worker starts; main.py can call it again during lifespan.
        self.video_capacity.restore_active()
        self._dashscope_catalog = DashScopeVideoCatalogService(
            store,
            self.credentials,
            connection_resolver=self._resolve_dashscope_catalog_connection,
        )

    def _resolve_dashscope_catalog_connection(
        self, *, base_url: str | None = None, api_key: str | None = None,
        reuse_llm_api_key: bool | None = None,
    ) -> tuple[str, str, str | None]:
        """目录同步复用云端视频的生效地址与密钥解析，不触发任何上游请求。"""
        spec = cloud_video_provider_spec("dashscope")
        settings_row = self.provider_settings("dashscope")
        return self._connection(
            spec,
            settings_row,
            base_url=base_url,
            api_key=api_key,
            reuse_llm_api_key=reuse_llm_api_key,
        )

    # ------------------------------------------------------------------
    # 类级单例（MusicJobService 模式）
    # ------------------------------------------------------------------

    @classmethod
    def configure(
        cls, store, credential_key: str | None, resource_storage: ResourceStorage | None,
        provider_limits: Any | None = None, video_capacity: ProviderVideoCapacity | None = None,
    ) -> "CloudVideoService":
        with cls._CONFIGURE_LOCK:
            cls._instance = cls(
                store, credential_key, resource_storage,
                provider_limits=provider_limits, video_capacity=video_capacity,
            )
        return cls._instance

    @classmethod
    def instance(cls) -> "CloudVideoService":
        if cls._instance is None:
            raise CloudVideoError("云端视频服务尚未初始化")
        return cls._instance

    # ------------------------------------------------------------------
    # 凭据与客户端
    # ------------------------------------------------------------------

    @property
    def credential_ready(self) -> bool:
        return self.credentials.error is None and self.credentials._fernet is not None

    def _decrypt(self, value: str | None) -> str:
        if not value:
            return ""
        decrypted = self.credentials.decrypt(value)
        return decrypted or ""

    def provider_settings(self, provider_key: str) -> dict[str, Any]:
        return self.store.get_cloud_video_settings(provider_key)

    # ------------------------------------------------------------------
    # 供应商视频容量：提交 permit 跨越整个远端任务生命周期；轮询 permit
    # 只覆盖单次查询。所有调用方（JobWorker / 导演台）共用这里的入口。
    # ------------------------------------------------------------------

    def video_limits_enabled(self, provider_key: str, model: str = "") -> bool:
        manager = self.video_capacity.limits
        return manager is not None and manager.enabled(provider_key, "video", model)

    def video_legacy_cap_needed(self, provider_key: str, model: str = "") -> bool:
        """Keep the historical process cap only while shared policy is off."""
        return not self.video_limits_enabled(provider_key, model)

    def video_poll_interval(
        self, provider_key: str, model: str, fallback: float = POLL_INTERVAL_SECONDS,
    ) -> float:
        manager = self.video_capacity.limits
        configured = manager.value(provider_key, "video", model, "poll_interval_seconds") if manager else None
        return float(configured if configured is not None else fallback)

    def acquire_video_submit(
        self, provider_key: str, model: str, *, client_ref: str,
        timeout: float = 0.0, cancel: Callable[[], bool] | None = None,
    ) -> VideoSubmitLease:
        try:
            return self.video_capacity.acquire_submit(
                provider_key, model, client_ref, timeout=timeout, cancel=cancel,
            )
        except ProviderVideoTaskConflict as error:
            raise CloudVideoUncertainSubmitError(
                with_cloud_video_billing_caution(str(error)),
            ) from error

    def restore_video_task(
        self, provider_key: str, model: str, remote_task_id: str, *, client_ref: str | None = None,
    ) -> dict[str, Any] | None:
        if self.video_capacity.limits is None:
            return None
        return self.video_capacity.restore_known(
            provider_key, model, remote_task_id, client_ref=client_ref,
        )

    def recover_video_submission(
        self, provider_key: str, model: str, *, client_ref: str,
    ) -> str | None:
        if self.video_capacity.limits is None:
            return None
        return self.video_capacity.recover_remote_for_ref(provider_key, model, client_ref)

    def release_video_task(
        self, provider_key: str, model: str, remote_task_id: str, *,
        state: str, error: str | None = None,
    ) -> bool:
        return self.video_capacity.finish(
            provider_key, model, remote_task_id, state=state, error=error,
        )

    def defer_video_task(
        self, provider_key: str, model: str, remote_task_id: str, *, error: str | None = None,
    ) -> bool:
        return self.video_capacity.defer_remote(
            provider_key, model, remote_task_id, error=error,
        )

    def abort_video_submit(
        self, lease: VideoSubmitLease, *, error: str | None = None,
    ) -> None:
        # Losing the local claim after admission does not invalidate a remote
        # task another process already persisted.  Never mark a reused lease
        # rejected or release its shared remote-inflight permit here.
        if lease.existing_remote_task_id:
            return
        self.video_capacity.reject_submit(lease, error=error, count_outcome=False)

    def expire_video_trackers(self) -> int:
        return self.video_capacity.expire_stale()

    def shutdown_video_capacity(self) -> None:
        self.video_capacity.shutdown()

    # ------------------------------------------------------------------
    # 百炼视频模型目录（运行时只读本地快照）
    # ------------------------------------------------------------------

    def dashscope_video_catalog(self, *, include_history: bool = False, limit: int = 1000) -> dict[str, Any]:
        return self._dashscope_catalog.catalog(include_history=include_history, limit=limit)

    def dashscope_video_catalog_history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return self._dashscope_catalog.history(limit=limit)

    def sync_dashscope_video_models(
        self, *, base_url: str | None = None, api_key: str | None = None,
        reuse_llm_api_key: bool | None = None,
    ) -> dict[str, Any]:
        return self._dashscope_catalog.sync(
            base_url=base_url,
            api_key=api_key,
            reuse_llm_api_key=reuse_llm_api_key,
        )

    def enabled_dashscope_video_models(self) -> list[str]:
        """运行时可用的已启用百炼模型 ID，不依赖上游现场调用。"""
        return self._dashscope_catalog.enabled_dashscope_video_models()

    def update_dashscope_video_models(
        self,
        items: list[dict[str, Any]],
        *,
        before_enable: Callable[[Any, str, list[dict[str, Any]]], None] | None = None,
    ) -> dict[str, Any]:
        return self._dashscope_catalog.set_enabled_batch(items, before_enable=before_enable)

    def _connection(
        self, spec: CloudVideoProviderSpec, settings_row: dict[str, Any], *, base_url: str | None = None,
        api_key: str | None = None, reuse_llm_api_key: bool | None = None,
    ) -> tuple[str, str, str | None]:
        saved_url = str(settings_row.get("base_url") or "").strip()
        key = api_key.strip() if api_key is not None else self._decrypt(settings_row.get("api_key_encrypted"))
        if spec.key != "dashscope":
            url = str(base_url or "").strip() or saved_url or spec.default_base_url
            return url, key, "cloud_video" if key else None

        url = saved_url if base_url is None else base_url.strip()
        native_url = dashscope_video_base_url(url) if url else None
        if url and native_url is None:
            return url, "", None
        if reuse_llm_api_key is not True and (key or reuse_llm_api_key is False):
            return native_url or spec.default_base_url, key, "cloud_video" if key else None
        match = self._saved_dashscope_llm_key(native_url)
        if match:
            return match[0], match[1], "llm"
        return native_url or spec.default_base_url, "", None

    def _saved_dashscope_llm_key(self, native_url: str | None) -> tuple[str, str] | None:
        if not self.credential_ready:
            return None

        def match(record: dict[str, Any]) -> tuple[str, str] | None:
            url = dashscope_video_base_url(str(record.get("base_url") or ""))
            if url and (native_url is None or url == native_url):
                key = self._decrypt(record.get("api_key_encrypted"))
                if key:
                    return url, key
            return None

        active = match(self.store.get_llm_settings())
        if active:
            return active
        for record in self.store.list_llm_endpoint_credentials():
            saved = match(record)
            if saved:
                return saved
        return None

    def client(
        self, provider_key: str, *, base_url: str | None = None, api_key: str | None = None,
        api_secret: str | None = None, reuse_llm_api_key: bool | None = None,
    ) -> CloudVideoAdapter:
        """构造厂商客户端；显式参数优先（测试连接时用未保存的输入），否则读已保存配置并解密。"""
        spec = cloud_video_provider_spec(provider_key)
        settings_row = self.provider_settings(provider_key)
        effective_base, effective_key, _ = self._connection(
            spec, settings_row, base_url=base_url, api_key=api_key, reuse_llm_api_key=reuse_llm_api_key,
        )
        effective_secret = None
        if spec.requires_secret:
            effective_secret = api_secret if api_secret is not None else self._decrypt(
                settings_row.get("api_secret_encrypted"),
            )
        return build_adapter(
            provider_key, base_url=effective_base, api_key=effective_key or "", api_secret=effective_secret,
        )

    # ------------------------------------------------------------------
    # 可用性
    # ------------------------------------------------------------------

    def availability(self, provider_key: str, *, api_key: str | None = None) -> tuple[bool, str | None]:
        spec = cloud_video_provider_spec(provider_key)
        settings_row = self.provider_settings(provider_key)
        if not settings_row.get("enabled"):
            return False, f"「{spec.label}」尚未在管理设置中启用。"
        base_url, api_key, _ = self._connection(spec, settings_row, api_key=api_key)
        return self._availability(spec, settings_row, base_url, api_key)

    def workflow_availability(
        self, provider_key: str, workflow_id: str, *, check_model: bool = True,
        api_key: str | None = None,
    ) -> tuple[bool, str | None]:
        from .workflow_registry import dashscope_profile_for_workflow, dashscope_workflow_pricing_ready

        available, reason = self.availability(provider_key, api_key=api_key)
        if not available or not check_model or provider_key != "dashscope":
            return available, reason
        profile = dashscope_profile_for_workflow(workflow_id)
        if profile is None:
            return available, reason
        if profile.model_id not in self.enabled_dashscope_video_models():
            return False, "该百炼视频模型尚未启用、已下架或没有推理授权。"
        if profile.protocol == "pixverse-image-to-video" and not callable(
            getattr(self.resource_storage, "store_temporary_bytes", None),
        ):
            return False, "该百炼模型需要七牛云暂存首帧，请先配置七牛云。"
        if api_key:
            # 企业自有 Key 生效：任务不扣积分，无价格规则不构成提交障碍。
            return True, None
        from .credit_service import CreditService

        billing = CreditService(self.store).billing_info(workflow_id)
        if not dashscope_workflow_pricing_ready(workflow_id, billing):
            return False, "该百炼视频工作流缺少可用的积分价格，请检查积分管理。"
        return True, None

    def _availability(
        self, spec: CloudVideoProviderSpec, settings_row: dict[str, Any], base_url: str, api_key: str,
    ) -> tuple[bool, str | None]:
        if not settings_row.get("enabled"):
            return False, f"「{spec.label}」尚未在管理设置中启用。"
        if not self.credential_ready:
            return False, "服务器未配置 ZLY_AI_VIDEO_STUDIO_CREDENTIAL_KEY，无法解密云端视频凭据。"
        if spec.key == "dashscope" and dashscope_video_base_url(base_url) is None:
            return False, "请填写华北2（北京）的百炼官方服务地址。"
        if not api_key:
            if spec.key == "dashscope":
                return False, "请保存同一百炼业务空间的 LLM API Key，或填写百炼视频 API Key。"
            return False, f"「{spec.label}」尚未保存 {spec.api_key_label}。"
        if spec.requires_secret and not self._decrypt(settings_row.get("api_secret_encrypted")):
            return False, f"「{spec.label}」尚未保存 {spec.api_secret_label}。"
        return True, None

    # ------------------------------------------------------------------
    # 管理设置：public_config / update / test
    # ------------------------------------------------------------------

    def public_config(self, provider_key: str) -> dict[str, Any]:
        spec = cloud_video_provider_spec(provider_key)
        settings_row = self.provider_settings(provider_key)
        base_url, api_key, key_source = self._connection(spec, settings_row)
        available, reason = self._availability(spec, settings_row, base_url, api_key)
        key_masked = ""
        if len(api_key) > 5:
            key_masked = f"{api_key[:3]}{'*' * min(max(len(api_key) - 5, 3), 12)}{api_key[-2:]}"
        elif api_key:
            key_masked = "*****"
        return {
            "provider_key": spec.key,
            "label": spec.label,
            "requires_secret": spec.requires_secret,
            "api_key_label": spec.api_key_label,
            "api_secret_label": spec.api_secret_label,
            "base_url_hint": spec.base_url_hint,
            "default_base_url": spec.default_base_url,
            "enabled": bool(settings_row.get("enabled")),
            "base_url": str(settings_row.get("base_url") or ""),
            "effective_base_url": base_url,
            "has_api_key": bool(api_key),
            "api_key_masked": key_masked,
            "api_key_source": key_source,
            "has_api_secret": bool(self._decrypt(settings_row.get("api_secret_encrypted"))),
            "credential_ready": self.credential_ready,
            "last_test_status": settings_row.get("last_test_status"),
            "last_test_message": settings_row.get("last_test_message"),
            "last_test_at": settings_row.get("last_test_at"),
            "available": available,
            "unavailable_reason": reason,
        }

    def public_configs(self) -> list[dict[str, Any]]:
        return [self.public_config(key) for key in cloud_video_provider_keys()]

    def update_provider(self, provider_key: str, payload: dict[str, Any]) -> dict[str, Any]:
        spec = cloud_video_provider_spec(provider_key)
        updates: dict[str, Any] = {}
        if payload.get("enabled") is not None:
            updates["enabled"] = 1 if payload.get("enabled") else 0
        if "base_url" in payload:
            base_url = str(payload.get("base_url") or "").strip()
            if base_url:
                self._validate_base_url(base_url)
                if spec.key == "dashscope":
                    base_url = dashscope_video_base_url(base_url)
                    if base_url is None:
                        raise ValueError("百炼视频服务地址必须使用华北2（北京）的官方 DashScope 地址。")
            updates["base_url"] = base_url or None
        reuse_llm_api_key = payload.get("reuse_llm_api_key") if spec.key == "dashscope" else None
        if reuse_llm_api_key is True:
            updates["api_key_encrypted"] = None
        elif "api_key" in payload:
            api_key = str(payload.get("api_key") or "").strip()
            if api_key:
                updates["api_key_encrypted"] = self.credentials.encrypt(api_key)
        if "api_secret" in payload and spec.requires_secret:
            api_secret = str(payload.get("api_secret") or "").strip()
            if api_secret:
                updates["api_secret_encrypted"] = self.credentials.encrypt(api_secret)
        if spec.key == "dashscope" and (updates or reuse_llm_api_key is False):
            previous = self.provider_settings(provider_key)
            candidate = {**previous, **updates}
            effective_url, effective_key, _ = self._connection(spec, candidate, reuse_llm_api_key=reuse_llm_api_key)
            if reuse_llm_api_key is False and not effective_key:
                raise ValueError("请填写百炼视频 API Key，或开启复用 LLM 大模型的 API Key。")
            if candidate.get("enabled") and not candidate.get("base_url") and effective_key:
                updates["base_url"] = effective_url
            if any(field in updates and updates[field] != previous.get(field) for field in ("base_url", "api_key_encrypted")):
                updates.update(last_test_status=None, last_test_message=None, last_test_at=None)
        if updates:
            self.store.update_cloud_video_settings(provider_key, **updates)
        return self.public_config(provider_key)

    def reveal_secret(self, provider_key: str, field: str) -> str | None:
        """管理页「复制 Key」取回的明文；单密钥厂商只有 api_key，双密钥厂商另可复制 api_secret。"""
        spec = cloud_video_provider_spec(provider_key)
        if field == "api_key":
            _, api_key, _ = self._connection(spec, self.provider_settings(spec.key))
            return api_key or None
        if field == "api_secret":
            if not spec.requires_secret:
                raise ValueError(f"「{spec.label}」只有 {spec.api_key_label}，没有 {spec.api_secret_label}")
            return self._decrypt(self.provider_settings(spec.key).get("api_secret_encrypted")) or None
        raise ValueError("云端视频供应商只支持复制 API Key / Secret Key")

    @staticmethod
    def _validate_base_url(base_url: str) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Base URL 必须是无内嵌凭证的 HTTPS 地址")
        if parsed.username or parsed.password:
            raise ValueError("Base URL 不能内嵌账号密码")

    def test_provider(
        self, provider_key: str, *, base_url: str | None = None, api_key: str | None = None,
        api_secret: str | None = None, reuse_llm_api_key: bool | None = None,
    ) -> dict[str, Any]:
        """测试连接：显式参数优先（未保存的输入），结果回写 last_test_*。"""
        try:
            client = self.client(
                provider_key, base_url=base_url, api_key=api_key, api_secret=api_secret,
                reuse_llm_api_key=reuse_llm_api_key,
            )
            message = client.test_connection()
            status = "success"
        except Exception as error:
            status = "failed"
            message = str(error)
            self.store.update_cloud_video_settings(
                provider_key,
                last_test_status=status, last_test_message=message[:500], last_test_at=_now_text(),
            )
            raise
        self.store.update_cloud_video_settings(
            provider_key, last_test_status=status, last_test_message=message[:500], last_test_at=_now_text(),
        )
        return self.public_config(provider_key)

    def balance(self, provider_key: str) -> float | None:
        """账户余额（厂商无接口时返回 None），供管理设置展示。"""
        client = self.client(provider_key)
        try:
            return client.balance()
        except CloudVideoError:
            raise
        except Exception as error:  # pragma: no cover
            raise CloudVideoError(str(error)) from error

    # ------------------------------------------------------------------
    # 执行：提交 / 轮询 / 下载落盘
    # ------------------------------------------------------------------

    def submit_generation(
        self, provider_key: str, *, model: str, prompt: str, negative_prompt: str | None = None,
        first_frame: Path | None = None, last_frame: Path | None = None,
        references: list[Path] | None = None, audio_references: list[Path] | None = None,
        video_references: list[Path] | None = None,
        options: dict[str, Any] | None = None,
        client_ref: str | None = None,
        submit_lease: VideoSubmitLease | None = None,
        api_key: str | None = None,
    ) -> str:
        request = CloudVideoSubmitRequest(
            model=model, prompt=prompt, negative_prompt=negative_prompt, first_frame=first_frame,
            last_frame=last_frame, references=references, audio_references=audio_references,
            video_references=video_references, options=options, client_ref=client_ref,
            media_url=self._dashscope_media_url if provider_key == "dashscope" and model in PIXVERSE_I2V_MODELS else None,
        )
        lease = submit_lease
        if lease is None and client_ref:
            lease = self.acquire_video_submit(provider_key, model, client_ref=client_ref)
        if lease is not None and lease.existing_remote_task_id:
            return lease.existing_remote_task_id
        try:
            adapter = self.client(provider_key, api_key=api_key)
            manager = self.video_capacity.limits
            if manager is not None:
                def admit_submission() -> None:
                    manager.acquire(provider_key, "video", model, "send").finish()

                http = getattr(adapter, "http", None)
                if isinstance(http, CloudVideoHttpClient):
                    http.admit_request = admit_submission
                else:
                    admit_submission()
            remote_task_id = adapter.submit(request)
        except ProviderLimitBusy:
            if lease is not None:
                self.abort_video_submit(lease)
            raise
        except CloudVideoTemporaryError as error:
            # A 429 response rejects this submission. An ambiguous 5xx or
            # timeout keeps the lease because the supplier may have accepted it.
            if error.status_code == 429:
                self.video_capacity.note_rate_limited(
                    provider_key, model, "submit", error.retry_after,
                )
                if lease is not None:
                    self.video_capacity.reject_submit(
                        lease, status_code=error.status_code,
                        retry_after=error.retry_after, error=str(error),
                    )
            elif isinstance(error, CloudVideoConnectionError):
                if lease is not None:
                    self.video_capacity.reject_submit(lease, error=str(error))
            elif lease is not None:
                self.video_capacity.mark_uncertain(lease, error=str(error))
                raise CloudVideoUncertainSubmitError(
                    with_cloud_video_billing_caution(str(error)),
                ) from error
            raise
        except CloudVideoUncertainSubmitError as error:
            if lease is not None:
                self.video_capacity.mark_uncertain(lease, error=str(error))
            raise
        except CloudVideoError as error:
            # A normal 4xx/validation rejection cannot have created a remote
            # task, so its permit is safe to release.
            if lease is not None:
                self.video_capacity.reject_submit(lease, error=str(error))
            raise
        except Exception:
            if lease is not None:
                self.video_capacity.mark_uncertain(lease, error="云端视频提交发生未分类异常")
            raise
        if lease is not None:
            self.video_capacity.mark_known(lease, provider_key, model, remote_task_id)
        return remote_task_id

    def _dashscope_media_url(self, path: Path) -> str:
        storage = self.resource_storage
        upload = getattr(storage, "store_temporary_bytes", None)
        if not callable(upload):
            raise CloudVideoError("该百炼模型需要通过七牛云暂存参考素材，请先配置七牛云存储。")
        try:
            stored = upload("dashscope-reference", path.name, path.read_bytes())
            url = storage.download_url(stored.key, expires_in_seconds=3600)
        except (OSError, RuntimeError, ValueError) as error:
            raise CloudVideoError("百炼参考素材上传或签名失败，请检查七牛云存储配置。") from error
        if not url or urlparse(url).scheme not in {"https", "http"}:
            raise CloudVideoError("七牛云未返回百炼可用的参考素材地址。")
        return url

    def wait_for_task(
        self, provider_key: str, remote_task_id: str, *, poll_interval: float = POLL_INTERVAL_SECONDS,
        timeout: float = TASK_TIMEOUT_SECONDS, on_progress: Callable[[CloudTaskSnapshot], None] | None = None,
        model: str = "", client_ref: str | None = None, api_key: str | None = None,
    ) -> CloudTaskSnapshot:
        """轮询远端任务直到 completed / failed / 超时；临时错误退避重试。"""
        client = self.client(provider_key, api_key=api_key)
        self.restore_video_task(provider_key, model, remote_task_id, client_ref=client_ref)
        deadline = time.monotonic() + timeout
        interval = self.video_poll_interval(provider_key, model, poll_interval)
        while True:
            time.sleep(min(interval, max(0.0, deadline - time.monotonic())))
            try:
                poll_permit = self.video_capacity.acquire_poll(
                    provider_key, model, timeout=0.0, key=remote_task_id,
                )
            except ProviderLimitBusy as busy:
                if time.monotonic() >= deadline:
                    self.defer_video_task(
                        provider_key, model, remote_task_id,
                        error=busy.reason,
                    )
                    raise CloudVideoRemoteTimeout(
                        f"云端视频轮询等待额度超时，远端任务 ID {remote_task_id}",
                        remote_task_id=remote_task_id,
                    ) from busy
                interval = max(0.25, busy.retry_after)
                continue
            try:
                snapshot = client.poll(remote_task_id)
            except CloudVideoTemporaryError as error:
                if error.status_code == 429:
                    self.video_capacity.note_rate_limited(
                        provider_key, model, "poll", error.retry_after,
                    )
                if time.monotonic() >= deadline:
                    self.defer_video_task(
                        provider_key, model, remote_task_id, error=str(error),
                    )
                    raise CloudVideoRemoteTimeout(
                        f"云端视频任务查询超时（超过 {int(timeout)}s），远端任务 ID {remote_task_id}",
                        remote_task_id=remote_task_id,
                    ) from None
                interval = max(
                    min(interval * 1.5, POLL_MAX_INTERVAL_SECONDS),
                    error.retry_after or 0.0,
                )
                continue
            finally:
                if poll_permit is not None:
                    poll_permit.finish()
            if callable(on_progress):
                try:
                    on_progress(snapshot)
                except Exception:  # noqa: BLE001 — 进度回调失败不影响主流程
                    pass
            if snapshot.status == "completed":
                self.release_video_task(provider_key, model, remote_task_id, state="completed")
                return snapshot
            if snapshot.status == "failed":
                self.release_video_task(
                    provider_key, model, remote_task_id,
                    state="failed", error=snapshot.message or snapshot.remote_status,
                )
                raise CloudVideoError(f"云端视频生成失败：{snapshot.message or snapshot.remote_status or '未知原因'}")
            if time.monotonic() >= deadline:
                self.defer_video_task(
                    provider_key, model, remote_task_id, error="云端视频任务轮询超时",
                )
                raise CloudVideoRemoteTimeout(
                    f"云端视频生成超时（超过 {int(timeout / 60)} 分钟），远端任务 ID {remote_task_id}",
                    remote_task_id=remote_task_id,
                )
            interval = self.video_poll_interval(provider_key, model, poll_interval)

    def resume_snapshot(
        self, provider_key: str, remote_task_id: str, *, model: str = "",
        client_ref: str | None = None, api_key: str | None = None,
    ) -> CloudTaskSnapshot:
        """续传探测：直接查询一次远端状态（供重试时判断远端是否已完成）。"""
        self.restore_video_task(provider_key, model, remote_task_id, client_ref=client_ref)
        poll_permit = self.video_capacity.acquire_poll(
            provider_key, model, timeout=0.0, key=remote_task_id,
        )
        try:
            snapshot = self.client(provider_key, api_key=api_key).poll(remote_task_id)
        except CloudVideoTemporaryError as error:
            if error.status_code == 429:
                self.video_capacity.note_rate_limited(
                    provider_key, model, "poll", error.retry_after,
                )
            raise
        finally:
            if poll_permit is not None:
                poll_permit.finish()
        if snapshot.status == "completed":
            self.release_video_task(provider_key, model, remote_task_id, state="completed")
        elif snapshot.status == "failed":
            self.release_video_task(
                provider_key, model, remote_task_id,
                state="failed", error=snapshot.message or snapshot.remote_status,
            )
        return snapshot

    def download_and_store(
        self, video_urls: list[str], *, prefix: str, filename: str, label: str = "生成视频",
    ) -> dict[str, Any]:
        """下载成片并写入资源存储（七牛），返回与 ComfyService.output_payload 同形状的输出条目。"""
        if self.resource_storage is None:
            raise CloudVideoError("服务器未初始化资源存储。")
        persistent = self.resource_storage.persistent_outputs
        with self._archive_slots:
            content = self._download_video(video_urls)
            stored = self.resource_storage.store_bytes(prefix if persistent else prefix.replace("/", "_"), filename, content)
        output: dict[str, Any] = {
            "kind": "video", "path": stored.key, "label": label,
            "delivery_status": "cloud" if persistent else "pending",
            "delivered_at": None,
        }
        cloud_url = resource_object_url(self.resource_storage, stored.key)
        if cloud_url:
            output["cloud_url"] = cloud_url
        return output

    @staticmethod
    def _download_video(video_urls: list[str]) -> bytes:
        last_error: Exception | None = None
        for url in video_urls:
            try:
                response = requests.get(url, stream=True, timeout=(15.0, 300.0))
                response.raise_for_status()
            except Exception as error:  # noqa: BLE001
                last_error = error
                continue
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(chunk_size=DOWNLOAD_CHUNK_BYTES):
                if not chunk:
                    continue
                total += len(chunk)
                if total > CLOUD_VIDEO_MAX_VIDEO_BYTES:
                    raise CloudVideoError("云端视频成片超过 1GB 上限，拒绝下载")
                chunks.append(chunk)
            content = b"".join(chunks)
            _validate_video_magic(content)
            return content
        raise CloudVideoError(f"云端视频成片下载失败：{last_error or '未返回可下载地址'}")


def _validate_video_magic(content: bytes) -> None:
    head = content[:16]
    is_mp4 = len(head) >= 8 and head[4:8] == b"ftyp"
    is_matroska = head.startswith(b"\x1aE\xdf\xa3")
    if not (is_mp4 or is_matroska):
        raise CloudVideoError("云端视频成片不是有效的 MP4/MKV 文件，已拒绝保存")


def _now_text() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


__all__ = [
    "POLL_INTERVAL_SECONDS",
    "TASK_TIMEOUT_SECONDS",
    "CloudVideoService",
    "normalize_cloud_task_status",
    "with_cloud_video_billing_caution",
    "CloudVideoUncertainSubmitError",
]
