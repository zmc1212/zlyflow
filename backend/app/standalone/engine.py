from __future__ import annotations

import json
import math
import os
import re
import shutil
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .bootstrap import default_data_dir, default_export_dir
from .. import config as config_module
from ..director_assistant.editing import EditingActions
from ..director_assistant.repository import AssistantConflict, AssistantRepository, dumps
from ..director_assistant.transcription import MediaTranscription
from ..llm_client import OpenAICompatibleClient, normalize_api_key
from ..llm_provider import (
    ASR_MODEL_ENV,
    DEFAULT_ASR_MODEL,
    LlmProviderService,
    is_local_base_url,
)
from ..local_media import ensure_export_allowed, is_local_url, path_for_url
from ..media_studio.db import now_str
from ..media_studio.services import smart_edit_service
from ..media_studio.services.qiniu_service import QiniuService
from ..media_studio.services.smart_edit_document import (
    empty_document,
    media_url,
    timeline_duration,
    validate_document,
)
from ..storage import JobStore
from . import APP_TITLE, APP_VERSION, LOCAL_USER

OWNER = str(LOCAL_USER["id"])
MAIN_SEQUENCE = "main"
TEXT_PRESETS = {
    "title": {"track": "title", "label": "标题", "font_size": 110.0, "color": "#f5c451", "y": -40.0},
    "subtitle": {"track": "text", "label": "字幕", "font_size": 56.0, "color": "#ffffff", "y": 36.0},
}
MAX_TEXT_CHARS = 1000
MAX_ASSETS = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_project_episodes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_smart_edit_documents (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    sequence_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    document_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id, owner_user_id, sequence_id)
);
CREATE INDEX IF NOT EXISTS idx_standalone_documents_project
    ON ai_smart_edit_documents(project_id, owner_user_id);
CREATE TABLE IF NOT EXISTS ai_project_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    job_type TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_url TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_standalone_jobs_project
    ON ai_project_jobs(project_id, job_type, status);
CREATE TABLE IF NOT EXISTS standalone_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _text_number(value: Any, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{label}必须是数字")
    try:
        result = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label}必须是数字") from error
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise ValueError(f"{label}需在 {minimum:g}–{maximum:g} 之间")
    return result


class Preferences:
    def __init__(self, store: JobStore) -> None:
        self.store = store

    def get(self, key: str) -> str | None:
        with self.store.connection() as connection:
            row = connection.execute("SELECT value FROM standalone_settings WHERE key=?", (key,)).fetchone()
        return str(row["value"]) if row else None

    def set(self, key: str, value: str | None) -> None:
        with self.store.connection() as connection:
            if value is None:
                connection.execute("DELETE FROM standalone_settings WHERE key=?", (key,))
            else:
                connection.execute(
                    "INSERT INTO standalone_settings (key,value,updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, value, now_str()),
                )

    def export_dir(self) -> Path:
        stored = self.get("export_dir")
        return Path(stored).expanduser() if stored else default_export_dir()

    def set_export_dir(self, raw: str) -> Path:
        path = Path(str(raw or "").strip().strip('"').strip("'")).expanduser()
        if not str(path) or not path.is_absolute():
            raise ValueError("导出目录必须是本机绝对路径")
        resolved = ensure_export_allowed(path, LOCAL_USER)
        self.set("export_dir", str(resolved))
        return resolved

    def asr_model(self) -> str:
        return (self.get("asr_model") or os.getenv(ASR_MODEL_ENV) or "").strip() or DEFAULT_ASR_MODEL

    def set_asr_model(self, raw: str | None) -> str:
        model = str(raw or "").strip()[:255]
        self.set("asr_model", model or None)
        if model:
            os.environ[ASR_MODEL_ENV] = model
        else:
            os.environ.pop(ASR_MODEL_ENV, None)
        return self.asr_model()


class _DisabledUnderstanding:
    def read(self, *args: Any, **kwargs: Any) -> dict:
        raise ValueError("独立剪辑版不提供视频画面理解")

    start = read

    def summary(self, *args: Any, **kwargs: Any) -> dict:
        return {"status": "disabled"}

    def evidence(self, *args: Any, **kwargs: Any) -> tuple[dict, dict]:
        return {}, {"status": "disabled", "used_count": 0, "segment_count": 0}


class StandaloneEngine:
    """One local editing app: SQLite projects, signed local media and ASR."""

    def __init__(self, data_dir: Path | str | None = None, *, run_transcription_async: bool = True) -> None:
        self.data_dir = Path(
            data_dir or os.environ.get("ZLY_AI_VIDEO_STUDIO_DATA_DIR") or default_data_dir()
        ).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._previous_settings = config_module.settings
        self._previous_asr_model_env = os.environ.get(ASR_MODEL_ENV)
        config_module.settings = replace(config_module.settings, data_dir_override=str(self.data_dir))
        smart_edit_service.settings = config_module.settings
        self.store = JobStore(self.data_dir / "smart-edit.db")
        with self.store.connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript(SCHEMA)
        self.preferences = Preferences(self.store)
        if self.preferences.get("asr_model"):
            os.environ[ASR_MODEL_ENV] = str(self.preferences.get("asr_model"))
        credential_key = config_module.settings.credential_key
        if not credential_key:
            raise RuntimeError("无法创建本机凭据密钥，请检查数据目录权限")
        self.llm = LlmProviderService(self.store, credential_key)
        self.repository = AssistantRepository(self.store)
        self.transcription = MediaTranscription(
            self.repository,
            self.llm,
            downloader=self.download_asset,
            run_async=run_transcription_async,
        )
        self.understanding = _DisabledUnderstanding()
        self.editing = EditingActions(
            self.repository,
            understanding=None,
            transcription=self.transcription,
        )
        self._original_create_export = smart_edit_service.create_export
        self._install_patches()
        self.transcription.recover()

    # --- SQLite adapters for the shared smart-edit engine -----------------
    @staticmethod
    def _sqlite_sql(sql: str) -> str:
        return sql.replace("%s", "?")

    def query_one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        with self.store.connection() as connection:
            row = connection.execute(self._sqlite_sql(sql), tuple(params or ())).fetchone()
        return dict(row) if row else None

    def query_all(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self.store.connection() as connection:
            rows = connection.execute(self._sqlite_sql(sql), tuple(params or ())).fetchall()
        return [dict(row) for row in rows]

    def execute_sql(self, sql: str, params: tuple | list = ()) -> int:
        with self.store.connection() as connection:
            return connection.execute(self._sqlite_sql(sql), tuple(params or ())).rowcount

    def project_or_error(self, project_id: str):
        row = self.query_one("SELECT id, name, created_at, updated_at FROM ai_projects WHERE id = %s", (project_id,))
        if not row:
            raise ValueError("工程不存在")
        return SimpleNamespace(**row)

    def project_sources(self, project_id: str, sequence: str) -> list[dict]:
        self.project_or_error(project_id)
        return []

    def download_asset(self, asset: dict, destination: Path) -> Path:
        url = media_url(asset.get("url"))
        if is_local_url(url):
            return path_for_url(url)
        raise ValueError("独立剪辑版只支持本机素材，请重新导入")

    def import_media(self, project_id: str, paths: list[str], *, sequence: str = MAIN_SEQUENCE,
                     recursive: bool = False) -> dict[str, Any]:
        self.project_row(project_id)
        if sequence != MAIN_SEQUENCE:
            raise ValueError("独立剪辑版只支持 main 时间线")
        cleaned = []
        for raw in paths:
            value = str(raw or "").strip().strip('"').strip("'")
            if not value:
                raise ValueError("素材路径不能为空")
            cleaned.append(value)
        if not cleaned:
            raise ValueError("请至少提供一个本机文件或文件夹路径")
        if len(cleaned) > MAX_ASSETS:
            raise ValueError("一次最多导入 200 个路径")
        assets: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        seen: set[str] = set()
        for value in cleaned:
            imported = smart_edit_service.import_local_media(value, recursive, LOCAL_USER)
            for asset in imported.get("assets") or []:
                url = str(asset.get("url") or "")
                if url in seen:
                    skipped.append({"name": str(asset.get("name") or value), "error": "重复素材，已合并"})
                    continue
                seen.add(url)
                assets.append(asset)
            skipped.extend(imported.get("skipped") or [])
            if len(assets) > MAX_ASSETS:
                raise ValueError("一次最多导入 200 个素材，请选择更具体的文件或文件夹")
        return {"paths": cleaned, "assets": assets, "skipped": skipped}

    def add_text(self, project_id: str, sequence: str, *, text: str, preset: str = "title",
                 start: float = 0.0, duration: float = 3.0, font_size: float | None = None,
                 color: str = "", x: float = 0.0, y: float | None = None) -> dict[str, Any]:
        value = str(text or "").strip()
        if not value or len(value) > MAX_TEXT_CHARS:
            raise ValueError(f"文字不能为空且不能超过 {MAX_TEXT_CHARS} 字")
        style = TEXT_PRESETS.get(preset)
        if style is None:
            raise ValueError("preset 必须为 title 或 subtitle")
        size = _text_number(font_size if font_size is not None else style["font_size"], "字号", 16, 200)
        offset_x = _text_number(x, "横向位置", -100, 100)
        offset_y = _text_number(y if y is not None else style["y"], "纵向位置", -100, 100)
        tone = str(color or style["color"]).strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", tone):
            raise ValueError("文字颜色需为 #RRGGBB")
        if sequence != MAIN_SEQUENCE:
            raise ValueError("独立剪辑版只支持 main 时间线")
        with self.repository.transaction() as conn:
            if not conn.execute("SELECT id FROM ai_projects WHERE id=?", (project_id,)).fetchone():
                raise ValueError("工程不存在")
            conn.execute("SELECT id FROM ai_projects WHERE id=?", (project_id,), for_update=True).fetchone()
            key = smart_edit_service.document_id(project_id, OWNER, sequence)
            row = conn.execute(
                "SELECT * FROM ai_smart_edit_documents WHERE id=? AND owner_user_id=?",
                (key, OWNER), for_update=True,
            ).fetchone()
            document = validate_document(json.loads(row["document_json"]) if row else empty_document())
            revision = int(row["revision"]) if row else 0
            fps = document["settings"]["fps"]
            begin = round(_text_number(start, "开始时间", 0, 1800) * fps) / fps
            length = max(1, round(_text_number(duration, "时长", 1 / fps, 1800) * fps)) / fps
            if begin + length > 1800 + .001:
                raise ValueError("文字片段超出 30 分钟时间线")
            track = style["track"]
            occupied = sorted(
                (clip["start"], clip["start"] + clip["duration"])
                for clip in document["clips"] if clip["track"] == track
            )
            for used_start, used_end in occupied:
                if begin < used_end - 1e-6 and begin + length > used_start + 1e-6:
                    raise ValueError(
                        f"{style['label']}轨 {used_start:.2f}–{used_end:.2f} 秒已有内容，"
                        "请换一个开始时间或先调整已有文字"
                    )
            clip = {
                "id": uuid.uuid4().hex, "track": track, "start": begin, "duration": length,
                "in_point": 0, "speed": 1, "volume": 1, "muted": False, "opacity": 1,
                "scale": 1, "x": offset_x, "y": offset_y, "rotation": 0, "effect": "none",
                "fade_in": 0, "fade_out": 0, "text": value, "color": tone,
                "font_size": size, "origin": "manual",
            }
            document["clips"].append(clip)
            document = validate_document(document)
            new_revision, timestamp = revision + 1, now_str()
            if row:
                updated = conn.execute(
                    "UPDATE ai_smart_edit_documents SET document_json=?,revision=?,updated_at=?"
                    " WHERE id=? AND owner_user_id=? AND revision=?",
                    (dumps(document), new_revision, timestamp, key, OWNER, revision),
                )
                if updated.rowcount != 1:
                    raise AssistantConflict("时间线已变化，请重新读取后再添加文字")
            else:
                conn.execute(
                    "INSERT INTO ai_smart_edit_documents"
                    " (id,project_id,owner_user_id,sequence_id,revision,document_json,created_at,updated_at)"
                    " VALUES (?,?,?,?,?,?,?,?)",
                    (key, project_id, OWNER, sequence, new_revision, dumps(document), timestamp, timestamp),
                )
        return {
            "project_id": project_id, "sequence_id": sequence, "revision": new_revision,
            "clip": clip, "duration": timeline_duration(document), "clip_count": len(document["clips"]),
        }

    def create_export(self, project_id: str, owner: str, document: dict, quality: int,
                      output_dir: str | None = None, user: dict | None = None) -> dict:
        target = output_dir or str(self.preferences.export_dir())
        return self._original_create_export(project_id, owner, document, quality, target, LOCAL_USER)

    def _install_patches(self) -> None:
        self._patched = {
            name: getattr(smart_edit_service, name)
            for name in ("query_one", "execute_sql", "project_or_error", "project_sources", "download_asset", "create_export")
        }
        self._qiniu_get_config = QiniuService.__dict__["get_config"]
        smart_edit_service.query_one = self.query_one
        smart_edit_service.execute_sql = self.execute_sql
        smart_edit_service.project_or_error = self.project_or_error
        smart_edit_service.project_sources = self.project_sources
        smart_edit_service.download_asset = self.download_asset
        smart_edit_service.create_export = self.create_export
        QiniuService.get_config = classmethod(lambda cls: SimpleNamespace(available=False, enabled=False))

    def close(self) -> None:
        """Restore module-level adapters; used by tests and multi-app tooling."""
        for name, value in self._patched.items():
            setattr(smart_edit_service, name, value)
        QiniuService.get_config = self._qiniu_get_config
        config_module.settings = self._previous_settings
        if self._previous_asr_model_env is None:
            os.environ.pop(ASR_MODEL_ENV, None)
        else:
            os.environ[ASR_MODEL_ENV] = self._previous_asr_model_env

    # --- projects ---------------------------------------------------------
    @staticmethod
    def _clean_name(raw: str | None, fallback: str = "未命名剪辑") -> str:
        name = " ".join(str(raw or "").split()).strip()[:80]
        return name or fallback

    def project_row(self, project_id: str) -> dict[str, Any]:
        row = self.query_one("SELECT id, name, created_at, updated_at FROM ai_projects WHERE id = %s", (project_id,))
        if not row:
            raise ValueError("工程不存在")
        return row

    def _project_summary(self, row: dict[str, Any]) -> dict[str, Any]:
        document_row = self.query_one(
            "SELECT document_json, updated_at FROM ai_smart_edit_documents "
            "WHERE project_id = %s AND owner_user_id = %s AND sequence_id = %s",
            (row["id"], OWNER, MAIN_SEQUENCE),
        )
        issue = None
        document = None
        if document_row:
            try:
                document = json.loads(document_row["document_json"])
            except (TypeError, ValueError):
                issue = "工程文件损坏"
        assets = (document or {}).get("assets") or []
        clips = (document or {}).get("clips") or []
        cover = next(
            (asset.get("thumbnail") or asset.get("url") for asset in assets if asset.get("kind") == "image"),
            None,
        )
        duration = 0.0
        try:
            duration = round(timeline_duration(document), 2) if document else 0.0
        except (KeyError, TypeError, ValueError):
            issue = issue or "工程文件损坏"
        return {
            "id": row["id"],
            "name": row["name"],
            "created_at": row["created_at"],
            "updated_at": max(row["updated_at"], (document_row or {}).get("updated_at") or ""),
            "document_name": (document or {}).get("name") or f"{row['name']} · 剪辑",
            "duration": duration,
            "clip_count": len(clips),
            "asset_count": len(assets),
            "cover": cover,
            "issue": issue,
        }

    def get_project(self, project_id: str) -> dict[str, Any]:
        return self._project_summary(self.project_row(project_id))

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self.query_all("SELECT id, name, created_at, updated_at FROM ai_projects")
        projects = [self._project_summary(row) for row in rows]
        projects.sort(key=lambda item: (item["updated_at"], item["created_at"]), reverse=True)
        return projects

    def create_project(self, name: str | None) -> dict[str, Any]:
        project_id, timestamp = f"prj-{uuid.uuid4().hex[:16]}", now_str()
        with self.store.connection() as connection:
            connection.execute(
                "INSERT INTO ai_projects (id,name,created_at,updated_at) VALUES (?,?,?,?)",
                (project_id, self._clean_name(name), timestamp, timestamp),
            )
        return self._project_summary(self.project_row(project_id))

    def rename_project(self, project_id: str, name: str | None) -> dict[str, Any]:
        row = self.project_row(project_id)
        cleaned = self._clean_name(name, row["name"])
        timestamp = now_str()
        previous_default = f"{row['name']} · 剪辑"
        with self.store.connection() as connection:
            connection.execute("UPDATE ai_projects SET name=?, updated_at=? WHERE id=?", (cleaned, timestamp, project_id))
            document = connection.execute(
                "SELECT id, document_json FROM ai_smart_edit_documents WHERE project_id=? AND owner_user_id=? AND sequence_id=?",
                (project_id, OWNER, MAIN_SEQUENCE),
            ).fetchone()
            if document:
                try:
                    payload = json.loads(document["document_json"])
                except (TypeError, ValueError):
                    payload = None
                if payload and payload.get("name") in {previous_default, row["name"]}:
                    payload["name"] = f"{cleaned} · 剪辑"
                    connection.execute(
                        "UPDATE ai_smart_edit_documents SET document_json=?, updated_at=? WHERE id=?",
                        (json.dumps(payload, ensure_ascii=False), timestamp, document["id"]),
                    )
        return self._project_summary(self.project_row(project_id))

    def copy_project(self, project_id: str) -> dict[str, Any]:
        row = self.project_row(project_id)
        new_id, timestamp = f"prj-{uuid.uuid4().hex[:16]}", now_str()
        name = self._clean_name(f"{row['name']} 副本", row["name"])
        documents = self.query_all(
            "SELECT sequence_id, revision, document_json FROM ai_smart_edit_documents "
            "WHERE project_id = %s AND owner_user_id = %s AND sequence_id NOT LIKE 'export:%%'",
            (project_id, OWNER),
        )
        with self.store.connection() as connection:
            connection.execute(
                "INSERT INTO ai_projects (id,name,created_at,updated_at) VALUES (?,?,?,?)",
                (new_id, name, timestamp, timestamp),
            )
            for document in documents:
                try:
                    payload = json.loads(document["document_json"])
                except (TypeError, ValueError):
                    continue
                payload["name"] = f"{str(payload.get('name') or name)[:110]} 副本"[:120]
                document_id = smart_edit_service.document_id(new_id, OWNER, document["sequence_id"])
                connection.execute(
                    "INSERT INTO ai_smart_edit_documents "
                    "(id,project_id,owner_user_id,sequence_id,revision,document_json,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (document_id, new_id, OWNER, document["sequence_id"], max(1, int(document["revision"] or 1)),
                     json.dumps(payload, ensure_ascii=False), timestamp, timestamp),
                )
        return self._project_summary(self.project_row(new_id))

    def delete_project(self, project_id: str) -> dict[str, Any]:
        self.project_row(project_id)
        with self.store.connection() as connection:
            documents = [row["id"] for row in connection.execute(
                "SELECT id FROM ai_smart_edit_documents WHERE project_id=?", (project_id,)
            ).fetchall()]
            connection.execute("DELETE FROM ai_smart_edit_documents WHERE project_id=?", (project_id,))
            connection.execute("DELETE FROM ai_project_jobs WHERE project_id=?", (project_id,))
            connection.execute("DELETE FROM ai_assistant_project_locks WHERE project_id=?", (project_id,))
            if documents:
                placeholders = ",".join("?" for _ in documents)
                connection.execute(
                    f"DELETE FROM ai_assistant_records WHERE parent_id IN ({placeholders})",
                    tuple(documents),
                )
            connection.execute("DELETE FROM ai_projects WHERE id=?", (project_id,))
        return {"id": project_id, "deleted": True}

    # --- daemon lifecycle -------------------------------------------------
    def has_active_work(self) -> bool:
        job = self.query_one(
            "SELECT id FROM ai_project_jobs WHERE status IN ('queued', 'running') LIMIT 1"
        )
        if job:
            return True
        record = self.query_one(
            "SELECT id FROM ai_assistant_records WHERE kind = 'media_transcript' "
            "AND status IN ('queued', 'running') LIMIT 1"
        )
        return bool(record)

    # --- preferences and AI transcription --------------------------------
    def environment(self) -> dict[str, Any]:
        export_dir = self.preferences.export_dir()
        return {
            "app": APP_TITLE,
            "version": APP_VERSION,
            "data_dir": str(self.data_dir),
            "export_dir": str(export_dir),
            "default_export_dir": str(default_export_dir()),
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "ffprobe": bool(shutil.which("ffprobe")),
            "asr_model": self.preferences.asr_model(),
            "asr_model_default": DEFAULT_ASR_MODEL,
        }

    def update_preferences(self, *, export_dir: str | None = None, asr_model: str | None = None) -> dict[str, Any]:
        if export_dir is not None:
            self.preferences.set_export_dir(export_dir)
        if asr_model is not None:
            self.preferences.set_asr_model(asr_model)
        return self.environment()

    def llm_public(self) -> dict[str, Any]:
        public = self.llm.public_config()
        available, reason = self.llm.transcription_availability()
        public.update({
            "asr_model": self.preferences.asr_model(),
            "asr_model_default": DEFAULT_ASR_MODEL,
            "asr_available": available,
            "asr_unavailable_reason": reason,
        })
        return public

    def update_llm(self, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.store.get_llm_settings()
        values: dict[str, Any] = {
            "enabled": bool(payload.get("enabled", True)),
            "base_url": str(payload.get("base_url") or current["base_url"]).strip(),
            "model": str(payload.get("model") or current["model"]).strip(),
        }
        if "api_key" in payload:
            values["api_key"] = payload.get("api_key")
        self.llm.update(values)
        if payload.get("asr_model") is not None:
            self.preferences.set_asr_model(str(payload.get("asr_model")))
        return self.llm_public()

    def test_llm(self, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.store.get_llm_settings()
        base_url = str(payload.get("base_url") or current["base_url"]).strip().rstrip("/")
        same_endpoint = base_url == str(current["base_url"]).strip().rstrip("/")
        api_key = normalize_api_key(payload.get("api_key")) or (self.llm.api_key() if same_endpoint else None)
        if not api_key and is_local_base_url(base_url):
            api_key = "ollama"
        if not api_key:
            raise ValueError("测试连接需要填写 API Key")
        if not base_url:
            raise ValueError("Base URL 不能为空")
        catalog = OpenAICompatibleClient(base_url=base_url, api_key=api_key).list_model_catalog(
            free_only=False, timeout=20,
        )
        models = [str(item.get("id")) for item in catalog.get("models") or [] if item.get("id")]
        return {"ok": True, "count": len(models), "models": models[:20], "message": catalog.get("message")}
