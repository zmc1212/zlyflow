"""资料库域路由：工作区、剧目、分集、选片、删除、封面生成与文件预览。

路由体从 api.py 逐字搬入；共享的 library/runner/call 由 context 注入。
"""
from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .library import TEXT, VIDEO, IMAGE
from .publication import CoverSource


class WorkspacePayload(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class ProjectPayload(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class SelectionPayload(BaseModel):
    revision: int = Field(ge=0)
    items: list[dict] = Field(max_length=200)


class ImportPayload(BaseModel):
    revision: int = Field(ge=0)


class DeleteEpisodesPayload(BaseModel):
    episodes: list[str] = Field(min_length=1, max_length=100)
    confirm: str = Field(default='', max_length=80)


class DeleteFinalsPayload(BaseModel):
    fileIds: list[str] = Field(min_length=1, max_length=100)
    confirm: str = Field(default='', max_length=80)


class FinalDeleteTarget(BaseModel):
    episode: str = Field(min_length=1, max_length=40)
    fileId: str = Field(min_length=1, max_length=128)


class DeleteProjectFinalsPayload(BaseModel):
    targets: list[FinalDeleteTarget] = Field(min_length=1, max_length=100)
    confirm: str = Field(default='', max_length=80)


class CoverGeneratePayload(BaseModel):
    version: str = Field(default='', max_length=20)
    source: Literal['script', 'video', 'manual'] | None = None
    scriptId: str = Field(default='', max_length=100)
    videoId: str = Field(default='', max_length=100)
    frameTime: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    title: str = Field(default='', max_length=80)
    prompt: str = Field(default='', max_length=12000)


class ProjectCoverPayload(BaseModel):
    scriptId: str = Field(default='', max_length=100)
    title: str = Field(default='', max_length=80)
    prompt: str = Field(default='', max_length=12000)


class CollectionCopyPayload(BaseModel):
    collectionName: str = Field(default='', max_length=40)
    variant: int = Field(default=0, ge=0, le=50)


def register(api: APIRouter, context):
    library, runner, call = context.library, context.runner, context.call
    engine = context.engine

    @api.get('/workspace')
    def workspace():
        return call(library.list_projects)

    @api.put('/workspace')
    def set_workspace(body: WorkspacePayload):
        return call(library.set_workspace, body.path)

    @api.get('/workspace/storage')
    def workspace_storage():
        return call(library.workspace_storage)

    @api.get('/projects/{project_id}')
    def project(project_id: str):
        return call(library.project_detail, project_id)

    @api.post('/projects', status_code=201)
    def create_project(body: ProjectPayload):
        return call(library.create_project, body.name)

    @api.delete('/projects/{project_id}')
    def delete_project(project_id: str, confirm: str = ''):
        return call(runner.delete_project, project_id, confirm)

    @api.post('/projects/{project_id}/rename')
    def rename_project(project_id: str, body: ProjectPayload):
        return call(runner.rename_project, project_id, body.name)

    @api.get('/projects/{project_id}/episodes/{episode}')
    def episode(project_id: str, episode: str):
        return call(library.episode, project_id, episode)

    @api.put('/projects/{project_id}/episodes/{episode}/selection')
    def selection(project_id: str, episode: str, body: SelectionPayload):
        return call(library.save_selection, project_id, episode, body.revision, body.items)

    @api.post('/projects/{project_id}/episodes/{episode}/edit')
    def edit(project_id: str, episode: str, body: ImportPayload):
        return call(library.import_selection, project_id, episode, body.revision, engine)

    @api.delete('/projects/{project_id}/episodes/{episode}/videos/{file_id}')
    def delete_video(project_id: str, episode: str, file_id: str):
        return call(runner.delete_video, project_id, episode, file_id)

    @api.post('/projects/{project_id}/episodes/{episode}/videos/delete')
    def delete_finals(project_id: str, episode: str, body: DeleteFinalsPayload):
        return call(runner.delete_finals, project_id, episode, body.fileIds, body.confirm)

    @api.post('/projects/{project_id}/finals/delete')
    def delete_project_finals(project_id: str, body: DeleteProjectFinalsPayload):
        return call(runner.delete_project_finals, project_id,
                    [target.model_dump() for target in body.targets], body.confirm)

    @api.delete('/projects/{project_id}/episodes/{episode}')
    def delete_episode(project_id: str, episode: str, confirm: str = ''):
        return call(runner.delete_episode, project_id, episode, confirm)

    @api.post('/projects/{project_id}/episodes/delete')
    def delete_episodes(project_id: str, body: DeleteEpisodesPayload):
        return call(runner.delete_episodes, project_id, body.episodes, body.confirm)

    @api.get('/projects/{project_id}/episodes/{episode}/cover-context')
    def cover_context(project_id: str, episode: str, scriptId: str = '', version: str = ''):
        return call(runner.cover_context, project_id, episode, scriptId, version)

    @api.post('/projects/{project_id}/episodes/{episode}/cover', status_code=201)
    def generate_cover(project_id: str, episode: str, body: CoverGeneratePayload):
        return call(runner.generate_cover, project_id, episode, body.model_dump())

    @api.get('/projects/{project_id}/cover-context')
    def project_cover_context(project_id: str, scriptId: str = ''):
        return call(runner.project_cover_context, project_id, scriptId)

    @api.post('/projects/{project_id}/cover', status_code=201)
    def generate_project_cover(project_id: str, body: ProjectCoverPayload):
        return call(runner.generate_project_cover, project_id, body.model_dump())

    @api.get('/projects/{project_id}/collection-copy')
    def collection_copy_context(project_id: str):
        return call(runner.collection_copy_context, project_id)

    @api.post('/projects/{project_id}/collection-copy')
    def generate_collection_copy(project_id: str, body: CollectionCopyPayload):
        return call(runner.generate_collection_copy, project_id, body.model_dump())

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
