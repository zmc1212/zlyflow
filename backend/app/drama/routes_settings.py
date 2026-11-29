"""设置域路由：AI 执行器设置、封面生图设置、模型目录与发布账号登记。

路由体从 api.py 逐字搬入；共享的 library/runner/call 由 context 注入。
"""
from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field
from fastapi import Path as RoutePath

from . import browser_accounts


class AgentConnection(BaseModel):
    executable: str = Field(default='', max_length=4096)
    args: list[str] = Field(default_factory=list, max_length=64)
    model: str = Field(default='', max_length=255)


class AiSettings(BaseModel):
    codexExe: str = Field(default='', max_length=4096)
    skillPath: str = Field(default='', max_length=4096)
    model: str = Field(default='', max_length=255)
    fullAccess: bool | None = None
    agentId: str | None = Field(default=None, max_length=80)
    agentConfigs: dict[str, AgentConnection] | None = None
    tencentPublisherRoot: str = Field(default='', max_length=4096)
    expectedRevision: str = Field(default='', max_length=80)


class CoverImageSettings(BaseModel):
    expectedRevision: str = Field(default='', max_length=80)
    enabled: bool | None = None
    provider: str = Field(default='', max_length=40)
    baseUrl: str = Field(default='', max_length=4096)
    model: str = Field(default='', max_length=255)
    skillScript: str = Field(default='', max_length=4096)
    apiKey: str = Field(default='', max_length=4096)
    clearApiKey: bool = False


class CoverModelsPayload(BaseModel):
    provider: str = Field(default='', max_length=40)
    baseUrl: str = Field(default='', max_length=4096)
    apiKey: str = Field(default='', max_length=4096)


def register(api: APIRouter, context):
    library, runner, call = context.library, context.runner, context.call

    @api.get('/ai/settings')
    def ai_settings():
        return runner.settings()

    @api.put('/ai/settings')
    def save_ai_settings(body: AiSettings):
        return call(runner.save_settings, body.model_dump(exclude_none=True))

    @api.get('/ai/cover-image')
    def ai_cover_image():
        settings = runner.settings()
        return {**settings['coverImage'], 'revision': settings['revision']}

    @api.put('/ai/cover-image')
    def save_ai_cover_image(body: CoverImageSettings):
        return call(runner.save_cover_image_settings, body.model_dump(exclude_none=True))

    @api.post('/ai/cover-models')
    def ai_cover_models(body: CoverModelsPayload):
        return call(runner.cover_models, body.model_dump())

    @api.get('/ai/browser-accounts')
    def list_browser_accounts():
        return call(browser_accounts.list_accounts, library.data_dir)

    @api.post('/ai/browser-accounts/enroll')
    def begin_browser_account_enrollment():
        return call(browser_accounts.begin_enrollment, library.data_dir)

    @api.post('/ai/browser-accounts/enroll/{enrollment_id}/check')
    def check_browser_account_enrollment(enrollment_id: str = RoutePath(pattern=r'^[a-f0-9]{32}$')):
        return call(browser_accounts.poll_enrollment, library.data_dir, enrollment_id)

    @api.delete('/ai/browser-accounts/enroll/{enrollment_id}')
    def cancel_browser_account_enrollment(enrollment_id: str = RoutePath(pattern=r'^[a-f0-9]{32}$')):
        return call(browser_accounts.cancel_enrollment, library.data_dir, enrollment_id)

    @api.post('/ai/browser-accounts/import-legacy')
    def import_legacy_browser_account():
        return call(browser_accounts.import_legacy, library.data_dir)
