from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .library import Library, TEXT, VIDEO, IMAGE
from .runner import WorkflowRunner


class WorkspacePayload(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class ProjectPayload(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class SelectionPayload(BaseModel):
    revision: int = Field(ge=0)
    items: list[dict] = Field(max_length=200)


class ImportPayload(BaseModel):
    revision: int = Field(ge=0)


class TaskPayload(BaseModel):
    projectId: str
    episode: str
    version: str
    target: str = 'review'
    instruction: str = Field(default='', max_length=12000)


class ResumePayload(BaseModel):
    instruction: str = Field(default='', max_length=12000)


class ReplyPayload(BaseModel):
    action: str = Field(pattern='^(accept|decline|cancel|answer)$')
    answers: dict[str, str] | None = None
    content: dict | None = None


class AiSettings(BaseModel):
    codexExe: str = Field(default='', max_length=4096)
    skillPath: str = Field(default='', max_length=4096)
    model: str = Field(default='', max_length=255)


def register(app, engine):
    library = Library(engine.data_dir)
    runner = WorkflowRunner(library)
    app.state.drama_library = library
    app.state.drama_runner = runner
    active = engine.has_active_work
    engine.has_active_work = lambda: active() or runner.has_active_work()
    api = APIRouter(prefix='/api/drama')

    @app.middleware('http')
    async def local_origin(request: Request, call_next):
        origin = request.headers.get('origin')
        if request.url.path.startswith('/api/') and origin:
            parsed = urlsplit(origin)
            if parsed.hostname not in {'127.0.0.1', 'localhost', 'testserver'} or parsed.netloc != request.headers.get('host'):
                return JSONResponse({'detail': '本机接口拒绝跨站请求'}, status_code=403)
        if request.headers.get('host', '').split(':')[0] not in {'127.0.0.1', 'localhost', 'testserver'}:
            return JSONResponse({'detail': '仅允许本机访问'}, status_code=403)
        return await call_next(request)

    def call(fn, *args):
        try:
            return fn(*args)
        except FileExistsError as error:
            raise HTTPException(409, str(error)) from error
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error

    @api.get('/workspace')
    def workspace():
        return call(library.list_projects)

    @api.put('/workspace')
    def set_workspace(body: WorkspacePayload):
        return call(library.set_workspace, body.path)

    @api.get('/projects/{project_id}')
    def project(project_id: str):
        return call(library.project_detail, project_id)

    @api.post('/projects', status_code=201)
    def create_project(body: ProjectPayload):
        return call(library.create_project, body.name)

    @api.get('/projects/{project_id}/episodes/{episode}')
    def episode(project_id: str, episode: str):
        return call(library.episode, project_id, episode)

    @api.put('/projects/{project_id}/episodes/{episode}/selection')
    def selection(project_id: str, episode: str, body: SelectionPayload):
        return call(library.save_selection, project_id, episode, body.revision, body.items)

    @api.post('/projects/{project_id}/episodes/{episode}/edit')
    def edit(project_id: str, episode: str, body: ImportPayload):
        return call(library.import_selection, project_id, episode, body.revision, engine)

    @api.get('/files/{file_id}/text')
    def text(file_id: str):
        path = call(library.file, file_id)
        if path.suffix.lower() not in TEXT or path.stat().st_size > 4 * 1024 * 1024:
            raise HTTPException(400, '文件不支持文本预览或超过 4 MB，请在本机打开')
        try:
            content = path.read_text(encoding='utf-8-sig')
        except UnicodeError as error:
            raise HTTPException(400, '文件不是 UTF-8 文本，请在本机打开') from error
        if path.suffix == '.json':
            try:
                content = json.dumps(json.loads(content), ensure_ascii=False, indent=2)
            except ValueError:
                pass
        return {'content': content, 'format': path.suffix[1:]}

    @api.get('/files/{file_id}/media')
    def media(file_id: str):
        path = call(library.file, file_id)
        if path.suffix.lower() not in VIDEO | IMAGE:
            raise HTTPException(400, '不支持的媒体格式')
        return FileResponse(path)

    @api.get('/ai/settings')
    def ai_settings():
        return runner.settings()

    @api.put('/ai/settings')
    def save_ai_settings(body: AiSettings):
        return call(runner.save_settings, body.model_dump())

    @api.get('/ai/tasks')
    def tasks():
        return runner.list_tasks()

    @api.post('/ai/tasks', status_code=201)
    def start_task(body: TaskPayload):
        return call(runner.start, body.projectId, body.episode, body.version, body.target, body.instruction)

    @api.get('/ai/tasks/{task_id}/events')
    def events(task_id: str, after: int = 0):
        return call(runner.events, task_id, after)

    @api.get('/ai/tasks/{task_id}/requests')
    def pending_requests(task_id: str):
        return call(runner.pending_requests, task_id)

    @api.post('/ai/tasks/{task_id}/requests/{request_id}/reply')
    def reply_request(task_id: str, request_id: str, body: ReplyPayload):
        return call(runner.reply_request, task_id, request_id, body.action, body.answers, body.content)

    @api.post('/ai/tasks/{task_id}/resume')
    def resume(task_id: str, body: ResumePayload):
        return call(runner.resume, task_id, body.instruction)

    @api.post('/ai/tasks/{task_id}/stop')
    def stop(task_id: str):
        return call(runner.stop, task_id)

    app.include_router(api)
