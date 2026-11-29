"""任务域路由：AI 制作任务列表、事件、授权交互、续跑/停止，以及镜头返修与补下载任务。

路由体从 api.py 逐字搬入；共享的 library/runner/call 由 context 注入。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from .publication import CoverSource


class TaskPayload(BaseModel):
    projectId: str
    episode: str
    version: str
    target: str = 'review'
    coverSource: CoverSource = 'local'
    instruction: str = Field(default='', max_length=12000)
    agentId: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=255)


class ResumePayload(BaseModel):
    instruction: str = Field(default='', max_length=12000)
    model: str | None = Field(default=None, max_length=255)
    coverSource: CoverSource | None = None


class ReplyPayload(BaseModel):
    action: str = Field(pattern='^(accept|decline|cancel|answer)$')
    answers: dict[str, str] | None = None
    content: dict | None = None


class ModelCatalogPayload(BaseModel):
    agentId: str | None = Field(default=None, max_length=80)
    codexExe: str | None = Field(default=None, max_length=4096)
    agentExe: str | None = Field(default=None, max_length=4096)
    agentArgs: list[str] | None = Field(default=None, max_length=64)


class ShotRevisionPayload(BaseModel):
    instruction: str = Field(min_length=1, max_length=12000)


class DownloadPayload(BaseModel):
    version: str = Field(default='all', pattern=r'^(all|v\d{3,})$')
    fileId: str | None = Field(default=None, min_length=1, max_length=128)


def register(api: APIRouter, context):
    runner, call = context.runner, context.call

    @api.get('/ai/tasks')
    def tasks():
        return runner.tasks_for_ui()

    @api.post('/ai/tasks', status_code=201)
    def start_task(body: TaskPayload):
        return call(runner.start, body.projectId, body.episode, body.version, body.target, body.instruction, body.agentId, body.model, body.coverSource)

    @api.post('/projects/{project_id}/episodes/{episode}/shots/{file_id}/revise', status_code=201)
    def revise_shot(project_id: str, episode: str, file_id: str, body: ShotRevisionPayload):
        return call(runner.revise_shot, project_id, episode, file_id, body.instruction)

    @api.post('/projects/{project_id}/episodes/{episode}/download', status_code=201)
    def download_videos(project_id: str, episode: str, body: DownloadPayload):
        return call(runner.download_videos, project_id, episode, body.version, body.fileId)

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
        return call(runner.resume, task_id, body.instruction, body.model, body.coverSource)

    @api.post('/ai/tasks/{task_id}/stop')
    def stop(task_id: str):
        return call(runner.stop, task_id)

    @api.post('/ai/tasks/{task_id}/cleanup-session')
    def cleanup_session(task_id: str):
        return call(runner.cleanup_session, task_id)

    @api.post('/ai/models')
    def ai_models(body: ModelCatalogPayload):
        return call(runner.models, body.agentId, body.codexExe, body.agentExe, body.agentArgs)
