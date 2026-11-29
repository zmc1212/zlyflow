from __future__ import annotations

from typing import Annotated, Any, Callable

import json
import re

from fastapi import Body, Depends, File, Form, HTTPException, Path, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from ..models import ProjectCreateRequest, ProjectItem, ProjectUpdateRequest
from ..services.episode_video_service import EpisodeVideoService
from ..services.llm_service import LlmService
from ...llm_client import LlmRateLimitError
from ..services.project_detail_service import ProjectDetailService
from ..services.project_service import ProjectService
from ..services.workbench_service import WorkbenchService
from ..services.ai_generation_service import AiGenerationService
from ..services.asset_source_references import MAX_SOURCE_REFERENCE_BYTES

_PROJECT_PATH = re.compile(r"^/api/projects/([^/]+)(?:/|$)")


class ProjectAccessMiddleware:
    """按 owner_user_id 拦截跨账号访问项目详情与子资源。"""

    def __init__(self, app: Any, *, state: Any, session_cookie: str) -> None:
        self.app = app
        self.state = state
        self.session_cookie = session_cookie

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        match = _PROJECT_PATH.match(str(scope.get("path") or ""))
        auth_store = getattr(self.state, "auth_store", None)
        if not match or auth_store is None:
            await self.app(scope, receive, send)
            return
        user = await run_in_threadpool(
            auth_store.user_for_session, Request(scope).cookies.get(self.session_cookie)
        )
        if user and not await run_in_threadpool(
            ProjectService.allows_user, match.group(1), str(user["id"])
        ):
            await JSONResponse({"detail": "项目不存在"}, status_code=404)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def register_project_routes(
    app: Any,
    *,
    current_user: Callable,
    mutating_user: Callable,
    session_cookie: str = "zly_ai_video_studio_session",
) -> None:
    """挂载 AI Media Studio 项目 API（路径与 dev0914 原版完全一致）。

    鉴权：读取走 current_user，写入走 mutating_user（沿用工作台会话体系）。
    """
    app.add_middleware(ProjectAccessMiddleware, state=app.state, session_cookie=session_cookie)
    from .smart_edit_router import register_smart_edit_routes
    register_smart_edit_routes(app, current_user=current_user, mutating_user=mutating_user)

    def ai_service() -> AiGenerationService:
        service = getattr(app.state, "director2_ai_service", None)
        if service is None:
            service = AiGenerationService(app.state.llm_provider)
            app.state.director2_ai_service = service
        return service

    def operation_or_404(service: AiGenerationService, operation_id: str, project_id: str):
        try:
            return service.get(operation_id, project_id)
        except ValueError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err

    def sse_frame(event: dict) -> str:
        name = str(event.get("event") or "message")
        data = json.dumps(event.get("data") or {}, ensure_ascii=False)
        seq = int(event.get("seq") or 0)
        event_id = f"id: {seq}\n" if seq > 0 else ""
        return f"{event_id}event: {name}\ndata: {data}\n\n"

    @app.post("/api/projects/{project_id}/ai/operations", status_code=202, summary="创建导演台2 AI 生成操作")
    def create_ai_operation(project_id: Annotated[str, Path(description="导台2项目 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            if not ProjectService.get_project(project_id):
                raise HTTPException(status_code=404, detail="项目不存在")
            payload = {**payload, "project_id": project_id}
            return ai_service().create(project_id, payload)
        except HTTPException:
            raise
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.get("/api/projects/{project_id}/ai/operations/active", summary="读取导演台2项目进行中的 AI 生成操作")
    def get_active_ai_operation(project_id: Annotated[str, Path(description="导台2项目 ID")], user: dict = Depends(current_user)):
        # 必须注册在 /{operation_id} 之前，否则 "active" 会被当成任务 ID。
        return ai_service().get_active(project_id)

    @app.get("/api/projects/{project_id}/ai/operations/{operation_id}", summary="读取导演台2 AI 生成操作")
    def get_ai_operation(project_id: Annotated[str, Path(description="导台2项目 ID")], operation_id: Annotated[str, Path(description="AI 操作 ID")], user: dict = Depends(current_user)):
        return operation_or_404(ai_service(), operation_id, project_id)

    @app.get("/api/projects/{project_id}/ai/operations/{operation_id}/events", summary="订阅导演台2 AI 生成事件")
    async def stream_ai_operation(
        project_id: Annotated[str, Path(description="导台2项目 ID")],
        operation_id: Annotated[str, Path(description="AI 操作 ID")],
        request: Request,
        since: Annotated[int, Query(description="只重放 seq 大于该值的缓冲事件")] = 0,
        user: dict = Depends(current_user),
    ):
        service = ai_service()
        operation_or_404(service, operation_id, project_id)

        async def event_stream():
            try:
                last_event_id = int(request.headers.get("last-event-id") or 0)
            except ValueError:
                last_event_id = 0
            resume_from = max(since, last_event_id)
            async for event in service.stream(operation_id, project_id, request, since=resume_from):
                yield sse_frame(event)

        return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/projects/{project_id}/ai/operations/{operation_id}/cancel", summary="取消导演台2 AI 生成操作")
    def cancel_ai_operation(project_id: Annotated[str, Path(description="导台2项目 ID")], operation_id: Annotated[str, Path(description="AI 操作 ID")], user: dict = Depends(mutating_user)):
        try:
            return ai_service().cancel(operation_id, project_id)
        except ValueError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/ai/operations/{operation_id}/retry", summary="重试导演台2 AI 生成操作")
    def retry_ai_operation(
        project_id: Annotated[str, Path(description="导台2项目 ID")],
        operation_id: Annotated[str, Path(description="AI 操作 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        try:
            body = payload or {}
            stage = body.get("stage")
            return ai_service().retry(operation_id, project_id, stage if isinstance(stage, str) else None)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/ai/operations/{operation_id}/advance", summary="采纳当前阶段并进入下一步")
    def advance_ai_operation(project_id: Annotated[str, Path(description="导台2项目 ID")], operation_id: Annotated[str, Path(description="AI 操作 ID")], user: dict = Depends(mutating_user)):
        service = ai_service()
        operation_or_404(service, operation_id, project_id)
        try:
            return service.advance(operation_id, project_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/ai/operations/{operation_id}/revise", summary="对当前阶段提出调整并生成澄清问题")
    def revise_ai_operation(
        project_id: Annotated[str, Path(description="导台2项目 ID")],
        operation_id: Annotated[str, Path(description="AI 操作 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        service = ai_service()
        operation_or_404(service, operation_id, project_id)
        try:
            body = payload or {}
            return service.revise(operation_id, project_id, body.get("feedback") or "")
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/ai/operations/{operation_id}/rerun", summary="提交当前阶段澄清答案并只重跑该步")
    def rerun_ai_stage(
        project_id: Annotated[str, Path(description="导台2项目 ID")],
        operation_id: Annotated[str, Path(description="AI 操作 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        service = ai_service()
        operation_or_404(service, operation_id, project_id)
        try:
            body = payload or {}
            return service.rerun_stage(operation_id, project_id, body.get("clarifications"))
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.get("/api/projects", response_model=list[ProjectItem], summary="获取项目列表")
    def list_projects(user: dict = Depends(current_user)):
        try:
            return ProjectService.list_projects(user["id"])
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"获取项目列表失败: {err}") from err

    @app.post("/api/projects", response_model=ProjectItem, summary="创建项目")
    def create_project(payload: ProjectCreateRequest, user: dict = Depends(mutating_user)):
        try:
            return ProjectService.create_project(payload, owner_user_id=user["id"])
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"创建项目失败: {err}") from err

    @app.get("/api/projects/{project_id}", response_model=ProjectItem, summary="获取项目详情")
    def get_project(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(current_user)):
        item = ProjectService.get_project(project_id)
        if not item:
            raise HTTPException(status_code=404, detail="项目不存在")
        return item

    @app.put("/api/projects/{project_id}", response_model=ProjectItem, summary="更新项目")
    def update_project(project_id: Annotated[str, Path(description="项目 ID")], payload: ProjectUpdateRequest, user: dict = Depends(mutating_user)):
        try:
            return ProjectService.update_project(project_id, payload)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"更新项目失败: {err}") from err

    @app.delete("/api/projects/{project_id}", summary="删除项目")
    def delete_project(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(mutating_user)):
        success = ProjectService.delete_project(project_id)
        if not success:
            raise HTTPException(status_code=404, detail="项目不存在或已被删除")
        return {"status": "ok", "message": "项目删除成功", "id": project_id}

    # --- 1. 内容库 Documents ---
    @app.get("/api/projects/{project_id}/documents", summary="获取项目文档列表")
    def list_documents(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(current_user)):
        return ProjectDetailService.list_documents(project_id)

    @app.post("/api/projects/{project_id}/script/consolidate", summary="将历史独立分集稿并入当前剧本并保留来源")
    def consolidate_script(project_id: str, payload: dict, user: dict = Depends(mutating_user)):
        from ...director_assistant.repository import AssistantConflict, AssistantNotFound
        source_ids = payload.get("source_document_ids")
        if not isinstance(source_ids, list) or not source_ids or len(source_ids) > 100 or any(not isinstance(value, str) for value in source_ids):
            raise HTTPException(400, "请选择1–100份待合并分集稿")
        try:
            return app.state.director_assistant.actions.consolidate_scripts(user["id"], project_id, str(payload.get("document_id") or ""), source_ids)
        except AssistantNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except AssistantConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/projects/{project_id}/documents", summary="导入或粘贴项目文档")
    def create_document(project_id: Annotated[str, Path(description="项目 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            filename = payload.get("filename") or "剧本文档"
            raw_text = payload.get("raw_text") or ""
            spine_template = payload.get("spine_template") or "drama"
            visual_style = payload.get("visual_style") or "chinese_period_drama"
            input_mode = payload.get("input_mode") or "paste"
            return ProjectDetailService.create_document(
                project_id=project_id,
                filename=filename,
                raw_text=raw_text,
                spine_template=spine_template,
                visual_style=visual_style,
                input_mode=input_mode,
            )
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.put("/api/projects/{project_id}/documents/{doc_id}", summary="编辑项目剧本文档")
    def update_document(project_id: Annotated[str, Path(description="项目 ID")], doc_id: Annotated[str, Path(description="项目文档 ID")], payload: dict, user: dict = Depends(mutating_user)):
        if payload.get("episode_num") is not None:
            from ...director_assistant.repository import AssistantConflict, AssistantNotFound
            try:
                number = int(payload["episode_num"])
                if not 1 <= number <= 1000:
                    raise ValueError("集数需为1–1000")
                return app.state.director_assistant.actions.edit_script_episode(user["id"], project_id, doc_id, number, str(payload.get("raw_text") or ""), str(payload.get("base_raw_text") or ""))
            except AssistantNotFound as exc:
                raise HTTPException(404, str(exc)) from exc
            except AssistantConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            except (ValueError, TypeError) as exc:
                raise HTTPException(400, str(exc)) from exc
        if not isinstance(payload.get("raw_text"), str) or not isinstance(payload.get("base_raw_text"), str):
            raise HTTPException(status_code=400, detail="请提供剧本正文和编辑前正文")
        try:
            return ProjectDetailService.update_document(project_id, doc_id, payload["raw_text"], payload["base_raw_text"])
        except ValueError as err:
            detail = str(err)
            raise HTTPException(status_code=409 if "已更新" in detail or "正在进行" in detail or "不可修改" in detail else 400, detail=detail) from err

    @app.post("/api/projects/{project_id}/documents/{doc_id}/episodes", summary="在当前剧本新建一集")
    def create_script_episode(project_id: str, doc_id: str, payload: dict, user: dict = Depends(mutating_user)):
        from ...director_assistant.repository import AssistantConflict, AssistantNotFound
        try:
            return app.state.director_assistant.actions.create_script_episode(user["id"], project_id, doc_id, str(payload.get("base_raw_text") or ""))
        except AssistantNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except AssistantConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete("/api/projects/{project_id}/documents/{doc_id}/episodes/{episode_num}", summary="删除未进入制作的分集并保存旧稿")
    def delete_script_episode(project_id: str, doc_id: str, episode_num: Annotated[int, Path(ge=1, le=1000)], payload: dict, user: dict = Depends(mutating_user)):
        from ...director_assistant.repository import AssistantConflict, AssistantNotFound
        try:
            return app.state.director_assistant.actions.delete_script_episode(user["id"], project_id, doc_id, episode_num, str(payload.get("base_raw_text") or ""))
        except AssistantNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except AssistantConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete("/api/projects/{project_id}/documents/{doc_id}", summary="删除项目文档")
    def delete_document(project_id: Annotated[str, Path(description="项目 ID")], doc_id: Annotated[str, Path(description="项目文档 ID")], user: dict = Depends(mutating_user)):
        success = ProjectDetailService.delete_document(project_id, doc_id)
        if not success:
            raise HTTPException(status_code=404, detail="文档不存在或已被删除")
        return {"status": "ok", "id": doc_id}

    @app.post("/api/projects/{project_id}/documents/{doc_id}/shot-plan", status_code=202, summary="为内容库文档入队镜头规划任务")
    def enqueue_document_shot_plan(
        project_id: Annotated[str, Path(description="项目 ID")],
        doc_id: Annotated[str, Path(description="项目文档 ID")],
        payload: dict | None = Body(default=None),
        user: dict = Depends(mutating_user),
    ):
        try:
            body = payload if isinstance(payload, dict) else {}
            aspect_ratio = body.get("aspect_ratio")
            return ProjectDetailService.enqueue_document_shot_plan(
                project_id,
                doc_id,
                aspect_ratio=str(aspect_ratio).strip() if aspect_ratio else None,
            )
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/documents/{doc_id}/asset-extraction", status_code=202, summary="为剧本资产拆解入队后台任务")
    def enqueue_asset_extraction(
        project_id: Annotated[str, Path(description="项目 ID")],
        doc_id: Annotated[str, Path(description="项目文档 ID")],
        user: dict = Depends(mutating_user),
    ):
        from ..services.asset_extraction_job_service import AssetExtractionJobService
        try:
            return AssetExtractionJobService.enqueue(project_id, doc_id)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/documents/{doc_id}/transfer-assets", summary="将文档提取的角色场景道具转入资产库")
    def transfer_assets(project_id: Annotated[str, Path(description="项目 ID")], doc_id: Annotated[str, Path(description="项目文档 ID")], payload: dict | None = Body(default=None), user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.transfer_assets_from_document(project_id, doc_id, mode=str((payload or {}).get("mode") or "merge"))
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/documents/{doc_id}/transfer-episodes", summary="将文档提取的分集与分镜同步至剧集工坊")
    def transfer_episodes(
        project_id: Annotated[str, Path(description="项目 ID")],
        doc_id: Annotated[str, Path(description="项目文档 ID")],
        payload: dict | None = Body(default=None),
        user: dict = Depends(mutating_user),
    ):
        try:
            mode = str((payload or {}).get("mode") or "overwrite")
            return ProjectDetailService.transfer_episodes_from_document(project_id, doc_id, mode=mode)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    # --- 2. 资产库 Assets ---
    @app.get("/api/projects/{project_id}/assets", summary="获取项目资产列表")
    def list_assets(project_id: Annotated[str, Path(description="项目 ID")], kind: str | None = None, user: dict = Depends(current_user)):
        return ProjectDetailService.list_assets(project_id, kind)

    @app.post("/api/projects/{project_id}/assets", summary="创建项目资产")
    def create_asset(project_id: Annotated[str, Path(description="项目 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.create_asset(project_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/generate-character-content", summary="AI 生成角色容貌、服饰和生图提示词")
    def generate_character_content(project_id: Annotated[str, Path(description="项目 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return LlmService.generate_character_content(
                payload.get("requirement") or "",
                name=payload.get("name") or "",
                role=payload.get("role") or "",
            )
        except LlmRateLimitError:
            raise
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"AI 生成角色内容失败: {err}") from err

    @app.put("/api/projects/{project_id}/assets/{asset_id}", summary="更新项目资产")
    def update_asset(project_id: Annotated[str, Path(description="项目 ID")], asset_id: Annotated[str, Path(description="资产 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.update_asset(project_id, asset_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.delete("/api/projects/{project_id}/assets/{asset_id}", summary="删除项目资产")
    def delete_asset(project_id: Annotated[str, Path(description="项目 ID")], asset_id: Annotated[str, Path(description="资产 ID")], user: dict = Depends(mutating_user)):
        success = ProjectDetailService.delete_asset(project_id, asset_id)
        if not success:
            raise HTTPException(status_code=404, detail="资产不存在或已被删除")
        return {"status": "ok", "id": asset_id}

    @app.post("/api/projects/{project_id}/assets/{asset_id}/generate", summary="AI 生成或重新生成资产形象图")
    def generate_asset_image(project_id: Annotated[str, Path(description="项目 ID")], asset_id: Annotated[str, Path(description="资产 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.generate_asset_image(project_id, asset_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/images", summary="上传角色造型、场景视角或道具图")
    async def upload_asset_image(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        target_type: str = Form(...), identity_id: str = Form(""),
        file: UploadFile = File(...), user: dict = Depends(mutating_user),
    ):
        content = await file.read(MAX_SOURCE_REFERENCE_BYTES + 1)
        try:
            return ProjectDetailService.upload_asset_image(
                project_id, asset_id, target_type=target_type, identity_id=identity_id,
                filename=file.filename or "", content=content, content_type=file.content_type or "",
            )
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/references", summary="上传资产原片参考图")
    async def upload_asset_source_reference(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        file: UploadFile = File(...),
        user: dict = Depends(mutating_user),
    ):
        content = await file.read()
        try:
            return ProjectDetailService.add_asset_source_reference(
                project_id,
                asset_id,
                filename=file.filename or "",
                content=content,
                content_type=file.content_type or "",
            )
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.delete("/api/projects/{project_id}/assets/{asset_id}/references/{ref_id}", summary="删除资产原片参考图")
    def delete_asset_source_reference(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        ref_id: Annotated[str, Path(description="参考图 ID")],
        user: dict = Depends(mutating_user),
    ):
        try:
            return ProjectDetailService.delete_asset_source_reference(project_id, asset_id, ref_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/infer-prompts", summary="根据原片参考图反推并覆盖资产提示词")
    def infer_asset_prompts(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        user: dict = Depends(mutating_user),
    ):
        try:
            return ProjectDetailService.infer_asset_prompts(project_id, asset_id)
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/voice", summary="上传角色参考音")
    async def upload_asset_voice(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        file: UploadFile = File(...),
        user: dict = Depends(mutating_user),
    ):
        content = await file.read()
        try:
            return ProjectDetailService.upload_asset_voice(
                project_id,
                asset_id,
                filename=file.filename or "",
                content=content,
                content_type=file.content_type or "",
            )
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/voice/preset", summary="绑定内置短剧声线")
    def apply_asset_voice_preset(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        try:
            return ProjectDetailService.apply_asset_voice_preset(
                project_id,
                asset_id,
                str((payload or {}).get("preset_id") or ""),
            )
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.delete("/api/projects/{project_id}/assets/{asset_id}/voice", summary="删除角色参考音")
    def delete_asset_voice(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        user: dict = Depends(mutating_user),
    ):
        try:
            return ProjectDetailService.delete_asset_voice(project_id, asset_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/voice/preview", summary="用当前角色声线合成试听")
    def preview_asset_voice(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        try:
            return ProjectDetailService.preview_asset_voice(project_id, asset_id, payload or {})
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.get("/api/projects/{project_id}/assets/{asset_id}/voice/extract-sources", summary="列出可从成片提取角色参考音的镜头")
    def list_voice_extract_sources(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        user: dict = Depends(current_user),
    ):
        try:
            return ProjectDetailService.list_voice_extract_sources(project_id, asset_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/assets/{asset_id}/voice/extract", summary="从成片框选片段提取角色参考音")
    def extract_asset_voice_from_shot(
        project_id: Annotated[str, Path(description="项目 ID")],
        asset_id: Annotated[str, Path(description="资产 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        body = payload or {}
        try:
            return ProjectDetailService.extract_asset_voice_from_shot(
                project_id,
                asset_id,
                episode_id=str(body.get("episode_id") or ""),
                beat_id=str(body.get("beat_id") or ""),
                start_sec=body.get("start_sec"),
                end_sec=body.get("end_sec"),
            )
        except (ValueError, RuntimeError) as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    # --- 3. 剧集工坊 Episodes ---
    @app.get("/api/projects/{project_id}/episodes", summary="获取项目剧集工坊列表")
    def list_episodes(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(current_user)):
        return ProjectDetailService.list_episodes(project_id)

    @app.post("/api/projects/{project_id}/episodes", summary="新建剧集")
    def create_episode(project_id: Annotated[str, Path(description="项目 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.create_episode(project_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.put("/api/projects/{project_id}/episodes/{episode_id}", summary="更新剧集")
    def update_episode(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.update_episode(project_id, episode_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.delete("/api/projects/{project_id}/episodes/{episode_id}", summary="删除剧集")
    def delete_episode(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], user: dict = Depends(mutating_user)):
        success = ProjectDetailService.delete_episode(project_id, episode_id)
        if not success:
            raise HTTPException(status_code=404, detail="剧集不存在或已被删除")
        return {"status": "ok", "id": episode_id}

    @app.get("/api/projects/{project_id}/episodes/{episode_id}", summary="获取分集详细分镜与资产关联")
    def get_episode_detail(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], user: dict = Depends(current_user)):
        try:
            return ProjectDetailService.get_episode_detail(project_id, episode_id)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.get("/api/projects/{project_id}/workbench", summary="剧本工作台聚合视图（派生节点图、进度关卡与下一步建议）")
    def get_project_workbench(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str | None, Query(description="分集 ID，缺省取第一集")] = None,
        user: dict = Depends(current_user),
    ):
        try:
            return WorkbenchService.get_workbench(project_id, episode_id)
        except ValueError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err

    @app.get("/api/projects/{project_id}/workbench/overview", summary="剧本工作台项目总览（全部集进度聚合）")
    def get_project_workbench_overview(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(current_user)):
        try:
            return WorkbenchService.project_overview(project_id)
        except ValueError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err

    @app.get("/api/projects/{project_id}/workbench/episodes", summary="剧本工作台分集切换选项")
    def list_workbench_episodes(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(current_user)):
        if not ProjectService.get_project(project_id):
            raise HTTPException(status_code=404, detail="项目不存在")
        return {"episodes": WorkbenchService.list_episode_options(project_id)}

    @app.delete("/api/projects/{project_id}/episodes/{episode_id}/beats", summary="批量删除选中片段，至少保留一个")
    def delete_episode_beats(project_id: str, episode_id: str, payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.delete_episode_beats(project_id, episode_id, payload.get("beat_ids"))
        except RuntimeError as err:
            raise HTTPException(status_code=409, detail=str(err)) from err
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.put("/api/projects/{project_id}/episodes/{episode_id}/beats/{beat_id}", summary="更新分集单个分镜信息")
    def update_episode_beat(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], beat_id: Annotated[str, Path(description="Beat ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.update_episode_beat(project_id, episode_id, beat_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/episodes/{episode_id}/beats/{beat_id}/h3-prompt", status_code=202, summary="生成或优化本镜 H3 视频提示词")
    def generate_beat_h3_prompt(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], beat_id: Annotated[str, Path(description="Beat ID")], payload: dict = None, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.generate_beat_h3_prompt(project_id, episode_id, beat_id, payload or {})
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post(
        "/api/projects/{project_id}/episodes/{episode_id}/generate-video",
        status_code=202,
        summary="按工作流一键生成整集或逐镜视频",
    )
    def generate_episode_video(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], payload: dict | None = None, user: dict = Depends(mutating_user)):
        try:
            return EpisodeVideoService.generate_episode_videos(project_id, episode_id, options=payload or {})
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"创建视频任务失败: {err}") from err

    @app.post(
        "/api/projects/{project_id}/episodes/{episode_id}/beats/{beat_id}/generate-video",
        status_code=202,
        summary="生成单个 Beat 的视频",
    )
    def generate_beat_video(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], beat_id: Annotated[str, Path(description="Beat ID")], payload: dict | None = None, user: dict = Depends(mutating_user)):
        try:
            return EpisodeVideoService.create_job(
                project_id,
                episode_id,
                beat_id=beat_id,
                render_scope="shot",
                options=payload or {},
            )
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"创建单镜视频任务失败: {err}") from err

    @app.get("/api/projects/{project_id}/episodes/{episode_id}/beats/{beat_id}/video-takes", summary="获取本镜真实成片版本")
    def list_beat_video_takes(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        beat_id: Annotated[str, Path(description="Beat ID")],
        user: dict = Depends(current_user),
    ):
        try:
            return EpisodeVideoService.list_beat_video_takes(project_id, episode_id, beat_id)
        except ValueError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err

    @app.post(
        "/api/projects/{project_id}/episodes/{episode_id}/beats/{beat_id}/video-takes/adopt",
        summary="采用本镜一条成片为正式成片",
    )
    def adopt_beat_video_take(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        beat_id: Annotated[str, Path(description="Beat ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        try:
            return EpisodeVideoService.adopt_beat_video_take(
                project_id, episode_id, beat_id, payload or {},
            )
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"采用成片失败: {err}") from err

    @app.post(
        "/api/projects/{project_id}/episodes/{episode_id}/beats/{beat_id}/upscale",
        status_code=202,
        summary="对本镜已成功成片提交智能超清（复放本镜生成图，只跑二采）",
    )
    def upscale_beat_video(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        beat_id: Annotated[str, Path(description="Beat ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        try:
            return EpisodeVideoService.create_upscale_job(
                project_id, episode_id, beat_id, options=payload or {},
            )
        except ValueError as err:
            text = str(err)
            # 409 = 同一成片已有在跑的超清；其余 ValueError 都是本镜状态不满足超清前提，
            # 例如整集直出没有可复放的生成图，全部按 422 回传可执行的中文原因。
            if "进行中" in text:
                raise HTTPException(status_code=409, detail=text) from err
            raise HTTPException(status_code=422, detail=text) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"创建智能超清任务失败: {err}") from err

    @app.post(
        "/api/projects/{project_id}/jobs/{job_id}/upscale",
        status_code=202,
        summary="对已成功的视频任务提交智能超清（复放本镜生成图，只跑二采）",
    )
    def upscale_project_video_job(
        project_id: Annotated[str, Path(description="项目 ID")],
        job_id: Annotated[str, Path(description="视频任务 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        try:
            return EpisodeVideoService.create_upscale_job_from_video_job(
                project_id, job_id, options=payload or {},
            )
        except ValueError as err:
            text = str(err)
            if "进行中" in text:
                raise HTTPException(status_code=409, detail=text) from err
            raise HTTPException(status_code=422, detail=text) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"创建智能超清任务失败: {err}") from err

    @app.post(
        "/api/projects/{project_id}/episodes/{episode_id}/compose",
        status_code=202,
        summary="拼接各镜视频为分集成片",
    )
    def compose_episode_video(project_id: Annotated[str, Path(description="项目 ID")], episode_id: Annotated[str, Path(description="分集 ID")], payload: dict | None = None, user: dict = Depends(mutating_user)):
        try:
            return EpisodeVideoService.create_compose_job(project_id, episode_id, options=payload or {})
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        except Exception as err:
            raise HTTPException(status_code=500, detail=f"创建合成任务失败: {err}") from err

    @app.get("/api/projects/{project_id}/episodes/{episode_id}/dubbing", summary="读取本集台词轨")
    def get_episode_dubbing(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        user: dict = Depends(current_user),
    ):
        from ..services.dubbing_service import DubbingService
        try:
            return DubbingService.get_track(project_id, episode_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/episodes/{episode_id}/dubbing/sync", summary="从分镜同步台词轨")
    def sync_episode_dubbing(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        user: dict = Depends(mutating_user),
    ):
        from ..services.dubbing_service import DubbingService
        try:
            return DubbingService.sync(project_id, episode_id)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.patch("/api/projects/{project_id}/episodes/{episode_id}/dubbing/lines/{line_id}", summary="更新单句配音导演参数")
    def patch_dubbing_line(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        line_id: Annotated[str, Path(description="台词 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        from ..services.dubbing_service import DubbingService
        try:
            return DubbingService.patch_line(project_id, episode_id, line_id, payload or {})
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post(
        "/api/projects/{project_id}/episodes/{episode_id}/dubbing/generate",
        status_code=202,
        summary="单句或批量生成配音",
    )
    def generate_episode_dubbing(
        project_id: Annotated[str, Path(description="项目 ID")],
        episode_id: Annotated[str, Path(description="分集 ID")],
        payload: dict | None = None,
        user: dict = Depends(mutating_user),
    ):
        from ..services.tts_generation_job_service import TtsGenerationJobService
        try:
            body = payload or {}
            line_ids = body.get("line_ids") if isinstance(body.get("line_ids"), list) else None
            if body.get("line_id") and not line_ids:
                line_ids = [str(body.get("line_id"))]
            return TtsGenerationJobService.enqueue(project_id, episode_id, line_ids=line_ids)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    # --- 4. 全部任务 Jobs ---
    @app.get("/api/projects/{project_id}/jobs", summary="获取项目生成任务列表")
    def list_jobs(project_id: Annotated[str, Path(description="项目 ID")], user: dict = Depends(current_user)):
        return ProjectDetailService.list_jobs(project_id)

    @app.get("/api/projects/{project_id}/jobs/{job_id}", summary="获取项目单个生成任务")
    def get_job(
        project_id: Annotated[str, Path(description="项目 ID")],
        job_id: Annotated[str, Path(description="任务 ID")],
        user: dict = Depends(current_user),
    ):
        row = ProjectDetailService.get_job(project_id, job_id)
        if not row:
            raise HTTPException(status_code=404, detail="任务不存在")
        return row

    @app.get("/api/projects/{project_id}/jobs/{job_id}/events", summary="订阅项目任务事件")
    async def stream_project_job(
        project_id: Annotated[str, Path(description="项目 ID")],
        job_id: Annotated[str, Path(description="任务 ID")],
        request: Request,
        since: Annotated[int, Query(description="只重放 seq 大于该值的缓冲事件")] = 0,
        user: dict = Depends(current_user),
    ):
        from ..db import query_one
        from ..services.asset_extraction_job_service import AssetExtractionJobService
        from ..services.h3_prompt_job_service import H3PromptJobService
        from ..services.shot_plan_job_service import ShotPlanJobService

        async def event_stream():
            try:
                last_event_id = int(request.headers.get("last-event-id") or 0)
            except ValueError:
                last_event_id = 0
            resume_from = max(since, last_event_id)
            row = query_one(
                "SELECT job_type FROM ai_project_jobs WHERE id=%s AND project_id=%s",
                (job_id, project_id),
            ) or {}
            job_type = str(row.get("job_type") or "")
            if job_type == "h3_prompt":
                streamer = H3PromptJobService.stream
            elif job_type == "shot_plan":
                streamer = ShotPlanJobService.stream
            elif job_type == "asset_extraction":
                streamer = AssetExtractionJobService.stream
            elif not job_type:
                yield sse_frame({"event": "error", "terminal": True, "data": {"status": "failed", "message": "任务不存在"}})
                return
            else:
                yield sse_frame({"event": "error", "terminal": True, "data": {"status": "failed", "message": "该任务类型不支持事件订阅"}})
                return
            try:
                async for event in streamer(job_id, project_id, request, since=resume_from):
                    yield sse_frame(event)
            except ValueError as err:
                yield sse_frame({"event": "error", "terminal": True, "data": {"status": "failed", "message": str(err)}})

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/projects/{project_id}/jobs", summary="创建任务")
    def create_job(project_id: Annotated[str, Path(description="项目 ID")], payload: dict, user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.create_job(project_id, payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/jobs/{job_id}/retry", summary="重试任务")
    def retry_job(project_id: Annotated[str, Path(description="项目 ID")], job_id: Annotated[str, Path(description="任务 ID")], user: dict = Depends(mutating_user)):
        try:
            return ProjectDetailService.retry_job(project_id, job_id)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/jobs/{job_id}/refine/confirm", summary="确认一采预览并继续二采")
    def confirm_refine(project_id: Annotated[str, Path(description="项目 ID")], job_id: Annotated[str, Path(description="任务 ID")], user: dict = Depends(mutating_user)):
        from ..services.episode_video_service import EpisodeVideoService
        try:
            return EpisodeVideoService.confirm_refine(project_id, job_id)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @app.post("/api/projects/{project_id}/jobs/{job_id}/refine/skip", summary="保留一采预览并结束任务")
    def skip_refine(project_id: Annotated[str, Path(description="项目 ID")], job_id: Annotated[str, Path(description="任务 ID")], user: dict = Depends(mutating_user)):
        from ..services.episode_video_service import EpisodeVideoService
        try:
            return EpisodeVideoService.skip_refine(project_id, job_id)
        except Exception as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
