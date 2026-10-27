from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import APP_TITLE, APP_VERSION, LOCAL_USER
from .bootstrap import resolve_web_dir
from .engine import StandaloneEngine
from ..director_assistant.repository import AssistantConflict
from ..llm_client import LlmError
from ..media_studio.routers.smart_edit_router import register_smart_edit_routes
from ..media_studio.services.smart_edit_render import inspect_text_layout


class ProjectPayload(BaseModel):
    name: str = Field(min_length=1, max_length=80, description="工程名称")


class BatchImportPayload(BaseModel):
    sequence_id: str = Field(default="main", max_length=96, description="独立剪辑版固定为 main。")
    paths: list[str] = Field(min_length=1, max_length=200, description="按输入顺序引用的本机文件或文件夹绝对路径。")
    recursive: bool = Field(default=False, description="路径为文件夹时是否包含子目录中的素材。")


class AddTextPayload(BaseModel):
    sequence_id: str = Field(default="main", max_length=96, description="独立剪辑版固定为 main。")
    text: str = Field(min_length=1, max_length=1000, description="标题或字幕文字。")
    preset: str = Field(default="title", pattern="^(title|subtitle)$", description="title 写入标题轨，subtitle 写入字幕轨。")
    start: float = Field(default=0.0, ge=0, le=1800, description="开始时间（秒），自动对齐工程帧率。")
    duration: float = Field(default=3.0, gt=0, le=1800, description="持续时长（秒），自动对齐工程帧率。")
    font_size: float | None = Field(default=None, ge=16, le=200, description="留空使用预设字号。")
    color: str = Field(default="", max_length=7, description="留空使用预设颜色。")
    x: float = Field(default=0.0, ge=-100, le=100, description="横向位置百分比。")
    y: float | None = Field(default=None, ge=-100, le=100, description="留空使用预设纵向位置。")


class TextLayoutPayload(BaseModel):
    document: dict[str, Any]
    quality: int = Field(default=1080, description="与导出相同的画质：720 或 1080")


class PreferencesPayload(BaseModel):
    export_dir: str | None = Field(default=None, max_length=4096, description="导出的本机绝对目录；留空表示不修改。")
    asr_model: str | None = Field(default=None, max_length=255, description="OpenAI 兼容语音转写模型；留空恢复默认。")


class LlmPayload(BaseModel):
    enabled: bool = True
    base_url: str = Field(default="", max_length=2048)
    model: str | None = Field(default=None, max_length=255)
    api_key: str | None = Field(default=None, max_length=4096)
    asr_model: str | None = Field(default=None, max_length=255)


class LlmTestPayload(BaseModel):
    base_url: str = Field(default="", max_length=2048)
    api_key: str | None = Field(default=None, max_length=4096)


def _call(function: Callable, *args: Any, **kwargs: Any):
    try:
        return function(*args, **kwargs)
    except HTTPException:
        raise
    except AssistantConflict as error:
        raise HTTPException(409, str(error)) from error
    except (ValueError, LlmError, OSError) as error:
        raise HTTPException(400, str(error)) from error


def local_user() -> dict:
    return dict(LOCAL_USER)


def _mount_web(app: FastAPI, directory: Path) -> None:
    directory = directory.resolve()
    assets = directory / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="standalone-assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Not Found")
        target = (directory / path).resolve()
        if target != directory and directory not in target.parents:
            raise HTTPException(404, "Not Found")
        return FileResponse(target if target.is_file() else directory / "index.html")


def _stop_process(data_dir: Path, pid: int) -> None:
    info_path = data_dir / "daemon.json"
    try:
        info = json.loads(info_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        info = {}
    if info.get("pid") not in (None, pid):
        return
    info_path.unlink(missing_ok=True)
    os._exit(0)


def _start_idle_monitor(app: FastAPI, engine: StandaloneEngine, data_dir: Path, timeout: float) -> None:
    def monitor() -> None:
        interval = max(5.0, min(30.0, timeout / 2))
        while True:
            time.sleep(interval)
            if time.monotonic() - app.state.last_activity < timeout:
                continue
            try:
                if engine.has_active_work():
                    continue
            except Exception:
                continue
            time.sleep(1.0)
            if time.monotonic() - app.state.last_activity < timeout:
                continue
            _stop_process(data_dir, os.getpid())

    threading.Thread(target=monitor, name="daemon-idle-monitor", daemon=True).start()


def create_app(*, data_dir: Path | str | None = None, web_dir: Path | str | None = None,
               run_transcription_async: bool = True, idle_timeout: float = 0,
               configure_app: Callable | None = None) -> FastAPI:
    engine = StandaloneEngine(data_dir, run_transcription_async=run_transcription_async)
    data_dir = engine.data_dir
    app = FastAPI(
        title=APP_TITLE,
        version=APP_VERSION,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.engine = engine
    app.state.last_activity = time.monotonic()
    app.state.director_assistant = SimpleNamespace(
        editing=engine.editing,
        understanding=engine.understanding,
        transcription=engine.transcription,
    )

    @app.middleware("http")
    async def track_activity(request, call_next):
        app.state.last_activity = time.monotonic()
        return await call_next(request)

    @app.post("/api/daemon/shutdown", include_in_schema=False)
    def daemon_shutdown(force: bool = False):
        if not force and engine.has_active_work():
            raise HTTPException(409, "仍有导出或语音转写任务在运行；确认停止请使用 force=true")
        threading.Timer(0.3, _stop_process, args=(data_dir, os.getpid())).start()
        return {"status": "stopping", "pid": os.getpid()}

    if idle_timeout > 0:
        _start_idle_monitor(app, engine, data_dir, idle_timeout)

    @app.get("/api/health", tags=["本机服务"], summary="桌面端启动健康检查")
    def health():
        environment = engine.environment()
        return {
            "status": "ok",
            # Keep the editing-engine protocol compatible with local-drama-workflow.
            "app": "ZLY 智能剪辑" if hasattr(app.state, 'drama_library') else APP_TITLE,
            "product": APP_TITLE,
            "version": APP_VERSION,
            "ffmpeg": environment["ffmpeg"],
            "ffprobe": environment["ffprobe"],
            "data_dir": environment["data_dir"],
            "pid": os.getpid(),
            "editing_features": ["title_track", "caption_wrap_v2", "text_layout_preflight"],
        }

    @app.post("/api/standalone/text-layout", tags=["本机剪辑"], summary="使用实际导出字体检查标题和字幕排版")
    def text_layout(body: TextLayoutPayload):
        return _call(inspect_text_layout, body.document, body.quality)

    @app.get("/api/standalone/projects", tags=["本机工程"], summary="列出本机剪辑工程")
    def list_projects():
        return _call(engine.list_projects)

    @app.get("/api/standalone/projects/{project_id}", tags=["本机工程"], summary="读取本机剪辑工程摘要")
    def get_project(project_id: str):
        return _call(engine.get_project, project_id)

    @app.post("/api/standalone/projects", status_code=201, tags=["本机工程"], summary="新建本机剪辑工程")
    def create_project(body: ProjectPayload):
        return _call(engine.create_project, body.name)

    @app.patch("/api/standalone/projects/{project_id}", tags=["本机工程"], summary="重命名本机剪辑工程")
    def rename_project(project_id: str, body: ProjectPayload):
        return _call(engine.rename_project, project_id, body.name)

    @app.post("/api/standalone/projects/{project_id}/copy", status_code=201, tags=["本机工程"], summary="复制本机剪辑工程")
    def copy_project(project_id: str):
        return _call(engine.copy_project, project_id)

    @app.delete("/api/standalone/projects/{project_id}", tags=["本机工程"], summary="删除本机剪辑工程记录")
    def delete_project(project_id: str):
        return _call(engine.delete_project, project_id)

    @app.post("/api/standalone/projects/{project_id}/media", tags=["本机剪辑"], summary="按输入顺序批量引用本机素材")
    def import_media(project_id: str, body: BatchImportPayload):
        return _call(
            engine.import_media, project_id, body.paths,
            sequence=body.sequence_id, recursive=body.recursive,
        )

    @app.post("/api/standalone/projects/{project_id}/text", status_code=201, tags=["本机剪辑"], summary="向标题轨或字幕轨添加文字")
    def add_text(project_id: str, body: AddTextPayload):
        values = body.model_dump()
        sequence = values.pop("sequence_id")
        return _call(engine.add_text, project_id, sequence, **values)

    @app.get("/api/standalone/settings", tags=["本机设置"], summary="读取导出目录、FFmpeg 与语音转写状态")
    def read_settings():
        return _call(engine.environment)

    @app.put("/api/standalone/settings", tags=["本机设置"], summary="保存导出目录与语音转写模型")
    def update_settings(body: PreferencesPayload):
        return _call(engine.update_preferences, export_dir=body.export_dir, asr_model=body.asr_model)

    @app.get("/api/standalone/settings/llm", tags=["本机设置"], summary="读取 OpenAI 兼容语音转写服务配置")
    def read_llm():
        return _call(engine.llm_public)

    @app.put("/api/standalone/settings/llm", tags=["本机设置"], summary="保存语音转写服务配置")
    def update_llm(body: LlmPayload):
        return _call(engine.update_llm, body.model_dump())

    @app.post("/api/standalone/settings/llm/test", tags=["本机设置"], summary="测试语音转写服务连通性")
    def test_llm(body: LlmTestPayload):
        return _call(engine.test_llm, body.model_dump())

    register_smart_edit_routes(app, current_user=local_user, mutating_user=local_user)

    if configure_app is not None:
        configure_app(app, engine)

    directory = resolve_web_dir(web_dir)
    if directory:
        _mount_web(app, directory)
    else:
        @app.get("/", include_in_schema=False)
        def development_root():
            return {"app": APP_TITLE, "message": "前端开发服务器请访问 http://127.0.0.1:5174"}

    return app
