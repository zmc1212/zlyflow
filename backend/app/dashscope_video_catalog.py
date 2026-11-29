"""阿里云百炼视频模型目录。

模型目录与工作流注册表解耦。同步只保存上游真实返回的模型与权限状态，
不会把未知模型猜成可生成视频的能力。工作流和计费层通过
``enabled_dashscope_video_models`` 读取已启用的模型，授权未确认时保留管理员的选择。
"""

from __future__ import annotations

import json
import hashlib
import secrets
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any
import requests

from .cloud_video.dashscope import dashscope_video_base_url
from .cloud_video.http import POLL_TIMEOUT
from .grs_provider import CredentialManager


# 033 早期热重载曾短暂创建过 *_catalog / *_syncs / *_history 中间表。
# 运行时使用正式名称，保留旧表供人工审计/回收，不再与它们复用名称。
CATALOG_TABLE = "dashscope_video_models"
HISTORY_TABLE = "dashscope_video_model_snapshots"
SYNC_TABLE = "dashscope_video_sync_runs"
MAX_PAGE_COUNT = 100
MAX_PAGE_SIZE = 100


# 目录只保留少量展示兜底信息。能力、参数和工作流路由统一由
# cloud_video.dashscope_profiles.get_dashscope_profile /
# workflow_registry.dashscope_video_workflows_for_model
# 推导，避免目录层复制一份容易漂移的注册表。
MODEL_TEMPLATES: dict[str, dict[str, Any]] = {
    "wan3.0-video": {"display_name": "万相 3.0 标准版", "builtin": True},
    "wan3.0-video-prime": {"display_name": "万相 3.0 Prime", "builtin": True},
    "pixverse/pixverse-c1-it2v": {"display_name": "PixVerse C1 · 单首帧"},
    "pixverse/pixverse-v6-max-it2v": {"display_name": "PixVerse V6 Max · 单首帧"},
    "pixverse/pixverse-v5.6-it2v": {"display_name": "PixVerse V5.6 · 单首帧"},
}


def now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any, default: Any) -> Any:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return default
    return parsed


def _model_id(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if not isinstance(item, dict):
        return ""
    for key in ("model", "model_id", "id", "name"):
        value = str(item.get(key) or "").strip()
        if value:
            return value
    return ""


def _permission_map(payload: Any) -> dict[str, bool | None]:
    """Parse the explicit model inference permission response.

    Missing entries leave the value unconfirmed.
    """
    if isinstance(payload, list):
        values: Any = payload
    elif not isinstance(payload, dict):
        return {}
    else:
        values = payload.get("permissions")
        if values is None and isinstance(payload.get("output"), dict):
            values = payload["output"].get("permissions")
        if values is None and isinstance(payload.get("output"), list):
            values = payload["output"]
        if values is None:
            values = payload.get("models") or payload.get("data")
        if values is None and _model_id(payload):
            values = [payload]
    if isinstance(values, dict):
        values = [values]
    if not isinstance(values, list):
        return {}
    result: dict[str, bool | None] = {}
    for item in values:
        model = _model_id(item)
        if not model:
            continue
        if isinstance(item, dict):
            raw = item.get("authorized")
            if raw is None:
                raw = item.get("inference")
            if raw is None:
                permissions = item.get("permissions")
                if isinstance(permissions, dict):
                    raw = permissions.get("inference")
                elif isinstance(permissions, list):
                    raw = any(str(value).lower() in {"inference", "infer"} for value in permissions)
            if isinstance(raw, bool):
                result[model] = raw
            elif str(raw).strip().lower() in {"true", "1", "yes", "authorized", "allowed"}:
                result[model] = True
            elif str(raw).strip().lower() in {"false", "0", "no", "denied", "unauthorized"}:
                result[model] = False
            else:
                result[model] = None
        else:
            result[model] = None
    return result


def _template_for(model_id: str) -> dict[str, Any] | None:
    fallback = MODEL_TEMPLATES.get(model_id)
    try:
        from .cloud_video.dashscope_profiles import get_dashscope_profile
        from .workflow_registry import dashscope_video_workflows_for_model

        profile = get_dashscope_profile(model_id)
        routes = dashscope_video_workflows_for_model(model_id)
        if not routes:
            # Wan 3 已有静态工作流，不迁移到动态工作流目录。保留目录展示
            # 标记，启用时由注册表计费校验拒绝把它当成动态模型。
            if fallback:
                return {"template_key": model_id, **fallback, "workflows": []}
            return None
        route_ids = [str(getattr(route, "id", route)) for route in routes]
        route_capabilities = list(dict.fromkeys(
            route_id.rsplit(":", 1)[-1] for route_id in route_ids if ":" in route_id
        ))
        result = {
            "template_key": model_id,
            "display_name": getattr(profile, "display_name", None) or (fallback or {}).get("display_name") or model_id,
            "family": getattr(profile, "family", None),
            # 只暴露工作台真实生成路由；profile.task_modes 还可能包含
            # continuation/kf2v 等上游能力，而当前工作台没有对应入口。
            "capabilities": route_capabilities,
            "max_references": getattr(profile, "max_reference_images", None),
            "resolutions": list(getattr(profile, "resolutions", ()) or ()),
            "workflows": route_ids,
        }
        return result
    except (ImportError, AttributeError, KeyError, TypeError, ValueError):
        # During a rolling deployment the registry helper may not be loaded yet.
        # Built-in IDs remain visible until the new registry is available.
        if fallback:
            return {"template_key": model_id, **fallback, "workflows": []}
        return None


class DashScopeVideoCatalogService:
    """持久化百炼视频模型目录，并负责从上游同步快照。"""

    def __init__(
        self,
        store: Any,
        credentials: CredentialManager,
        connection_resolver: Callable[..., tuple[str, str, str | None]],
    ) -> None:
        self.store = store
        self.credentials = credentials
        self._connection_resolver = connection_resolver
        self.ensure_schema()

    def ensure_schema(self) -> None:
        with self.store.connection() as connection:
            connection.execute(
                f"""CREATE TABLE IF NOT EXISTS {CATALOG_TABLE} (
                    workspace_key VARCHAR(192) NOT NULL,
                    model_id VARCHAR(255) NOT NULL,
                    display_name VARCHAR(255) NOT NULL,
                    template_key VARCHAR(128),
                    capabilities_json TEXT NOT NULL,
                    source_json TEXT,
                    authorized INTEGER NULL,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    is_missing INTEGER NOT NULL DEFAULT 0,
                    status VARCHAR(32) NOT NULL DEFAULT 'unknown_template',
                    first_seen_at VARCHAR(64) NOT NULL,
                    last_seen_at VARCHAR(64),
                    last_sync_id VARCHAR(96),
                    updated_at VARCHAR(64) NOT NULL,
                    PRIMARY KEY (workspace_key, model_id)
                )""",
            )
            connection.execute(
                f"""CREATE TABLE IF NOT EXISTS {SYNC_TABLE} (
                    workspace_key VARCHAR(192) NOT NULL,
                    sync_id VARCHAR(96) PRIMARY KEY,
                    fetched_at VARCHAR(64) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    model_count INTEGER NOT NULL DEFAULT 0,
                    authorized_count INTEGER NOT NULL DEFAULT 0,
                    message TEXT
                )""",
            )
            connection.execute(
                f"""CREATE TABLE IF NOT EXISTS {HISTORY_TABLE} (
                    workspace_key VARCHAR(192) NOT NULL,
                    sync_id VARCHAR(96) NOT NULL,
                    model_id VARCHAR(255) NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at VARCHAR(64) NOT NULL,
                    PRIMARY KEY (sync_id, model_id)
                )""",
            )

    def _effective_connection(
        self, *, base_url: str | None = None, api_key: str | None = None,
        reuse_llm_api_key: bool | None = None,
    ) -> tuple[str, str]:
        url, key, _ = self._connection_resolver(
            base_url=base_url, api_key=api_key, reuse_llm_api_key=reuse_llm_api_key,
        )
        native = dashscope_video_base_url(url)
        if native is None:
            raise ValueError("百炼视频服务地址必须使用华北2（北京）的官方 DashScope 地址。")
        if not key:
            raise ValueError("请先保存百炼 API Key，或复用同一业务空间的 LLM API Key。")
        return native, key

    def _effective_workspace(self) -> str:
        """使用当前保存配置解析工作空间，作为目录隔离键。"""
        try:
            url, key = self._effective_connection()
            return self._workspace_key(url, key)
        except ValueError:
            # 目录读取和启用状态回显不应因尚未配置 Key 而失败。使用保存的
            # 地址或官方默认地址作为 namespace，真正同步/生成仍会严格校验 Key。
            settings_row = self.store.get_cloud_video_settings("dashscope")
            saved = str(settings_row.get("base_url") or "").strip()
            native = dashscope_video_base_url(saved)
            if native:
                return f"{native.rstrip('/')}|unconfigured"
            return "https://dashscope.aliyuncs.com/api/v1|unconfigured"

    @staticmethod
    def _workspace_key(url: str, key: str) -> str:
        """同一 Workspace 下不同 API Key 也隔离目录，Key 本身不落库。"""
        digest = hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:24]
        return f"{str(url).rstrip('/')}|key:{digest}"

    @staticmethod
    def _headers(key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}", "Accept": "application/json"}

    def _get_pages(
        self, url: str, key: str, path: str, field: str, *, params: dict[str, Any],
    ) -> list[dict[str, Any]]:
        collected: dict[str, dict[str, Any]] = {}
        declared_total: int | None = None
        session = requests.Session()
        try:
            for page_no in range(1, MAX_PAGE_COUNT + 1):
                response = session.get(
                    f"{url.rstrip('/')}/{path.lstrip('/')}",
                    params={**params, "page_no": page_no, "page_size": MAX_PAGE_SIZE},
                    headers=self._headers(key),
                    timeout=POLL_TIMEOUT,
                    allow_redirects=False,
                )
                if response.status_code != 200:
                    raise ValueError(f"百炼目录请求失败（HTTP {response.status_code}）。")
                payload = response.json()
                if not isinstance(payload, dict) or payload.get("success") is False or payload.get("code"):
                    raise ValueError("百炼目录查询未成功。")
                output = payload.get("output")
                if not isinstance(output, dict) or not isinstance(output.get(field), list):
                    raise ValueError("百炼目录返回格式无效。")
                page_total = output.get("total")
                if type(page_total) is not int or page_total < 0 or output.get("page_no") not in {None, page_no}:
                    raise ValueError("百炼目录分页信息无效。")
                if declared_total is not None and declared_total != page_total:
                    raise ValueError("百炼目录在同步时发生变化，请重新同步。")
                declared_total = page_total
                for item in output[field]:
                    model_id = _model_id(item)
                    if not isinstance(item, dict) or not model_id or model_id in collected:
                        raise ValueError("百炼目录分页返回重复或无效的模型，请重新同步。")
                    collected[model_id] = item
                if len(collected) == declared_total:
                    return list(collected.values())
                if not output[field] or len(collected) > declared_total:
                    raise ValueError("百炼目录分页不完整，请重新同步。")
            raise ValueError("百炼模型目录分页超过上限。")
        finally:
            session.close()

    def fetch_remote(
        self, *, base_url: str | None = None, api_key: str | None = None,
        reuse_llm_api_key: bool | None = None,
    ) -> dict[str, Any]:
        url, key = self._effective_connection(
            base_url=base_url, api_key=api_key, reuse_llm_api_key=reuse_llm_api_key,
        )
        models = self._get_pages(url, key, "/models", "models", params={"capabilities": "VG"})
        try:
            permissions = self._get_pages(
                url, key, "/models/permissions", "permissions",
                params={"authorization_scope": "AUTHORIZED", "action": "INFERENCE"},
            )
        except (requests.RequestException, ValueError):
            permissions = []
        return {
            "models": {_model_id(item): item for item in models},
            "permissions": _permission_map(permissions),
            "workspace_key": self._workspace_key(url, key),
        }

    def _read_rows(
        self, *, workspace_key: str, include_history: bool = False, limit: int = 1000,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        with self.store.connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM {CATALOG_TABLE} WHERE workspace_key = ? ORDER BY is_missing ASC, enabled DESC, display_name ASC, model_id ASC LIMIT ?",
                (workspace_key, limit),
            ).fetchall()
            result = [self._public_row(dict(row)) for row in rows]
            if include_history:
                for row in result:
                    history = connection.execute(
                        f"SELECT sync_id, payload_json, created_at FROM {HISTORY_TABLE} WHERE workspace_key = ? AND model_id = ? ORDER BY created_at DESC LIMIT 20",
                        (workspace_key, row["model_id"]),
                    ).fetchall()
                    row["history"] = [
                        {"sync_id": item["sync_id"], "payload": _json(item["payload_json"], {}), "created_at": item["created_at"]}
                        for item in history
                    ]
        return result

    @staticmethod
    def _public_row(row: dict[str, Any]) -> dict[str, Any]:
        model_id = str(row.get("model_id") or "")
        template = _template_for(model_id)
        capabilities = _json(row.get("capabilities_json"), {})
        source = _json(row.get("source_json"), {})
        authorized = row.get("authorized")
        if authorized is not None:
            authorized = bool(authorized)
        status = str(row.get("status") or "unknown_template")
        return {
            "model_id": model_id,
            "id": model_id,
            "model": model_id,
            "display_name": str(row.get("display_name") or template and template.get("display_name") or model_id),
            "template_key": row.get("template_key") or (template or {}).get("template_key"),
            "template_known": bool(row.get("template_key") or template),
            "builtin": bool((template or {}).get("builtin")),
            "dynamic_toggle_allowed": bool((template or {}).get("workflows")),
            "capabilities": capabilities,
            "source": source,
            "authorized": authorized,
            "enabled": bool(row.get("enabled")),
            "is_missing": bool(row.get("is_missing")),
            "status": status,
            "first_seen_at": row.get("first_seen_at"),
            "last_seen_at": row.get("last_seen_at"),
            "last_sync_id": row.get("last_sync_id"),
            "updated_at": row.get("updated_at"),
        }

    def catalog(self, *, include_history: bool = False, limit: int = 1000) -> dict[str, Any]:
        workspace_key = self._effective_workspace()
        with self.store.connection() as connection:
            latest = connection.execute(
                f"SELECT * FROM {SYNC_TABLE} WHERE workspace_key = ? ORDER BY fetched_at DESC LIMIT 1",
                (workspace_key,),
            ).fetchone()
        public_sync = dict(latest) if latest else None
        if public_sync:
            public_sync.pop("workspace_key", None)
        return {
            "models": self._read_rows(workspace_key=workspace_key, include_history=include_history, limit=limit),
            "latest_sync": public_sync,
        }

    def history(self, *, limit: int = 100) -> list[dict[str, Any]]:
        workspace_key = self._effective_workspace()
        limit = max(1, min(int(limit), 1000))
        with self.store.connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM {SYNC_TABLE} WHERE workspace_key = ? ORDER BY fetched_at DESC LIMIT ?",
                (workspace_key, limit),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item.pop("workspace_key", None)
            result.append(item)
        return result

    def enabled_dashscope_video_models(self) -> list[str]:
        """返回运行时可用的已启用模型 ID。

        读取当前工作空间的本地快照。已撤销授权、缺失或未知模板的模型不会进入结果。
        权限接口缺少条目只记录状态，不把它误判为未授权。
        """
        workspace_key = self._effective_workspace()
        with self.store.connection() as connection:
            rows = connection.execute(
                f"""SELECT model_id FROM {CATALOG_TABLE}
                WHERE workspace_key = ? AND enabled = 1 AND is_missing = 0 AND template_key IS NOT NULL
                AND (authorized IS NULL OR authorized = 1)
                ORDER BY model_id ASC""",
                (workspace_key,),
            ).fetchall()
        return [str(row["model_id"]) for row in rows]

    def sync(
        self, *, base_url: str | None = None, api_key: str | None = None,
        reuse_llm_api_key: bool | None = None,
    ) -> dict[str, Any]:
        remote = self.fetch_remote(
            base_url=base_url, api_key=api_key, reuse_llm_api_key=reuse_llm_api_key,
        )
        sync_id = secrets.token_urlsafe(18)
        stamp = now_text()
        workspace_key = remote["workspace_key"]
        model_rows: dict[str, dict[str, Any]] = remote["models"]
        permissions: dict[str, bool | None] = remote["permissions"]
        with self.store.connection() as connection:
            existing_rows = connection.execute(
                f"SELECT * FROM {CATALOG_TABLE} WHERE workspace_key = ?", (workspace_key,),
            ).fetchall()
            existing = {str(row["model_id"]): dict(row) for row in existing_rows}
            for model_id, source in model_rows.items():
                template = _template_for(model_id)
                authorization = permissions.get(model_id)
                # An incomplete permissions response must not reopen an explicit denial.
                if authorization is None and (existing.get(model_id) or {}).get("authorized") == 0:
                    authorization = False
                status = (
                    "unknown_template" if template is None
                    else "available" if authorization is True
                    else "unauthorized" if authorization is False
                    else "permission_unknown"
                )
                display_name = str((existing.get(model_id) or {}).get("display_name") or (template or {}).get("display_name") or model_id)
                capabilities = {
                    "workflows": list((template or {}).get("workflows", ())),
                    "modes": list((template or {}).get("capabilities", ())),
                    "max_references": (template or {}).get("max_references"),
                }
                serialized_source = json.dumps(source, ensure_ascii=False, separators=(",", ":"))
                serialized_capabilities = json.dumps(capabilities, ensure_ascii=False, separators=(",", ":"))
                if model_id in existing:
                    connection.execute(
                        f"""UPDATE {CATALOG_TABLE} SET display_name = ?, template_key = ?,
                        capabilities_json = ?, source_json = ?, authorized = ?, is_missing = 0,
                        status = ?, last_seen_at = ?, last_sync_id = ?, updated_at = ? WHERE workspace_key = ? AND model_id = ?""",
                        (display_name, (template or {}).get("template_key"), serialized_capabilities,
                         serialized_source, None if authorization is None else int(authorization), status,
                         stamp, sync_id, stamp, workspace_key, model_id),
                    )
                else:
                    connection.execute(
                        f"""INSERT INTO {CATALOG_TABLE}
                        (workspace_key, model_id, display_name, template_key, capabilities_json, source_json, authorized,
                         enabled, is_missing, status, first_seen_at, last_seen_at, last_sync_id, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)""",
                        (workspace_key, model_id, display_name, (template or {}).get("template_key"), serialized_capabilities,
                         serialized_source, None if authorization is None else int(authorization), status,
                         stamp, stamp, sync_id, stamp),
                    )
                connection.execute(
                    f"INSERT INTO {HISTORY_TABLE} (workspace_key, sync_id, model_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                    (workspace_key, sync_id, model_id, json.dumps({"source": source, "authorized": authorization, "status": status}, ensure_ascii=False), stamp),
                )
            # HTTP 错误会在事务前直接抛出；空页、总数不一致或分页不完整
            # 只保留当前可见结果，不能把上一份模型批量标记为 missing。
            # 空模型页可能是上游临时异常或权限目录尚未收敛；保留上一份
            # 状态，避免一次空响应把所有已启用模型误标 missing。
            model_snapshot_complete = bool(model_rows) or not existing
            missing_ids = (set(existing) - set(model_rows)) if model_snapshot_complete else set()
            for model_id in missing_ids:
                connection.execute(
                    f"UPDATE {CATALOG_TABLE} SET is_missing = 1, status = 'missing', last_sync_id = ?, updated_at = ? WHERE workspace_key = ? AND model_id = ?",
                    (sync_id, stamp, workspace_key, model_id),
                )
                old = existing[model_id]
                connection.execute(
                    f"INSERT INTO {HISTORY_TABLE} (workspace_key, sync_id, model_id, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                    (workspace_key, sync_id, model_id, json.dumps({"missing": True, "previous": old}, ensure_ascii=False), stamp),
                )
            authorized_count = sum(value is True for value in permissions.values() if value is not None)
            sync_status = "success" if model_snapshot_complete else "partial"
            sync_message = None if model_snapshot_complete else "上游模型目录返回空页，已保留上一份模型状态。"
            connection.execute(
                f"INSERT INTO {SYNC_TABLE} (workspace_key, sync_id, fetched_at, status, model_count, authorized_count, message) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (workspace_key, sync_id, stamp, sync_status, len(model_rows), authorized_count, sync_message),
            )
        return self.catalog()

    def set_enabled(
        self,
        model_id: str,
        enabled: bool,
        *,
        prices: list[dict[str, Any]] | None = None,
        before_enable: Callable[[Any, str, list[dict[str, Any]]], None] | None = None,
    ) -> dict[str, Any]:
        """更新启用状态，可在同一事务中写入注册表/计费规则。

        ``before_enable`` 在事务内且目录状态更新前调用。回调抛错会回滚
        目录和计费规则，避免出现已启用但无法报价的模型。
        """
        model_id = str(model_id or "").strip()
        if not model_id:
            raise ValueError("模型 ID 不能为空")
        prices = list(prices or [])
        with self.store.connection() as connection:
            workspace_key = self._effective_workspace()
            self._set_enabled_in_connection(
                connection,
                model_id,
                enabled,
                workspace_key=workspace_key,
                prices=prices,
                before_enable=before_enable,
            )
        return next(item for item in self._read_rows(workspace_key=workspace_key) if item["model_id"] == model_id)

    @staticmethod
    def _set_enabled_in_connection(
        connection: Any,
        model_id: str,
        enabled: bool,
        *,
        workspace_key: str,
        prices: list[dict[str, Any]],
        before_enable: Callable[[Any, str, list[dict[str, Any]]], None] | None,
    ) -> None:
        row = connection.execute(
            f"SELECT * FROM {CATALOG_TABLE} WHERE workspace_key = ? AND model_id = ?",
            (workspace_key, model_id),
        ).fetchone()
        if row is None:
            raise ValueError("该模型尚未同步到本地目录")
        current = dict(row)
        if enabled:
            if current.get("is_missing"):
                raise ValueError("上游目录已不再返回该模型，不能启用")
            if current.get("template_key") is None:
                raise ValueError("该模型尚无已核对的能力模板，只能查看，不能启用")
            if current.get("authorized") == 0:
                raise ValueError("当前百炼业务空间没有该模型的推理授权")
            if before_enable is not None:
                # 计费校验必须读取本轮上游快照里的原始 prices，不能信任浏览器提交的价格。
                source = _json(current.get("source_json"), {})
                source_prices = source.get("prices") if isinstance(source, dict) else None
                before_enable(connection, model_id, source_prices if isinstance(source_prices, list) else [])
            status = "available" if current.get("authorized") == 1 else "permission_unknown"
        else:
            status = str(current.get("status") or "available")
        connection.execute(
            f"UPDATE {CATALOG_TABLE} SET enabled = ?, status = ?, updated_at = ? WHERE workspace_key = ? AND model_id = ?",
            (1 if enabled else 0, status, now_text(), workspace_key, model_id),
        )

    def set_enabled_batch(
        self,
        items: Iterable[dict[str, Any]],
        *,
        before_enable: Callable[[Any, str, list[dict[str, Any]]], None] | None = None,
    ) -> dict[str, Any]:
        workspace_key = self._effective_workspace()
        with self.store.connection() as connection:
            for item in items:
                if not isinstance(item, dict):
                    raise ValueError("模型启用参数必须是对象")
                model_id = str(item.get("model_id") or item.get("model") or item.get("id") or "").strip()
                if not model_id:
                    raise ValueError("模型 ID 不能为空")
                self._set_enabled_in_connection(
                    connection,
                    model_id,
                    bool(item.get("enabled")),
                    workspace_key=workspace_key,
                    prices=item.get("prices") if isinstance(item.get("prices"), list) else [],
                    before_enable=before_enable,
                )
        return self.catalog()


__all__ = [
    "DashScopeVideoCatalogService",
    "MODEL_TEMPLATES",
    "CATALOG_TABLE",
    "HISTORY_TABLE",
    "SYNC_TABLE",
]
