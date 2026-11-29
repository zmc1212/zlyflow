"""发布域路由：成片审看与发布、管理器 Chrome 发布、视频号、抖音图文、定时发布与发布队列交互。

路由体从 api.py 逐字搬入；共享的 library/runner/call 由 context 注入。
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from .photo_post import MAX_IMAGE_BYTES
from .publication import CoverSource


class MarkPublishedPayload(BaseModel):
    version: str = Field(pattern=r'^v\d{3,}$')
    expectedUpdatedAt: str = Field(min_length=1, max_length=80)
    url: str = Field(default='', max_length=2048)
    note: str = Field(default='', max_length=2000)


class PublicationHandoffPayload(BaseModel):
    expectedUpdatedAt: str = Field(min_length=1, max_length=80)
    sessionId: str = Field(min_length=1, max_length=80)


class ScheduleEntry(BaseModel):
    episode: str = Field(min_length=1, max_length=40)
    version: str = Field(pattern=r'^v\d{3,}$')
    publishAt: str = Field(min_length=1, max_length=80)
    account: str = Field(default='', max_length=80)


class PublishSchedulesPayload(BaseModel):
    projectId: str
    entries: list[ScheduleEntry] = Field(min_length=1, max_length=100)
    instruction: str = Field(default='', max_length=12000)
    agentId: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=255)
    coverSource: CoverSource = 'local'
    publishChannel: Literal['agent', 'manager'] = 'agent'
    autoPublish: bool = True


class ReschedulePayload(BaseModel):
    publishAt: str = Field(min_length=1, max_length=80)
    expectedPublishAt: str = Field(min_length=1, max_length=80)


class ReviewFinalPayload(BaseModel):
    workflowSha256: str = Field(default='', pattern=r'^$|^[a-f0-9]{64}$')
    sha256: str = Field(default='', pattern=r'^$|^[a-f0-9]{64}$')


class PublishFinalPayload(BaseModel):
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    coverSource: CoverSource = 'local'
    account: str = Field(default='', max_length=80)


class ManagerPublishPayload(BaseModel):
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    coverSource: CoverSource = 'douyin_recommended'
    autoPublish: bool = True
    account: str = Field(default='', max_length=80)


class TencentPublishPayload(BaseModel):
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    account: str = Field(default='wechat_channels', max_length=80)
    draft: bool = False
    headed: bool = True
    coverSource: CoverSource = 'local'


class TencentLoginPayload(BaseModel):
    account: str = Field(default='wechat_channels', max_length=80)


class BrowserChannelPayload(BaseModel):
    account: str = Field(default='', max_length=80)


class BrowserTaskActionPayload(BaseModel):
    expectedUpdatedAt: str = Field(min_length=1, max_length=80)


class FillCopyPayload(BrowserTaskActionPayload):
    pass


class BrowserAbandonPayload(BrowserTaskActionPayload):
    reason: str = Field(default='', max_length=300)


class PhotoImagePayload(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    caption: str = Field(default='', max_length=200)


class PhotoPostPayload(BaseModel):
    revision: int = Field(ge=0)
    scriptId: str = Field(default='', max_length=100)
    title: str = Field(default='', max_length=60)
    description: str = Field(default='', max_length=1500)
    tags: list[str] = Field(default_factory=list, max_length=10)
    images: list[PhotoImagePayload] = Field(default_factory=list, max_length=35)
    collection: str = Field(default='', max_length=40)
    declaration: str = Field(default='', max_length=40)
    account: str = Field(default='', max_length=80)


class PhotoPreparePayload(BaseModel):
    revision: int = Field(ge=0)
    account: str = Field(default='', max_length=80)
    autoPublish: bool = False


class PhotoConfirmPayload(BaseModel):
    revision: int = Field(ge=0)


class PhotoAbandonPayload(BaseModel):
    expectedUpdatedAt: str = Field(default='', max_length=80)


def register(api: APIRouter, context):
    runner, call = context.runner, context.call

    @api.post('/projects/{project_id}/episodes/{episode}/finals/{file_id}/review')
    def review_final(project_id: str, episode: str, file_id: str, body: ReviewFinalPayload):
        return call(runner.review_final, project_id, episode, file_id, body.workflowSha256, body.sha256)

    @api.post('/projects/{project_id}/episodes/{episode}/finals/{file_id}/publish', status_code=201)
    def publish_reviewed_final(project_id: str, episode: str, file_id: str, body: PublishFinalPayload):
        return call(runner.publish_reviewed_final, project_id, episode, file_id, body.sha256, body.coverSource, body.account)

    @api.post('/projects/{project_id}/episodes/{episode}/finals/{file_id}/publish-manager', status_code=201)
    def publish_final_with_manager(project_id: str, episode: str, file_id: str, body: ManagerPublishPayload):
        return call(runner.publish_final_with_manager, project_id, episode, file_id, body.sha256,
                    body.coverSource, body.autoPublish, body.account)

    @api.get('/projects/{project_id}/episodes/{episode}/finals/{file_id}/tencent-status')
    def tencent_channel_status(project_id: str, episode: str, file_id: str,
                               account: str = 'wechat_channels', check: bool = False):
        return call(runner.tencent_channel_status, project_id, episode, file_id, account, check)

    @api.post('/projects/{project_id}/episodes/{episode}/finals/{file_id}/tencent-login')
    def start_tencent_login(project_id: str, episode: str, file_id: str, body: TencentLoginPayload):
        return call(runner.start_tencent_login, project_id, episode, file_id, body.account)

    @api.post('/projects/{project_id}/episodes/{episode}/finals/{file_id}/publish-tencent', status_code=201)
    def publish_final_to_tencent(project_id: str, episode: str, file_id: str, body: TencentPublishPayload):
        return call(runner.publish_final_to_tencent, project_id, episode, file_id, body.sha256,
                    body.account, body.draft, body.headed, body.coverSource)

    @api.get('/ai/browser-channel')
    def browser_channel(account: str = Query(default='', max_length=80)):
        return call(runner.browser_channel_status, account)

    @api.post('/ai/browser-channel/launch')
    def launch_browser_channel(body: BrowserChannelPayload | None = None):
        return call(runner.launch_browser_channel, body.account if body else '')

    @api.post('/ai/tasks/{task_id}/browser-prepare')
    def browser_prepare(task_id: str, body: BrowserTaskActionPayload):
        return call(runner.browser_prepare, task_id, body.expectedUpdatedAt)

    @api.post('/ai/tasks/{task_id}/browser-confirm')
    def browser_confirm(task_id: str, body: BrowserTaskActionPayload):
        return call(runner.browser_confirm, task_id, body.expectedUpdatedAt)

    @api.post('/ai/tasks/{task_id}/browser-abandon')
    def browser_abandon(task_id: str, body: BrowserAbandonPayload):
        return call(runner.browser_abandon, task_id, body.expectedUpdatedAt, body.reason)

    @api.post('/ai/tasks/{task_id}/fill-copy')
    def fill_copy(task_id: str, body: FillCopyPayload):
        return call(runner.fill_copy, task_id, body.expectedUpdatedAt)

    @api.get('/projects/{project_id}/publish-options')
    def publish_options(project_id: str, coverSource: CoverSource = 'local'):
        return call(runner.publish_options, project_id, coverSource)

    @api.post('/ai/publish-schedules', status_code=201)
    def create_publish_schedules(body: PublishSchedulesPayload):
        return call(runner.create_publish_schedules, body.projectId, [entry.model_dump() for entry in body.entries],
                    body.instruction, body.agentId, body.model, body.coverSource,
                    body.publishChannel, body.autoPublish)

    @api.post('/ai/tasks/{task_id}/manager-publish')
    def use_manager_publication(task_id: str, body: BrowserTaskActionPayload):
        return call(runner.use_manager_publication, task_id, body.expectedUpdatedAt)

    @api.put('/ai/tasks/{task_id}/schedule')
    def reschedule_publish(task_id: str, body: ReschedulePayload):
        return call(runner.reschedule_publish, task_id, body.publishAt, body.expectedPublishAt)

    @api.get('/ai/tasks/{task_id}/publication-handoff')
    def publication_handoff(task_id: str):
        return call(runner.publication_handoff, task_id)

    @api.post('/ai/tasks/{task_id}/publication-handoff')
    def open_publication_handoff(task_id: str, body: PublicationHandoffPayload):
        return call(runner.open_publication_handoff, task_id, body.expectedUpdatedAt, body.sessionId)

    @api.post('/ai/tasks/{task_id}/mark-published')
    def mark_published(task_id: str, body: MarkPublishedPayload):
        return call(runner.mark_published, task_id, body.version, body.expectedUpdatedAt, body.url, body.note)

    @api.post('/ai/tasks/{task_id}/discard-publication')
    def discard_publication(task_id: str, body: MarkPublishedPayload):
        return call(runner.discard_publication, task_id, body.version, body.expectedUpdatedAt, body.note)

    @api.get('/projects/{project_id}/episodes/{episode}/photo-post')
    def photo_post(project_id: str, episode: str, scriptId: str = ''):
        return call(runner.photo_post_context, project_id, episode, scriptId)

    @api.put('/projects/{project_id}/episodes/{episode}/photo-post')
    def save_photo_post(project_id: str, episode: str, body: PhotoPostPayload):
        return call(runner.save_photo_post, project_id, episode, body.model_dump())

    @api.post('/projects/{project_id}/episodes/{episode}/photo-post/images', status_code=201)
    async def upload_photo_image(project_id: str, episode: str, file: UploadFile = File(...)):
        try:
            data = await file.read(MAX_IMAGE_BYTES + 1)
        except Exception as error:
            raise HTTPException(400, f'读取上传图片失败：{error}') from error
        return call(runner.upload_photo_image, project_id, episode, file.filename or '',
                    file.content_type or '', data)

    @api.post('/projects/{project_id}/episodes/{episode}/photo-post/folder')
    def photo_post_folder(project_id: str, episode: str):
        return call(runner.photo_post_folder, project_id, episode)

    @api.post('/projects/{project_id}/episodes/{episode}/photo-post/prepare')
    def prepare_photo_post(project_id: str, episode: str, body: PhotoPreparePayload):
        return call(lambda: runner.prepare_photo_post(
            project_id, episode, body.revision, account=body.account, auto_publish=body.autoPublish))

    @api.post('/projects/{project_id}/episodes/{episode}/photo-post/confirm')
    def confirm_photo_post(project_id: str, episode: str, body: PhotoConfirmPayload):
        return call(runner.confirm_photo_post, project_id, episode, body.revision)

    @api.post('/projects/{project_id}/episodes/{episode}/photo-post/abandon')
    def abandon_photo_post(project_id: str, episode: str, body: PhotoAbandonPayload):
        return call(runner.abandon_photo_post, project_id, episode, body.expectedUpdatedAt)
