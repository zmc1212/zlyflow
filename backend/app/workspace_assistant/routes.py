from __future__ import annotations

import asyncio
import json
import mimetypes
from typing import Any, Callable

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse

from ..director_assistant.knowledge import MAX_UPLOAD
from ..director_assistant.repository import AssistantConflict, AssistantNotFound
from ..storage import CreditInsufficientError
from .protocol import MessageCreate
from .service import APP, TERMINAL, WorkspaceAssistantService
from .skill_package import MAX_PACKAGE_BYTES, MAX_FILES, SkillPackageError


def register_workspace_assistant_routes(app: Any, *, current_user: Callable, mutating_user: Callable):
    router = APIRouter(prefix="/api/workspace-assistant", tags=["创作空间"])

    def service() -> WorkspaceAssistantService:
        return app.state.workspace_assistant

    def call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except AssistantNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except AssistantConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except CreditInsufficientError as exc:
            raise HTTPException(402, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    def manages_platform(user: dict) -> bool:
        return str(user.get("role") or "") in {"admin", "super_admin"}

    def workspace_resource(user: dict, resource_id: str) -> dict:
        resource = call(service().repo.get, user["id"], resource_id, "resource", shared=True)
        if resource.get("app") != APP:
            raise HTTPException(404, "资源不存在或不属于创作空间")
        return resource

    def manage_resource(user: dict, resource_id: str) -> tuple[dict, bool]:
        resource = workspace_resource(user, resource_id)
        if resource.get("builtin"):
            raise HTTPException(403, "内置资源不可修改")
        platform = bool(resource.get("platform"))
        if platform and not manages_platform(user):
            raise HTTPException(403, "需要管理员权限")
        return resource, platform

    @router.get("/catalog", summary="读取创作空间资源、知识库及可选模型")
    def catalog(user: dict = Depends(current_user)):
        return call(service().catalog, user["id"], can_manage_platform=manages_platform(user))

    @router.get("/sessions", summary="读取当前账号的创作空间历史会话")
    def sessions(user: dict = Depends(current_user)):
        return call(service().list_sessions, user["id"])

    @router.post("/sessions", status_code=201, summary="创建创作空间会话")
    def create_session(payload: dict, user: dict = Depends(mutating_user)):
        return call(service().create_session, user["id"], payload)

    @router.get("/sessions/{sid}", summary="读取会话、消息与运行状态")
    def detail(sid: str, user: dict = Depends(current_user)):
        return call(service().detail, user["id"], sid)

    @router.get("/sessions/{sid}/trajectory", summary="读取会话的 append-only 运行轨迹")
    def trajectory(
        sid: str,
        since: int = Query(0, ge=0, description="只返回该事件序号之后的事件；0 表示从头或从尾部开始。"),
        limit: int = Query(500, ge=1, le=2000, description="本次最多返回的事件条数。"),
        tail: bool = Query(True, description="未指定 since 时返回最近的事件，而不是最早的事件。"),
        user: dict = Depends(current_user),
    ):
        return call(service().trajectory, user["id"], sid, since, limit, tail)

    @router.post("/sessions/{sid}/fork", status_code=201, summary="从指定回复分支或重放会话")
    def fork_session(sid: str, payload: dict, user: dict = Depends(mutating_user)):
        return call(service().fork_session, user["id"], sid, payload)

    @router.patch("/sessions/{sid}", summary="更新会话选择或名称")
    def update_session(sid: str, payload: dict, user: dict = Depends(mutating_user)):
        return call(service().update_session, user["id"], sid, payload)

    @router.delete("/sessions/{sid}", summary="删除创作空间会话")
    def delete_session(sid: str, user: dict = Depends(mutating_user)):
        return call(service().delete_session, user["id"], sid)

    @router.post("/sessions/{sid}/messages", status_code=202, summary="发送消息或提交澄清问题答案")
    def send(sid: str, payload: MessageCreate, user: dict = Depends(mutating_user)):
        return call(service().send, user["id"], sid, payload.model_dump())

    @router.get("/runs/{rid}", summary="读取本轮运行状态")
    def get_run(rid: str, user: dict = Depends(current_user)):
        return call(service().repo.get, user["id"], rid, "ws_run")

    @router.post("/runs/{rid}/cancel", summary="停止当前回复")
    def cancel(rid: str, user: dict = Depends(mutating_user)):
        return call(service().cancel, user["id"], rid)

    @router.post("/runs/{rid}/retry", status_code=202, summary="重试中断的回复")
    def retry(rid: str, payload: dict, user: dict = Depends(mutating_user)):
        key = str(payload.get("client_message_id") or "")
        if not 8 <= len(key) <= 96:
            raise HTTPException(400, "请提供有效的提交标识")
        return call(service().retry, user["id"], rid, key)

    @router.post("/sessions/{sid}/messages/{mid}/feedback", summary="给助手消息点赞或点踩")
    def feedback(sid: str, mid: str, payload: dict, user: dict = Depends(mutating_user)):
        return call(service().feedback, user["id"], sid, mid, payload.get("value"))

    @router.get("/search", summary="搜索历史对话标题与消息内容")
    def search(
        q: str = Query("", max_length=100, description="搜索关键词，匹配会话标题、消息正文与附件文本。"),
        user: dict = Depends(current_user),
    ):
        return call(service().search_sessions, user["id"], q)

    @router.post("/attachments", status_code=201, summary="上传对话附件")
    async def upload_attachment(file: UploadFile = File(...), user: dict = Depends(mutating_user)):
        content = await file.read(MAX_UPLOAD + 1)
        if len(content) > MAX_UPLOAD:
            raise HTTPException(400, "单个附件最大 20MB")
        return call(service().upload_attachment, user["id"], file.filename or "", content)

    @router.get("/attachments/{attachment_id}", summary="读取对话附件")
    def get_attachment(attachment_id: str, user: dict = Depends(current_user)):
        record, path = call(service().attachment_path, user["id"], attachment_id)
        media_type = mimetypes.guess_type(str(record.get("name") or ""))[0] or "application/octet-stream"
        return FileResponse(path, media_type=media_type, filename=str(record.get("name") or "attachment"),
                            content_disposition_type="inline")

    @router.get("/runs/{rid}/events", summary="订阅可恢复的回复事件")
    async def events(rid: str, request: Request, since: int = 0, user: dict = Depends(current_user)):
        call(service().repo.get, user["id"], rid, "ws_run")
        try:
            cursor = max(0, since, int(request.headers.get("last-event-id") or 0))
        except ValueError:
            raise HTTPException(400, "事件序号无效") from None

        async def stream():
            nonlocal cursor
            idle = 0
            while not await request.is_disconnected():
                batch = await asyncio.to_thread(service().repo.events, user["id"], rid, cursor, kind="ws_run")
                for event in batch:
                    cursor = event["seq"]
                    yield f"id: {cursor}\nevent: {event['event']}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                run = await asyncio.to_thread(service().repo.get, user["id"], rid, "ws_run")
                if run["status"] in TERMINAL and len(batch) < 200:
                    yield f"event: terminal\ndata: {json.dumps({'status': run['status']})}\n\n"
                    return
                idle += 1
                if idle % 30 == 0:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(.35)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.post("/resources", status_code=201, summary="创建个人或平台 Skill/专家")
    def create_resource(payload: dict, user: dict = Depends(mutating_user)):
        scope = str(payload.get("scope") or "personal")
        if scope not in {"personal", "platform"}:
            raise HTTPException(400, "资源范围无效")
        if scope == "platform":
            if not manages_platform(user):
                raise HTTPException(403, "需要管理员权限")
            return call(service().save_resource, "", payload, platform=True)
        return call(service().save_resource, user["id"], payload)

    @router.put("/resources/{resource_id}", summary="编辑资源并创建新版本")
    def update_resource(resource_id: str, payload: dict, user: dict = Depends(mutating_user)):
        _, platform = manage_resource(user, resource_id)
        return call(service().save_resource, "" if platform else user["id"], payload,
                    resource_id=resource_id, platform=platform)

    @router.delete("/resources/{resource_id}", summary="删除资源并保留历史引用")
    def delete_resource(resource_id: str, user: dict = Depends(mutating_user)):
        resource, platform = manage_resource(user, resource_id)
        return call(service().repo.update, "" if platform else user["id"], resource, {}, status="deleted")

    @router.put("/resources/{resource_id}/favorite", summary="收藏或取消收藏资源")
    def favorite(resource_id: str, payload: dict, user: dict = Depends(mutating_user)):
        workspace_resource(user, resource_id)
        call(service().resources.favorite, user["id"], resource_id, bool(payload.get("enabled")))
        return {"status": "ok"}

    @router.post("/resources/{resource_id}/duplicate", status_code=201, summary="复制为个人资源")
    def duplicate_resource(resource_id: str, user: dict = Depends(mutating_user)):
        workspace_resource(user, resource_id)
        return call(service().duplicate_resource, user["id"], resource_id)

    @router.post("/resources/import-preview", summary="预览 Markdown 或 ZIP Skill 包")
    async def import_preview(file: UploadFile = File(...), user: dict = Depends(mutating_user)):
        content = await file.read(MAX_PACKAGE_BYTES + 1)
        if len(content) > MAX_PACKAGE_BYTES:
            raise HTTPException(400, "Skill 包最大 40MB")
        return call(service().preview_import, file.filename or "", content)

    @router.post("/resources/import-package", summary="预览文件夹上传的 Skill 包")
    async def import_package(paths: str = Form(""), files: list[UploadFile] = File(...), user: dict = Depends(mutating_user)):
        if not files:
            raise HTTPException(400, "请选择 Skill 文件夹")
        if len(files) > MAX_FILES:
            raise HTTPException(400, f"Skill 包最多 {MAX_FILES} 个文件")
        try:
            path_list = json.loads(paths) if paths else []
        except ValueError as error:
            raise HTTPException(400, "文件路径清单格式无效") from error
        if not isinstance(path_list, list) or len(path_list) != len(files):
            raise HTTPException(400, "文件路径清单与文件数量不一致")
        entries: list[tuple[str, bytes]] = []
        total = 0
        for path, upload in zip(path_list, files):
            data = await upload.read(MAX_PACKAGE_BYTES + 1)
            total += len(data)
            if total > MAX_PACKAGE_BYTES:
                raise HTTPException(400, "Skill 文件夹最大 40MB")
            entries.append((str(path), data))
        try:
            return service().preview_package(entries)
        except SkillPackageError as exc:
            raise HTTPException(400, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get("/resources/{resource_id}/export", summary="导出完整 Skill 包")
    def export_resource(resource_id: str, user: dict = Depends(current_user)):
        workspace_resource(user, resource_id)
        data = call(service().export_resource, user["id"], resource_id)
        return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="skill.zip"'})

    @router.post("/knowledge", status_code=201, summary="创建个人知识库")
    def create_knowledge(payload: dict, user: dict = Depends(mutating_user)):
        name = str(payload.get("name") or "").strip()
        if not name or len(name) > 100:
            raise HTTPException(400, "知识库名称需为1–100字")
        return call(service().create_knowledge, user["id"], name, str(payload.get("description") or ""))

    @router.delete("/knowledge/{kid}", summary="删除个人知识库并保留历史引用")
    def delete_knowledge(kid: str, user: dict = Depends(mutating_user)):
        return call(service().delete_knowledge, user["id"], kid)

    @router.post("/knowledge/{kid}/documents", status_code=202, summary="上传并解析知识库资料")
    async def upload_knowledge(kid: str, file: UploadFile = File(...), user: dict = Depends(mutating_user)):
        call(service().knowledge_record, user["id"], kid)
        content = await file.read(MAX_UPLOAD + 1)
        return call(service().knowledge.upload, user["id"], kid, file.filename or "", content)

    @router.post("/knowledge/documents/{did}/retry", status_code=202, summary="重试失败的文档解析")
    def retry_document(did: str, user: dict = Depends(mutating_user)):
        doc = call(service().repo.get, user["id"], did, "knowledge_document")
        call(service().knowledge_record, user["id"], doc["knowledge_id"])
        return call(service().knowledge.retry, user["id"], did)

    @router.delete("/knowledge/documents/{did}", summary="移除知识库中的文档")
    def delete_document(did: str, user: dict = Depends(mutating_user)):
        doc = call(service().repo.get, user["id"], did, "knowledge_document")
        call(service().knowledge_record, user["id"], doc["knowledge_id"])
        return call(service().repo.update, user["id"], doc, {}, status="deleted")

    app.include_router(router)
