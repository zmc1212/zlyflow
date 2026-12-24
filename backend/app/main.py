from __future__ import annotations

import asyncio
import json
import logging
import math
import mimetypes
import re
import subprocess
import secrets
import shutil
import time
import wave
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Annotated, Any, Literal
from urllib.parse import urlencode, urlsplit

import requests
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, Path as ApiPath, Query, Request, Response, Security, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse

from fastapi.security import APIKeyCookie
from fastapi.openapi.utils import get_openapi

from .api_documentation import enrich_openapi_documentation
from .auth import (
    AuthStore, BatchUsernameConflictError, LastSuperAdminError, RESET_CODE_TTL_MINUTES, SESSION_HOURS, csrf_token,
    mask_email, normalize_email, profile_avatar_version, validate_email,
)
from .cache import EpochCache, TTLCache
from .comfy_provider import ComfyProviderError, ComfyProviderService
from .comfy_service import ComfyService
from .config import settings
from .director_catalog import (
    ArtStyleCatalogError,
    art_style_catalog_payload,
    art_style_ref_for_recipe,
    ensure_art_style_preview,
    find_art_style,
)
from .voice_bank import VoiceBankError, ensure_voice_prompt, list_voice_presets
from .director_export import SystemFfmpegRunner
from .director_jobs import (
    default_image_workflow_id, job_asset_image_url, render_batch_items, sync_batch_items, sync_recipe_asset_images,
)
from .director_library import (
    DirectorLibraryError,
    delete_library_asset_files,
    find_library_asset_file,
    library_image_url,
    normalize_library_asset_fields,
    normalize_library_kind,
    public_library_asset,
    save_library_asset_image,
)
from .director_recipe import (
    DirectorPayloadError, PAYLOAD_KIND_BATCH,
    PAYLOAD_KIND_RECIPE, PAYLOAD_KIND_REPLICATION,
    empty_batch_payload, normalize_recipe_payload,
    payload_kind,
)
from .director_replication import (
    find_replication_artifact_file,
    find_replication_depth_file, find_replication_source_file, normalize_replication_payload,
    save_replication_source, validate_source_video,
)
from .video_analysis import VideoAnalysisError, probe_video as probe_source_video
from .director_project_service import merge_recipe_creative, merge_recipe_execution, persist_recipe_execution
from .director_operations import DirectorOperationService
from .director_stream import TERMINAL_OPERATION_STATUSES, terminal_event_for_status
from .grs_provider import GrsProviderService
from .openai_image_provider import OpenAIImageProviderService
from .llm_client import LlmError, LlmRateLimitError, LlmUsageCollector, is_upstream_llm_failure
from .llm_provider import LlmProviderService
from .profile_avatar import MAX_PROFILE_AVATAR_BYTES, normalize_profile_avatar
from .zhipu_catalog import model_provider_presets
from .tts_provider import TtsProviderService, voices_for_provider
from .mail_provider import MailProviderError, MailProviderService
from .vlm_provider import ANALYSIS_UNAVAILABLE_MESSAGE, VlmProviderService
from .vision_runtime import llm_status_vision_fields
from .models import (
    AuthStatusResponse, BrowserDirectOutputResponse, ChangePasswordRequest, ComfyProviderResponse,
    ComfyProviderTestRequest, ComfyProviderUpdateRequest, CreateUserRequest, HealthResponse, JobResponse,
    BatchCreateUsersRequest, BatchCreateUsersResponse,
    DesktopDeliveryTicketResponse, GrsBalanceResponse, GrsBalanceSnapshotResponse, GrsImageModelCreateRequest,
    GrsImageModelsResponse, GrsImageModelsUpdateRequest, GrsProviderResponse, GrsProviderTestRequest, GrsProviderUpdateRequest,
    GrsPlatformModelImportRequest, GrsPlatformModelImportResponse, GrsPlatformModelsResponse,
    OpenAIImageModelCreateRequest, OpenAIImageModelsResponse,
    OpenAIImageModelsUpdateRequest, OpenAIImagePlatformModelImportRequest,
    OpenAIImagePlatformModelImportResponse, OpenAIImagePlatformModelsResponse,
    OpenAIImageProviderResponse, OpenAIImageProviderTestRequest, OpenAIImageProviderUpdateRequest,
    LibraryItemResponse, LibraryQueryResponse, LoginRequest, ModeResponse, ModesResponse, ResetPasswordRequest,
    MailProviderResponse, MailProviderTestRequest, MailProviderUpdateRequest,
    PasswordEmailChallengeRequest, PasswordEmailChallengeResponse, PasswordEmailResetRequest,
    SetupAdminRequest, UpscaleJobRequest, JobMode, JobStatus,
    QiniuProviderResponse, QiniuProviderUpdateRequest, StorageCapabilityResponse, UpdateProfileRequest, UpdateUserRequest, UnlockLoginResponse, UserResponse, UserRole,
    JobMetadataUpdateRequest,
    LlmProviderResponse, LlmProviderUpdateRequest, LlmProviderTestRequest, LlmModelCatalogRequest, LlmModelCatalogResponse, LlmStatusResponse,
    ModelProviderPresetsResponse,
    VlmProviderUpdateRequest, VlmProviderTestRequest, VlmModelCatalogRequest, VlmStatusResponse,
    PromptOptimizeRequest, PromptOptimizeResponse, PromptReverseResponse, AnalyzeSubjectResponse, SkillsListResponse, SkillPackListResponse,
    ProviderSecretRevealRequest, ProviderSecretRevealResponse,
    ScriptSplitRequest, ScriptSplitResponse,
    DirectorContinuityRepairRequest,
    DirectorProjectCreateRequest, DirectorProjectUpdateRequest,
    DirectorProjectResponse,
    DirectorArtStyleCatalogResponse,
    DirectorOperationCreateRequest, DirectorOperationResponse,
    DirectorRenderBatchRequest, DirectorBatchCreateRequest,
    DirectorLibraryAssetCreateRequest, DirectorLibraryAssetUpdateRequest, DirectorLibraryAssetResponse,
    TtsProviderResponse, TtsProviderUpdateRequest, TtsProviderTestRequest,
    MusicJobCreateRequest, MusicJobResponse, MusicLyricsResponse,
    MusicProviderResponse, MusicProviderTestRequest, MusicProviderUpdateRequest, MusicVibeRequest,
    CloudVideoProviderResponse, CloudVideoProviderTestRequest, CloudVideoProviderUpdateRequest,
    MusicChatCreateRequest, MusicChatDetailResponse, MusicChatGenerateRequest, MusicChatMessageRequest,
    MusicChatMessageResponse, MusicChatResponse, MusicChatUpdateRequest,
    CreditAccountResponse, CreditAdjustRequest, CreditEstimateRequest, CreditEstimateResponse,
    CreditPriceRuleResponse, CreditPriceRulesUpdateRequest, CreditTransactionResponse, CreditUsageReportResponse,
    ProviderPriceApplyRequest, ProviderPriceApplyResponse, ProviderPriceCatalogResponse,
    EnterpriseResponse, EnterpriseCreateRequest, EnterpriseUpdateRequest, EnterprisePolicyItem,
    EnterprisePoliciesUpdateRequest, EnterprisePolicyCatalogResponse, EnterprisePolicyCatalogEntry,
    EnterpriseDetailResponse, EnterpriseMemberResponse, EnterpriseCreditTransactionResponse,
    EnterpriseCreditAdjustRequest, EnterpriseMemberBindRequest,
    EnterpriseMemberQuotaRequest, EnterpriseMemberQuotaResponse,
    EnterpriseByokSettingsResponse, EnterpriseByokUpdateRequest,
    EnterpriseByokTestRequest, EnterpriseByokTestResponse,
    CanvasProjectCreateRequest, CanvasProjectUpdateRequest, CanvasDraftSaveRequest,
    CanvasLinkedProjectRequest, CanvasProjectCreditStatsRequest,
    CanvasProjectListItem, CanvasProjectResponse, CanvasDraftSaveResponse, CanvasDraftVersionItem,
    CanvasTtsRequest,
)
from .motion_transfer_media import validate_motion_video
from .keep_face_restore_workflow import KEEP_MAX_UPLOAD_BYTES, validate_face_restore_sources
from .scail2_workflow import probe_scail_canvas, resolve_scail_video_options
from .provider_secret import reveal_secret
from .caller_context import set_caller as set_caller_context
from .enterprise_byok import EnterpriseByokService, install_default_service as install_byok_service
from .enterprise_service import (
    EnterpriseModelForbiddenError,
    ensure_mode_allowed,
    filter_workflow_definitions,
    policies_map,
    policy_catalog,
)

from .library_query import (
    LIBRARY_DEFAULT_LIMIT,
    LIBRARY_MAX_LIMIT,
    LIBRARY_MAX_OFFSET,
    build_library_entries,
    query_library_entries,
)
from .media_index import MediaOutputIndex
from .canvas_store import (
    CanvasConflictError,
    CanvasNotFoundError,
    CanvasStore,
    CanvasValidationError,
)
from .media_studio.db import ensure_schema
from .media_studio.routers.project_router import register_project_routes
from .media_studio.routers.featured_router import register_featured_work_routes
from .media_studio.routers.featured_music_router import register_featured_music_routes
from .media_studio.routers.showcase_router import register_showcase_routes
from .director_assistant.routes import register_assistant_routes
from .canvas_assistant.routes import register_canvas_assistant_routes
from .workspace_assistant.routes import register_workspace_assistant_routes
from .script_diagnosis.routes import register_diagnosis_routes
from .script_diagnosis.service import DiagnosisService
from .director_assistant.service import AssistantService
from .canvas_assistant.service import CanvasAssistantService
from .workspace_assistant.service import WorkspaceAssistantService
from .media_studio.services.ai_generation_service import AiGenerationService
from .media_studio.services.asset_extraction_job_service import AssetExtractionJobService
from .media_studio.services.episode_video_service import EpisodeVideoService
from .media_studio.services.h3_prompt_job_service import H3PromptJobService
from .media_studio.services.job_lease import ensure_lease_schema
from .media_studio.services.project_detail_service import ProjectDetailService
from .media_studio.services.project_service import ProjectService
from .media_studio.services.shot_plan_job_service import ShotPlanJobService
from .media_studio.services.tts_generation_job_service import TtsGenerationJobService
from .cloud_video.base import CloudVideoError, cloud_video_provider_keys, cloud_video_provider_spec
from .cloud_video_service import CloudVideoService
from .provider_limits import ProviderLimitManager, ProviderLimitPolicy, install_provider_limits, llm_pool_key
from .music_job_service import MusicJobService, MusicServiceError
from .music_chat import MusicChatError, MusicChatNotFoundError, generate_from_proposal, create_chat as create_music_chat_record, send_music_chat_message, stream_music_chat_message
from .music_lyrics import MusicLyricsBusy, music_lyrics_status, start_music_lyrics
from .music_yue2_client import YuE2Error
from .qiniu_provider import QiniuProviderService
from .request_log import RequestLogMiddleware, write_request_log
from .mcp_gateway.routes import register_mcp_routes
from .dsh_gateway import register_dsh_routes
from .mcp_gateway.store import McpStore
from .styling_assets import register_styling_asset_routes

from .resource_storage import ResourceStorage, create_resource_storage, resource_object_url
from .storage import (
    CreditPriceConflictError, CreditWalletConflictError,
    CreditInsufficientError,
    DirectorProjectConflictError,
    FINISHED_STATUSES,
    JOB_ORIGINS,
    JobStore,
    elapsed_ms_between,
    normalize_job_origin,
)
from .credit_report import build_usage_report, resolve_range
from .credit_service import (
    LLM_BILLING_KINDS,
    VLM_BILLING_KINDS,
    CreditService,
    billing_mode,
    compute_call_cost,
    compute_cost_preview,
    native_price_to_credits,
    resolve_price_rule_units,
)
from .llm_price_catalog import (
    catalog_for_provider,
    fetch_upstream_prices,
    plan_rule_sync,
    provider_key_for_base_url,
    public_price,
    resolve_price,
)
from .worker import JobWorker
from .rtx_vsr_workflow import comfy_vram_device_name, comfy_vram_total_bytes, original_video_locator, source_video_shape, vsr_memory_rejection
from .seedvr2_upscale_workflow import (
    UPSCALE_ENGINE_RELAYVSR,
    UPSCALE_ENGINE_RTX,
    UPSCALE_ENGINE_SEEDVR2,
    UPSCALE_ENGINES,
    normalize_upscale_engine,
)
from .relay_vsr_workflow import relay_vsr_memory_rejection
from .workflow_registry import (
    AUDIO_REFERENCE_SUFFIXES, AVATAR_MAX_SCENE_SECONDS, CLOUD_PRICING_PROVIDERS, GRS_WAN_MAX_AUDIO_SECONDS,
    GRS_WAN_MAX_VIDEO_SECONDS, LIPSYNC_SOURCE_MAX_SECONDS, LIPSYNC_SOURCE_MIN_SECONDS, WORKFLOWS,
    apply_billing_option_hints,
    dashscope_profile_for_workflow, dashscope_video_durations, dashscope_video_pricing_specs,
    dashscope_workflow_pricing_ready, enabled_dashscope_video_workflows,
    comfy_ram_total_bytes, is_cloud_video_workflow, is_composite_image_workflow, is_depth_workflow,
    is_grs_image_workflow, is_lip_sync_workflow, is_local_comfy_job,
    is_motion_ref_video_workflow, is_openai_image_workflow, is_relayvsr_upscale_workflow,
    is_seedvr2_upscale_workflow,
    is_upscale_workflow, normalize_options, option_visible, quality_for_megapixels, set_catalog_lookup,
    set_openai_catalog_lookup,
    reference_media_kind, set_hardware_profile_resolver, validate_option_relationships, validate_references, workflow_for,
    set_dashscope_models_lookup,
)


MODES = [ModeResponse(**workflow.payload()) for workflow in WORKFLOWS]

PRESETS = {
    "电影感运镜": "电影级中景，人物缓步前行，镜头平稳向前推进，清晨侧逆光，细腻的空间层次。",
    "人物特写": "人物半身特写，自然微笑和轻微转头，浅景深，柔和窗边光，镜头缓慢推近。",
    "旅行航拍": "广阔山谷与蜿蜒道路，无人机由高处缓慢下降并向前飞行，金色日落，真实航拍质感。",
}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
CANVAS_VIDEO_MAX_UPLOAD_BYTES = 500 * 1024 * 1024
SESSION_COOKIE = "zly_ai_video_studio_session"
session_cookie_scheme = APIKeyCookie(name=SESSION_COOKIE, auto_error=False, description="登录接口设置的 HttpOnly 会话 Cookie。")
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_ATTEMPTS = 5
DESKTOP_DELIVERY_TICKET_SECONDS = 5 * 60
BROWSER_LOCAL_COMFY_VIEW_URL = "http://127.0.0.1:8188/view"
login_failures: dict[str, list[float]] = {}
login_failures_lock = Lock()


@dataclass(frozen=True)
class DesktopDeliveryTicket:
    user_id: str
    job_id: str
    output_index: int
    expires_at: float
    generation_item_id: str | None = None


class DesktopDeliveryTickets:
    def __init__(self) -> None:
        self._tickets: dict[str, DesktopDeliveryTicket] = {}
        self._lock = Lock()

    def issue(self, user_id: str, job_id: str, output_index: int, generation_item_id: str | None = None) -> str:
        now = time.monotonic()
        token = secrets.token_urlsafe(32)
        ticket = DesktopDeliveryTicket(user_id, job_id, output_index, now + DESKTOP_DELIVERY_TICKET_SECONDS, generation_item_id)
        with self._lock:
            self._tickets = {key: value for key, value in self._tickets.items() if value.expires_at > now}
            self._tickets[token] = ticket
        return token

    def resolve(
        self, token: str, job_id: str, output_index: int, generation_item_id: str | None = None,
    ) -> DesktopDeliveryTicket | None:
        now = time.monotonic()
        with self._lock:
            self._tickets = {key: value for key, value in self._tickets.items() if value.expires_at > now}
            ticket = self._tickets.get(token)
        if (
            ticket is None or ticket.job_id != job_id or ticket.output_index != output_index
            or ticket.generation_item_id != generation_item_id
        ):
            return None
        return ticket


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def public_api_path(path: str) -> str:
    return f"{settings.public_api_prefix}/{path.lstrip('/')}"


def stored_output_path(output: dict) -> Path | None:
    path = app.state.resource_storage.resolve(output["path"])
    if path is not None:
        return path
    legacy_path = settings.results_dir / Path(output["path"]).name
    return legacy_path if legacy_path.is_file() else None


def streamed_output_response(output: dict) -> StreamingResponse:
    source_info = output.get("_comfy_source")
    try:
        response = app.state.worker.comfy.open_output_stream(source_info)
    except Exception as error:
        raise HTTPException(status_code=502, detail=f"视频服务输出暂时不可读取: {error}") from error

    headers = {
        name: value
        for name in ("Content-Length", "Content-Disposition")
        if (value := response.headers.get(name)) is not None
    }

    def stream_chunks():
        try:
            yield from response.iter_content(chunk_size=1024 * 1024)
        finally:
            response.close()

    media_type = response.headers.get("Content-Type", "application/octet-stream")
    return StreamingResponse(stream_chunks(), media_type=media_type, headers=headers)


def streamed_remote_output_response(remote_url: str, request: Request | None = None) -> StreamingResponse:
    """Proxy object-storage bytes so download clients receive HTTP 200, not a 307 they may not follow."""
    upstream_headers = {}
    if request is not None and (range_header := request.headers.get("range")):
        upstream_headers["Range"] = range_header
    try:
        upstream = requests.get(
            remote_url, stream=True, timeout=(10, 600), headers=upstream_headers, allow_redirects=True,
        )
    except requests.RequestException as error:
        raise HTTPException(status_code=502, detail=f"云端媒体暂时不可读取: {error}") from error
    if upstream.status_code >= 400:
        status = upstream.status_code
        upstream.close()
        raise HTTPException(status_code=502, detail=f"云端媒体读取失败（HTTP {status}）")

    headers = {
        name: value
        for name in ("Content-Length", "Content-Disposition", "Content-Range", "Accept-Ranges")
        if (value := upstream.headers.get(name)) is not None
    }

    def stream_chunks():
        try:
            yield from upstream.iter_content(chunk_size=1024 * 1024)
        finally:
            upstream.close()

    media_type = upstream.headers.get("Content-Type", "application/octet-stream")
    return StreamingResponse(
        stream_chunks(), status_code=upstream.status_code, media_type=media_type, headers=headers,
    )


def output_response(output: dict, request: Request | None = None) -> Response:
    path = stored_output_path(output)
    if path is not None:
        return FileResponse(path)
    remote_url = app.state.resource_storage.download_url(output["path"])
    if remote_url:
        return streamed_remote_output_response(remote_url, request)
    if app.state.worker.comfy.can_stream_output(output.get("_comfy_source")):
        return streamed_output_response(output)
    raise HTTPException(status_code=410, detail="资源暂存已过期")


def attach_output_cloud_url(output: dict) -> dict:
    if output.get("cloud_url"):
        return output
    if output.get("delivery_status") != "cloud":
        return output
    storage = getattr(app.state, "resource_storage", None)
    derived = resource_object_url(storage, output.get("path"))
    if derived:
        output["cloud_url"] = derived
    return output


def public_output_download_url(output: dict, fallback_url: str) -> str:
    """Keep a stable same-origin download path in job JSON.

    Presigned object-storage URLs change on every poll and break frontend structural
    sharing, which makes videos flicker. The download route streams the signed object
    so clients that do not follow HTTP 307 still receive the file bytes.
    """
    return fallback_url


def output_available(output: dict) -> bool:
    return (
        stored_output_path(output) is not None
        or app.state.worker.comfy.can_stream_output(output.get("_comfy_source"))
        or app.state.resource_storage.download_url(output["path"]) is not None
    )


def output_exposes_download(output: dict) -> bool:
    return output.get("delivery_status", "pending") not in {"local", "expired"}


def browser_direct_view_url(source_info: dict) -> str:
    source = ComfyService.output_source_info(source_info)
    if source["type"] != "output":
        raise HTTPException(status_code=409, detail="Only video service output resources support browser direct delivery")
    return f"{BROWSER_LOCAL_COMFY_VIEW_URL}?{urlencode(source)}"


def raise_as_llm_http(error: BaseException) -> None:
    """Map LLM client failures to HTTP errors, keeping the upstream log in detail."""
    if isinstance(error, LlmRateLimitError):
        raise error
    if isinstance(error, requests.exceptions.RequestException):
        raise HTTPException(status_code=502, detail=f"大模型网络异常：{error}") from error
    if isinstance(error, LlmError):
        status = 502 if is_upstream_llm_failure(error) else 422
        raise HTTPException(status_code=status, detail=str(error)) from error
    raise HTTPException(status_code=400, detail=str(error)) from error


async def current_user(
    request: Request,
    token: Annotated[str | None, Security(session_cookie_scheme)],
) -> dict:
    # async 依赖在请求任务上下文中执行：BYOK 的调用方身份 contextvar 必须在这里
    # 设置才能对 handler 及其 asyncio.to_thread / create_task 后代可见。
    # 若改为同步依赖，FastAPI 会把它丢进线程池，set_caller 的修改不会回传主任务。
    user = app.state.auth_store.user_for_session(token)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    request.state.session_token = token
    set_caller_context(user["id"])
    return user


def optional_current_user(token: Annotated[str | None, Security(session_cookie_scheme)]) -> dict | None:
    return app.state.auth_store.user_for_session(token)


def csrf_user(
    request: Request,
    user: Annotated[dict, Depends(current_user)],
    supplied: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> dict:
    expected = csrf_token(request.state.session_token)
    if not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=403, detail="安全校验失败，请刷新页面后重试")
    return user


def mutating_user(request: Request, user: Annotated[dict, Depends(csrf_user)]) -> dict:
    if user["must_change_password"] and request.url.path != "/api/auth/password":
        raise HTTPException(status_code=403, detail="请先修改初始密码")
    return user


def ensure_admin(user: dict) -> dict:
    if user["role"] not in {UserRole.SUPER_ADMIN.value, UserRole.ADMIN.value}:
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def admin_user(user: Annotated[dict, Depends(current_user)]) -> dict:
    return ensure_admin(user)


def mutating_admin_user(user: Annotated[dict, Depends(mutating_user)]) -> dict:
    return ensure_admin(user)


def super_admin_user(user: Annotated[dict, Depends(current_user)]) -> dict:
    if user["role"] != UserRole.SUPER_ADMIN.value:
        raise HTTPException(status_code=403, detail="需要超级管理员权限")
    return user


def mutating_super_admin_user(user: Annotated[dict, Depends(mutating_user)]) -> dict:
    if user["role"] != UserRole.SUPER_ADMIN.value:
        raise HTTPException(status_code=403, detail="需要超级管理员权限")
    return user


def set_session_cookie(response: Response, token: str) -> None:
    # 跨站内嵌（DSH 插件面板）需要 SameSite=None 才会携带会话 Cookie；
    # 浏览器要求 None 必须配 Secure，因此未启用 HTTPS 安全 Cookie 时保持 lax。
    samesite = "none" if settings.cross_site_cookies and settings.secure_cookies else "lax"
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True,
        secure=settings.secure_cookies, samesite=samesite, path="/",
    )


def auth_payload(user: dict, token: str) -> dict:
    return {"setup_required": False, "authenticated": True, "user": user, "csrf_token": csrf_token(token)}


def rate_limit_key(request: Request, username: str) -> str:
    return f"{client_ip(request)}:{username.strip().lower()}"


def enforce_login_limit(key: str, *, detail: str = "登录失败次数过多，请 15 分钟后再试") -> None:
    cutoff = time.monotonic() - LOGIN_WINDOW_SECONDS
    with login_failures_lock:
        attempts = [value for value in login_failures.get(key, []) if value > cutoff]
        if attempts:
            login_failures[key] = attempts
        else:
            # Drop empty keys so failed-login bookkeeping cannot grow unbounded.
            login_failures.pop(key, None)
        if len(attempts) >= LOGIN_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail=detail)


def record_login_failure(key: str) -> None:
    with login_failures_lock:
        login_failures.setdefault(key, []).append(time.monotonic())


def clear_login_failure_key(key: str) -> None:
    with login_failures_lock:
        login_failures.pop(key, None)


def clear_login_failures_for_identifiers(*identifiers: str) -> int:
    """Clear failed-login counters for every identifier an account can be typed as.

    A blocked account is keyed by ``<client ip>:<typed identifier>``, and the login
    form accepts either the username or the bound email, so both must be cleared.
    """
    suffixes = tuple(
        f":{value.strip().lower()}" for value in identifiers if value and value.strip()
    )
    if not suffixes:
        return 0
    with login_failures_lock:
        keys = [key for key in login_failures if key.endswith(suffixes)]
        for key in keys:
            login_failures.pop(key, None)
    return len(keys)


def clear_login_failures_for_username(username: str) -> int:
    return clear_login_failures_for_identifiers(username)


def login_identifiers(user: dict) -> list[str]:
    return [
        str(value) for value in (user.get("username"), user.get("email")) if value and str(value).strip()
    ]


def login_block_remaining_seconds(user: dict) -> int:
    """Seconds until the account can try again, across every source address."""
    suffixes = tuple(f":{value.strip().lower()}" for value in login_identifiers(user))
    if not suffixes:
        return 0
    now = time.monotonic()
    cutoff = now - LOGIN_WINDOW_SECONDS
    remaining = 0
    with login_failures_lock:
        for key, values in login_failures.items():
            if not key.endswith(suffixes):
                continue
            attempts = sorted(value for value in values if value > cutoff)
            if len(attempts) >= LOGIN_MAX_ATTEMPTS:
                # The block lifts as soon as fewer than LOGIN_MAX_ATTEMPTS remain in the window.
                unlock_at = attempts[len(attempts) - LOGIN_MAX_ATTEMPTS] + LOGIN_WINDOW_SECONDS
                remaining = max(remaining, max(1, math.ceil(unlock_at - now)))
    return remaining


def job_or_404(store: JobStore, job_id: str, user: dict, *, include_references: bool = False) -> dict:
    try:
        job = store.get(job_id, include_references=include_references)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="任务不存在") from error
    if job.get("owner_user_id") != user["id"] and user["role"] not in {
        UserRole.SUPER_ADMIN.value, UserRole.ADMIN.value,
    }:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


def director_project_or_404(store: JobStore, project_id: str, user: dict) -> dict:
    try:
        project = store.get_director_project(project_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="工程不存在") from error
    if project.get("owner_user_id") != user["id"] and user["role"] not in {
        UserRole.SUPER_ADMIN.value, UserRole.ADMIN.value,
    }:
        raise HTTPException(status_code=404, detail="工程不存在")
    return project


def director_library_asset_or_404(store: JobStore, asset_id: str, user: dict) -> dict:
    try:
        asset = store.get_director_library_asset(asset_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="资产不存在") from error
    if asset.get("owner_user_id") != user["id"] and user["role"] not in {
        UserRole.SUPER_ADMIN.value, UserRole.ADMIN.value,
    }:
        raise HTTPException(status_code=404, detail="资产不存在")
    return asset


def public_director_project(record: dict, *, include_document: bool = True) -> dict:
    data = dict(record)
    data.pop("owner_user_id", None)
    if not include_document:
        data.pop("payload", None)
        data.pop("source_script", None)
    return data


def director_operation_or_404(store: JobStore, operation_id: str, user: dict) -> dict:
    try:
        operation = store.get_director_operation(operation_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="导演操作不存在") from error
    if operation.get("owner_user_id") != user["id"] and user["role"] not in {
        UserRole.SUPER_ADMIN.value, UserRole.ADMIN.value,
    }:
        raise HTTPException(status_code=404, detail="导演操作不存在")
    return operation


def public_director_operation(operation: dict) -> dict:
    data = dict(operation)
    data.pop("owner_user_id", None)
    return data


def director_content_conflict_http(error: DirectorProjectConflictError) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": "DIRECTOR_CONTENT_CONFLICT",
            "message": "工程已在其他窗口更新，请选择加载云端版本或明确覆盖。",
            "current_revision": error.current_project["content_revision"],
            "current_project": public_director_project(error.current_project),
        },
    )


def generation_item_or_404(store: JobStore, job_id: str, generation_item_id: str, user: dict) -> tuple[dict, dict]:
    job = job_or_404(store, job_id, user)
    item = next((
        item for round_data in job.get("rounds", []) for item in round_data.get("generation_items", [])
        if item["id"] == generation_item_id
    ), None)
    if item is None:
        raise HTTPException(status_code=404, detail="生成项不存在")
    return job, item


def attach_elapsed(record: dict) -> dict:
    finished_at = record.get("finished_at")
    if not finished_at and record.get("status") in FINISHED_STATUSES:
        finished_at = record.get("updated_at")
    record["finished_at"] = finished_at or None
    record["elapsed_ms"] = elapsed_ms_between(record.get("created_at"), record.get("finished_at"))
    raw_exec = record.get("execution_elapsed_ms")
    try:
        record["execution_elapsed_ms"] = int(raw_exec) if raw_exec is not None and raw_exec != "" else None
    except (TypeError, ValueError):
        record["execution_elapsed_ms"] = None
    return record


def public_reference(
    mode: str, index: int, url: str, count: int | None = None, name: str | None = None,
    ordinal: int | None = None,
) -> dict:
    data = {"index": index, "url": url}
    try:
        definition = workflow_for(mode)
    except KeyError:
        return data
    per_kind = bool(definition.reference_audio_limit or definition.reference_video_limit)
    if not (
        definition.accepts_video_reference or definition.accepts_audio_reference
        or definition.reference_slots or per_kind
    ):
        return data
    if per_kind:
        kind = reference_media_kind(name) if name else "image"
        label = {"image": "参考图", "audio": "参考音频", "video": "参考视频"}[kind]
        return {"index": index, "url": url, "kind": kind, "label": f"{label} {ordinal or index}"}
    labels = definition.reference_labels
    return {
        "index": index, "url": url, "kind": definition.reference_kind(index, count),
        "label": labels[index - 1] if index <= len(labels) else f"参考图 {index}",
    }


def public_reference_list(
    mode: str, base_url: str, count: int, names: list[str] | None = None,
) -> list[dict]:
    """把一个任务/轮次的参考素材转换成公开对象；按类型分槽的工作流按文件类型打标签。"""
    names = list(names or [])
    ordinals = {"image": 0, "audio": 0, "video": 0}
    references: list[dict] = []
    for index in range(1, count + 1):
        name = names[index - 1] if index - 1 < len(names) else None
        kind = reference_media_kind(name) if name else "image"
        ordinals[kind] += 1
        references.append(public_reference(mode, index, base_url(index), count, name, ordinals[kind]))
    return references


def public_job(job: dict) -> dict:
    data = dict(job)
    data["request_parameters"] = request_parameters(job)
    data.pop("submitted_options", None)
    data.pop("options_submitted", None)
    attach_elapsed(data)
    data["references"] = public_reference_list(
        job["mode"], lambda index: public_api_path(f"jobs/{job['id']}/references/{index}"),
        int(job.get("reference_count", 0)), job.get("references"),
    )
    data["outputs"] = []
    for output_index, raw_output in enumerate(job.get("outputs", [])):
        output = dict(raw_output)
        output.pop("_comfy_source", None)
        output.pop("_local_path", None)
        attach_output_cloud_url(output)
        if output_exposes_download(output):
            output["download_url"] = public_output_download_url(
                output, public_api_path(f"jobs/{job['id']}/outputs/{output_index}/download"),
            )
        else:
            output["download_url"] = None
        data["outputs"].append(output)
    public_rounds: list[dict] = []
    for round_data in job.get("rounds", []):
        public_round = dict(round_data)
        public_round["request_parameters"] = request_parameters(round_data)
        public_round.pop("submitted_options", None)
        public_round.pop("options_submitted", None)
        public_round["references"] = public_reference_list(
            round_data["mode"],
            lambda index: public_api_path(f"jobs/{job['id']}/rounds/{round_data['id']}/references/{index}"),
            int(round_data.get("reference_count", 0)), round_data.get("references"),
        )
        public_items: list[dict] = []
        for item in round_data.get("generation_items", []):
            public_item = dict(item)
            attach_elapsed(public_item)
            public_item.pop("comfy_prompt_id", None)
            public_item.pop("comfy_client_id", None)
            public_item.pop("comfy_phase", None)
            public_item.pop("cancel_requested", None)
            # Continuation workflows are server-side only; they can be megabytes.
            public_item.pop("refine_state", None)
            public_outputs: list[dict] = []
            for output_index, raw_output in enumerate(item.get("outputs", [])):
                output = dict(raw_output)
                output.pop("_comfy_source", None)
                output.pop("_local_path", None)
                attach_output_cloud_url(output)
                if output_exposes_download(output):
                    output["download_url"] = public_output_download_url(
                        output,
                        public_api_path(f"jobs/{job['id']}/generations/{item['id']}/outputs/{output_index}/download"),
                    )
                else:
                    output["download_url"] = None
                public_outputs.append(output)
            public_item["outputs"] = public_outputs
            public_items.append(public_item)
        public_round["generation_items"] = public_items
        attach_elapsed(public_round)
        public_rounds.append(public_round)
    data["rounds"] = public_rounds
    data.pop("owner_user_id", None)
    return data


_UPSCALE_ACTIVE_STATUSES = {
    JobStatus.QUEUED.value, JobStatus.RUNNING.value, JobStatus.INTERRUPTED.value,
}
upscale_capabilities_cache = TTLCache(ttl_seconds=30)


def active_upscale_job_for(store: JobStore, owner_user_id: str | None, source_job_id: str) -> dict | None:
    for job in store.list_jobs(owner_user_id, 200):
        if not is_upscale_workflow(job.get("mode") or ""):
            continue
        source = job.get("source") or {}
        if source.get("job_id") != source_job_id:
            continue
        if job.get("status") in _UPSCALE_ACTIVE_STATUSES:
            return job
    return None


def vsr_job_options_from_source(source_job: dict) -> dict:
    shape = source_video_shape(source_job.get("mode") or "", source_job.get("options") or {})
    if shape is None:
        return {}
    width, height, frames = shape
    return {"width": width, "height": height, "frames": frames}


def request_parameters(job: dict) -> list[dict]:
    try:
        definition = workflow_for(job["mode"])
    except KeyError:
        definition = None
        parameters = [
            {"name": "mode", "label": "工作流", "value": job["mode"], "visibility": "internal"},
            {"name": "prompt", "label": "创作提示词", "value": job["prompt"], "visibility": "primary"},
        ]
        if job.get("negative_prompt"):
            parameters.append({"name": "negative_prompt", "label": "负面提示词", "value": job["negative_prompt"], "visibility": "internal"})
        if job.get("image_size"):
            parameters.append({"name": "image_size", "label": "图片尺寸", "value": job["image_size"], "visibility": "internal"})
        if job.get("reference_count", 0):
            parameters.append({"name": "references", "label": "参考图", "value": job["reference_count"], "visibility": "primary"})
        return parameters
    definitions = {item["name"]: item for item in definition.payload()["parameters"]}
    parameters = [
        {"name": "mode", "label": definitions["mode"]["label"], "value": job["mode"], "visibility": "primary"},
        {"name": "prompt", "label": definitions["prompt"]["label"], "value": job["prompt"], "visibility": "primary"},
    ]
    if job.get("negative_prompt"):
        negative_definition = definitions.get("negative_prompt")
        parameters.append({
            "name": "negative_prompt",
            "label": negative_definition["label"] if negative_definition else "负面提示词",
            "value": job["negative_prompt"],
            "visibility": "primary" if negative_definition else "internal",
        })
    if job.get("image_size"):
        image_size_definition = definitions.get("image_size")
        parameters.append({
            "name": "image_size",
            "label": image_size_definition["label"] if image_size_definition else "图片尺寸",
            "value": job["image_size"],
            "visibility": "primary" if image_size_definition else "internal",
        })
    if job.get("reference_count", 0):
        parameter = {"name": "references", "label": definitions["references"]["label"], "value": job["reference_count"], "visibility": "primary"}
        if definition.accepts_video_reference or definition.accepts_audio_reference:
            parameter["unit"] = "份"
        parameters.append(parameter)

    option_schema = definitions.get("options", {}).get("schema", {})
    option_definitions = option_schema.get("properties", {})
    options = job.get("options") or {}
    visibility_values = {
        name: options.get(name, field_definition.get("default"))
        for name, field_definition in option_definitions.items()
    }
    for name in option_definitions:
        if not option_visible(option_definitions[name], visibility_values):
            continue
        value = options.get(name)
        if name == "quality" and value is None:
            value = quality_for_megapixels(option_schema, options.get("megapixels"))
        if value is not None:
            parameter = {
                "name": f"options.{name}",
                "label": option_definitions[name].get("label", name),
                "value": value,
                "visibility": option_definitions[name].get("ui_group", "internal"),
            }
            if option_definitions[name].get("unit"):
                parameter["unit"] = option_definitions[name]["unit"]
            parameters.append(parameter)
    return parameters


def safe_name(filename: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(filename).name)
    return cleaned or "upload.png"


async def save_upload(upload: UploadFile, destination: Path, *, max_bytes: int = MAX_UPLOAD_BYTES) -> None:
    total = 0
    with destination.open("wb") as target:
        while chunk := await upload.read(1024 * 1024):
            total += len(chunk)
            if total > max_bytes:
                target.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail=f"单份参考素材不能超过 {max_bytes // (1024 * 1024)} MB")
            target.write(chunk)


def workspace_image_aspect_ratio(mode: str, requested: str) -> str:
    """创作对话生图的比例兜底：模型给的比例不在当前生图工作流枚举内时回落到默认档。"""
    schema = (workflow_for(mode).option_schema or {}).get("properties", {}).get("aspect_ratio") or {}
    allowed = [str(item) for item in schema.get("enum") or []]
    value = str(requested or "").strip()
    if value and (not allowed or value in allowed):
        return value
    default = str(schema.get("default") or "1:1")
    for candidate in (default, "1:1", "auto"):
        if not allowed or candidate in allowed:
            return candidate
    return allowed[0]


def wait_for_workspace_image(
    store: Any, job_id: str, *, mode: str, prompt: str, aspect_ratio: str,
    resource_storage: Any = None, timeout: float = 300, interval: float = 1.5,
) -> dict:
    """轮询创作对话生图任务，成功后返回对话图片 part 所需的数据。"""
    deadline = time.monotonic() + timeout
    while True:
        job = store.get(job_id)
        status = str(job.get("status") or "")
        if status in {"succeeded", "partial"}:
            url = job_asset_image_url(job, kind="image", resource_storage=resource_storage)
            if not url:
                raise ValueError("图片生成完成但没有可用图片")
            try:
                model_label = workflow_for(mode).name
            except KeyError:
                model_label = mode
            return {
                "job_id": job_id,
                "url": url,
                "prompt": prompt,
                "model": mode,
                "model_label": model_label,
                "aspect_ratio": aspect_ratio,
            }
        if status in {"failed", "cancelled", "interrupted"}:
            raise ValueError(str(job.get("error") or "图片生成失败"))
        if time.monotonic() > deadline:
            raise ValueError("图片生成超时，请稍后重试")
        time.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.results_dir.mkdir(exist_ok=True)
    settings.uploads_dir.mkdir(parents=True, exist_ok=True)
    settings.staging_dir.mkdir(parents=True, exist_ok=True)
    database = settings.runtime_database()
    auth_store = AuthStore(database)
    store = JobStore(database)
    app.state.mcp_store = McpStore(database)
    enterprise_byok = EnterpriseByokService(store, settings.credential_key)
    install_byok_service(enterprise_byok)
    qiniu_provider = QiniuProviderService(store, settings.credential_key)
    resource_storage = qiniu_provider.enabled_storage() or create_resource_storage(settings.resource_provider, settings.staging_dir)
    grs_provider = GrsProviderService(store, settings.credential_key)
    set_catalog_lookup(store.get_grs_image_model)
    openai_image_provider = OpenAIImageProviderService(store, settings.credential_key)
    set_openai_catalog_lookup(store.get_openai_image_model)
    llm_provider = LlmProviderService(store, settings.credential_key)
    vlm_provider = VlmProviderService(store, settings.credential_key)
    tts_provider = TtsProviderService(store, settings.credential_key)
    mail_provider = MailProviderService(store, settings.credential_key)
    comfy_provider = ComfyProviderService(store, settings.comfy_url)
    comfy = ComfyService(settings, resource_storage, url_resolver=comfy_provider.current_url)
    worker = JobWorker(store, comfy, grs_provider, resource_storage, openai_provider=openai_image_provider)
    hardware_cache = TTLCache(ttl_seconds=60)

    def resolve_hardware_profile() -> dict | None:
        """ComfyUI 机器配置探测：采样步数与模型体积等内部参数据此自动托管。"""
        def probe() -> dict | None:
            stats = comfy.system_stats()
            if not stats:
                return None
            return {
                "ram_total": comfy_ram_total_bytes(stats),
                "vram_total": comfy_vram_total_bytes(stats),
                "gpu": comfy_vram_device_name(stats),
            }
        try:
            return hardware_cache.get_or_create("comfy-hardware", probe)
        except Exception:
            return None

    set_hardware_profile_resolver(resolve_hardware_profile)
    app.state.auth_store = auth_store
    app.state.store = store
    app.state.enterprise_byok = enterprise_byok
    app.state.credits = CreditService(store)
    app.state.library_cache = EpochCache(max_entries=16)
    app.state.media_index = MediaOutputIndex(store)
    app.state.health_cache = TTLCache(ttl_seconds=10)
    app.state.canvas_store = CanvasStore(store)
    app.state.resource_storage = resource_storage
    app.state.grs_provider = grs_provider
    app.state.openai_image_provider = openai_image_provider
    app.state.qiniu_provider = qiniu_provider
    app.state.llm_provider = llm_provider
    app.state.vlm_provider = vlm_provider
    app.state.tts_provider = tts_provider
    app.state.mail_provider = mail_provider
    app.state.comfy_provider = comfy_provider
    MusicJobService.configure(store, settings.credential_key, resource_storage)
    app.state.music_jobs = MusicJobService
    app.state.provider_limits = ProviderLimitManager(store, default_video_inflight=settings.cloud_video_max_concurrency)
    previous_provider_limits = install_provider_limits(app.state.provider_limits)
    cloud_video_service = CloudVideoService.configure(store, settings.credential_key, resource_storage)
    set_dashscope_models_lookup(cloud_video_service.enabled_dashscope_video_models)
    app.state.cloud_video = CloudVideoService
    app.state.worker = worker
    director_operations = DirectorOperationService(
        store,
        llm_provider=llm_provider,
        vlm_provider=vlm_provider,
        worker=worker,
        resource_storage=resource_storage,
        credits=app.state.credits,
    )
    app.state.director_operations = director_operations
    app.state.desktop_delivery_tickets = DesktopDeliveryTickets()
    store.interrupt_stale_director_pipelines()
    store.interrupt_stale_director_operations()
    # SQLite test apps own no MySQL media queue. Startup recovery must never
    # claim or interrupt the real workbench's paid jobs during a regression run.
    if database.dialect == "mysql":
        ensure_schema()
        ensure_lease_schema()
        EpisodeVideoService.recover_orphaned_jobs()
        ProjectDetailService.recover_interrupted_image_jobs()
        H3PromptJobService.recover_interrupted_jobs()
        ShotPlanJobService.recover_interrupted_jobs()
        AssetExtractionJobService.recover_interrupted_jobs()
        TtsGenerationJobService.recover_interrupted_jobs()
        MusicJobService.recover_interrupted_jobs()
        AiGenerationService.recover_orphaned_jobs()
    app.state.director_assistant = AssistantService(store, llm_provider, settings.uploads_dir, vlm_provider, credits=app.state.credits)
    app.state.director_assistant.recover()
    workspace_loop = asyncio.get_running_loop()

    def workspace_generate_image(owner: str, prompt: str, aspect_ratio: str = "") -> dict:
        """创作空间 generate_image 工具：复用 GRS 生图任务链路，同步等待任务完成后返回图片地址。"""
        try:
            user = auth_store.get_user(owner)
        except KeyError as error:
            raise ValueError("账号不存在，无法生成图片") from error
        mode = default_image_workflow_id(grs_provider)
        ratio = workspace_image_aspect_ratio(mode, aspect_ratio)
        try:
            submitted = asyncio.run_coroutine_threadsafe(
                submit_generation(
                    user=user, mode=mode, prompt=prompt,
                    options=json.dumps({"aspect_ratio": ratio}, ensure_ascii=False),
                    title=f"创作对话生图：{prompt[:40]}", origin="tools",
                ),
                workspace_loop,
            ).result(timeout=90)
        except HTTPException as error:
            raise ValueError(str(error.detail)) from error
        except (FutureTimeoutError, TimeoutError) as error:
            raise ValueError("提交图片生成任务超时，请稍后重试") from error
        job_id = str(submitted.get("id") or "")
        if not job_id:
            raise ValueError("图片任务创建失败")
        return wait_for_workspace_image(
            store, job_id, mode=mode, prompt=prompt, aspect_ratio=ratio,
            resource_storage=resource_storage,
        )

    app.state.workspace_assistant = WorkspaceAssistantService(
        store, llm_provider, settings.uploads_dir, credits=app.state.credits, vlm_provider=vlm_provider,
        image_generator=workspace_generate_image,
    )
    app.state.workspace_assistant.recover()

    def canvas_workflows_for(owner: str) -> list:
        return filter_workflow_definitions(app.state.store, owner, listed_workflows())

    def canvas_workflow_availability(definition) -> tuple[bool, str | None]:
        if is_grs_image_workflow(definition.id):
            return app.state.grs_provider.availability(definition.id)
        if is_openai_image_workflow(definition.id):
            return app.state.openai_image_provider.availability(definition.id)
        if is_cloud_video_workflow(definition.id):
            return _cloud_provider_availability(definition.cloud_provider, definition.id)
        return True, None

    def canvas_library_entries(owner: str) -> list:
        return _library_entries(owner)

    app.state.canvas_assistant = CanvasAssistantService(
        store, llm_provider, app.state.canvas_store, credits=app.state.credits,
        workflows_for=canvas_workflows_for,
        workflow_availability=canvas_workflow_availability,
        library_provider=canvas_library_entries,
        uploads_dir=settings.uploads_dir,
        vlm_provider=vlm_provider,
    )
    app.state.canvas_assistant.recover()
    app.state.script_diagnosis = DiagnosisService(store, llm_provider)
    app.state.script_diagnosis.repo.recover()
    try:
        await worker.start()
        async with app.state.mcp_prepare_transport().run():
            yield
    finally:
        try:
            app.state.script_diagnosis.stop()
            set_catalog_lookup(None)
            set_openai_catalog_lookup(None)
            set_dashscope_models_lookup(None)
            await director_operations.stop()
            await worker.stop()
            cloud_video_service.shutdown_video_capacity()
        finally:
            install_provider_limits(previous_provider_limits)



app = FastAPI(
    title="ZLY AI 视频创作平台 API",
    version="2.0.0",
    summary="带企业账号隔离与浏览器本地资源交付的 ComfyUI 工作台 API。",
    description=(
        "监听本机与局域网 IPv4 地址的 `7865` 端口。除健康检查和登录初始化外，业务接口需要会话认证；"
        "任务创建使用 `multipart/form-data`，参考图按上传顺序传入 `references`；生成状态请轮询任务接口。"
    ),
    openapi_url="/api/openapi.json",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_tags=[
        {"name": "MCP", "description": "账号隔离的 MCP OAuth 授权、客户端连接与有序参考图。"},
        {"name": "画布", "description": "账号隔离的无限画布、JSON 草稿保存与历史版本。"},
        {"name": "系统", "description": "工作台与固定 ComfyUI 实例的可用性。"},
        {"name": "账号", "description": "首次初始化、登录会话与密码。"},
        {"name": "管理后台", "description": "管理员创建、启停、授权和重置员工账号。"},
        {"name": "工作流", "description": "可用生成模式及其输入能力。"},
        {"name": "任务", "description": "创建、查询生成任务。任务由单 worker 串行执行。"},
        {"name": "资源", "description": "把临时结果交付到员工电脑并清理服务器暂存。"},
        {"name": "作品库", "description": "已生成媒体的列表与文件访问。"},
        {"name": "创作台", "description": "创作页面需要的供应商状态与余额快照。"},
        {"name": "大模型", "description": "提示词优化服务与 MiniMax H3 技能。"},
        {"name": "导演台", "description": "员工隔离的导演工程库：Recipe 双引擎、画风目录、9 Agent 流水线与批量短视频。"},
        {"name": "智能剪辑", "description": "分集剪辑工程、素材导入、三轨时间线与 MP4 / JSON / XML / OTIO / 剪映基础草稿导出。"},
        {"name": "复刻台", "description": "参考片拉片复刻：上传成片，自动分镜反推提示词与深度视频，用 Wan VACE 深度控制批量转绘。"},
        {"name": "导演台2", "description": "AI Media Studio：按项目组织的内容库、资产库、剧集工坊与全部任务（复刻自 dev0914）。"},
        {"name": "灵感示例", "description": "示例库：管理员把真实出片冻结成可复现配方，所有用户浏览并一键回填创作台。"},
        {"name": "音乐", "description": "远端 YuE2 Studio 音乐生成：任务提交、状态轮询与成品曲库。"},
        {"name": "创作空间", "description": "独立于剧本工程的自由创作对话：自定义专家、通用 Skill 包、知识库与联网检索。"},
        {"name": "积分", "description": "用户积分账户、流水与提交预估；管理端充值调整与价格表。"},
    ],
    lifespan=lifespan,
)

register_project_routes(app, current_user=current_user, mutating_user=mutating_user, session_cookie=SESSION_COOKIE)
register_featured_work_routes(
    app,
    current_user=current_user,
    mutating_admin_user=mutating_admin_user,
    canvas_store=lambda: app.state.canvas_store,
    resource_storage=lambda: getattr(app.state, "resource_storage", None),
)
register_featured_music_routes(
    app,
    current_user=current_user,
    mutating_admin_user=mutating_admin_user,
)
register_showcase_routes(
    app,
    current_user=current_user,
    mutating_admin_user=mutating_admin_user,
)
register_assistant_routes(app, current_user=current_user, mutating_user=mutating_user)
register_canvas_assistant_routes(app, current_user=current_user, mutating_user=mutating_user)
register_workspace_assistant_routes(app, current_user=current_user, mutating_user=mutating_user)
register_styling_asset_routes(app, current_user=current_user, root=settings.styling_assets_dir)
register_diagnosis_routes(app, current_user=current_user, mutating_user=mutating_user)
register_dsh_routes(app)
app.add_middleware(RequestLogMiddleware)


@app.exception_handler(RequestValidationError)
async def request_validation_log(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = jsonable_encoder(exc.errors())
    write_request_log(
        "422",
        {
            "method": request.method,
            "path": request.url.path,
            "errors": errors,
            "body": exc.body if isinstance(exc.body, (dict, list, str, int, float, bool)) else None,
        },
    )
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(EnterpriseModelForbiddenError)
async def enterprise_model_forbidden(request: Request, exc: EnterpriseModelForbiddenError) -> JSONResponse:
    """企业模型访问策略拦截（任务提交 / LLM·VLM 调用 / 导演台链路）统一转 403。"""
    return JSONResponse(status_code=403, content={"detail": str(exc)})


@app.exception_handler(LlmRateLimitError)
async def llm_rate_limited(_: Request, exc: LlmRateLimitError) -> JSONResponse:
    headers = {"Retry-After": str(max(1, math.ceil(exc.retry_after)))} if exc.retry_after is not None else None
    return JSONResponse(status_code=429, content={"detail": str(exc)}, headers=headers)


def public_openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title, version=app.version, description=app.description,
        routes=app.routes, tags=app.openapi_tags,
    )
    schema = enrich_openapi_documentation(schema)
    if settings.public_api_prefix != "/api":
        schema["paths"] = {
            path.removeprefix("/api") or "/": operation
            for path, operation in schema["paths"].items()
        }
        schema["servers"] = [{"url": settings.public_api_prefix, "description": "公开工作台 API"}]
    app.openapi_schema = schema
    return schema


app.openapi = public_openapi


@app.get("/api/auth/status", response_model=AuthStatusResponse, tags=["账号"], summary="获取登录与初始化状态")
def authentication_status(request: Request) -> dict:
    auth_store: AuthStore = app.state.auth_store
    setup_required = auth_store.setup_required()
    token = request.cookies.get(SESSION_COOKIE)
    user = auth_store.user_for_session(token)
    if user is None:
        return {"setup_required": setup_required, "authenticated": False}
    return auth_payload(user, token)


@app.post("/api/auth/setup", response_model=AuthStatusResponse, tags=["账号"], summary="初始化首位超级管理员")
def setup_admin(payload: SetupAdminRequest, request: Request, response: Response) -> dict:
    if client_ip(request) not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        raise HTTPException(status_code=403, detail="首次管理员只能在工作站本机初始化")
    auth_store: AuthStore = app.state.auth_store
    if not auth_store.setup_required():
        raise HTTPException(status_code=409, detail="工作台已经完成初始化")
    try:
        user = auth_store.create_user(
            payload.username, payload.display_name, payload.password,
            UserRole.SUPER_ADMIN, must_change_password=False, email=payload.email,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    migrated_jobs = app.state.store.assign_unowned(user["id"])
    token, _ = auth_store.create_session(user["id"])
    set_session_cookie(response, token)
    auth_store.audit(
        "setup_admin", "user", actor_user_id=user["id"], target_id=user["id"],
        detail=f"接管 {migrated_jobs} 个历史任务", ip_address=client_ip(request),
    )
    return auth_payload(user, token)


@app.post("/api/auth/login", response_model=AuthStatusResponse, tags=["账号"], summary="账号登录（支持账号名或绑定邮箱）")
def login(payload: LoginRequest, request: Request, response: Response) -> dict:
    auth_store: AuthStore = app.state.auth_store
    if auth_store.setup_required():
        raise HTTPException(status_code=409, detail="请先在工作站本机完成管理员初始化")
    key = rate_limit_key(request, payload.username)
    enforce_login_limit(key)
    user = auth_store.authenticate(payload.username, payload.password)
    if user is None:
        record_login_failure(key)
        auth_store.audit(
            "login_failed", "session", detail=f"identifier={payload.username.strip().lower()}",
            ip_address=client_ip(request),
        )
        raise HTTPException(status_code=401, detail="账号或密码错误")
    clear_login_failure_key(key)
    token, _ = auth_store.create_session(user["id"])
    set_session_cookie(response, token)
    auth_store.audit("login", "session", actor_user_id=user["id"], ip_address=client_ip(request))
    return auth_payload(user, token)


@app.post("/api/auth/logout", tags=["账号"], summary="退出登录")
def logout(request: Request, response: Response, user: Annotated[dict, Depends(csrf_user)]) -> dict:
    app.state.auth_store.revoke_session(request.state.session_token)
    app.state.auth_store.audit("logout", "session", actor_user_id=user["id"], ip_address=client_ip(request))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@app.post("/api/auth/password", response_model=AuthStatusResponse, tags=["账号"], summary="修改当前账号密码")
def change_password(
    payload: ChangePasswordRequest, request: Request, response: Response,
    user: Annotated[dict, Depends(csrf_user)],
) -> dict:
    auth_store: AuthStore = app.state.auth_store
    if auth_store.verify_credentials(user["username"], payload.current_password) is None:
        raise HTTPException(status_code=422, detail="当前密码不正确")
    try:
        updated = auth_store.set_password(user["id"], payload.new_password, must_change_password=False)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    token, _ = auth_store.create_session(user["id"])
    set_session_cookie(response, token)
    auth_store.audit("change_password", "user", actor_user_id=user["id"], target_id=user["id"], ip_address=client_ip(request))
    return auth_payload(updated, token)


@app.patch("/api/auth/profile", response_model=AuthStatusResponse, tags=["账号"], summary="修改当前账号姓名与找回邮箱")
def update_profile(
    payload: UpdateProfileRequest, request: Request,
    user: Annotated[dict, Depends(csrf_user)],
) -> dict:
    auth_store: AuthStore = app.state.auth_store
    update_email = payload.email is not None
    normalized_email: str | None = None
    if update_email:
        email_text = (payload.email or "").strip()
        if email_text:
            try:
                normalized_email = validate_email(email_text)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
        if normalized_email != (user.get("email") or None):
            if not payload.current_password or auth_store.verify_credentials(
                user["username"], payload.current_password,
            ) is None:
                raise HTTPException(status_code=422, detail="修改找回邮箱需要验证当前密码")
    try:
        updated = auth_store.update_user(
            user["id"], display_name=payload.display_name,
            email=normalized_email, update_email=update_email,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    auth_store.audit(
        "update_profile", "user", actor_user_id=user["id"], target_id=user["id"],
        detail=f"email={'set' if update_email else 'unchanged'}", ip_address=client_ip(request),
    )
    return auth_payload(updated, request.state.session_token)


def _profile_avatar_storage() -> ResourceStorage:
    storage = getattr(app.state, "resource_storage", None)
    if storage is None or storage.provider_id != "qiniu":
        raise HTTPException(status_code=503, detail="头像存储尚未启用，请联系管理员")
    return storage


def _delete_profile_avatar(storage: ResourceStorage, key: str) -> None:
    try:
        storage.delete(key)
    except Exception:
        logging.getLogger(__name__).warning("清理账号旧头像失败", exc_info=True)


@app.get(
    "/api/auth/avatar/{version}", response_class=RedirectResponse, status_code=307,
    tags=["账号"], summary="查看当前账号头像",
)
def get_profile_avatar(version: str, user: Annotated[dict, Depends(current_user)]) -> RedirectResponse:
    key = app.state.auth_store.get_avatar_key(user["id"])
    if not key or profile_avatar_version(key) != version:
        raise HTTPException(status_code=404, detail="头像不存在")
    url = _profile_avatar_storage().download_url(key)
    if not url:
        raise HTTPException(status_code=502, detail="暂时无法读取头像")
    return RedirectResponse(url, headers={"Cache-Control": "private, no-store"})


@app.post("/api/auth/avatar", response_model=AuthStatusResponse, tags=["账号"], summary="上传或更换当前账号头像")
def upload_profile_avatar(
    request: Request, background_tasks: BackgroundTasks,
    file: Annotated[UploadFile, File(description="JPG、PNG 或 WebP 头像图片，最大 5 MiB")],
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    content = file.file.read(MAX_PROFILE_AVATAR_BYTES + 1)
    if len(content) > MAX_PROFILE_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="头像文件不能超过 5 MB")
    try:
        avatar = normalize_profile_avatar(content)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    storage = _profile_avatar_storage()
    try:
        stored = storage.store_bytes("account-avatars", "avatar.webp", avatar)
    except (OSError, RuntimeError, ValueError) as error:
        logging.getLogger(__name__).warning("上传账号头像失败", exc_info=True)
        raise HTTPException(status_code=502, detail="头像上传失败，请稍后重试") from error

    auth_store: AuthStore = app.state.auth_store
    try:
        updated, previous_key = auth_store.replace_avatar(user["id"], stored.key)
    except KeyError as error:
        _delete_profile_avatar(storage, stored.key)
        raise HTTPException(status_code=409, detail="账号状态已变化，请重新登录") from error
    except Exception:
        # A failed commit can leave its outcome unknown. Delete only after checking the stored key.
        try:
            current_key = auth_store.get_avatar_key(user["id"])
        except Exception:
            logging.getLogger(__name__).warning("头像保存失败后无法确认对象归属", exc_info=True)
        else:
            if current_key != stored.key:
                _delete_profile_avatar(storage, stored.key)
        raise

    if previous_key and previous_key != stored.key:
        background_tasks.add_task(_delete_profile_avatar, storage, previous_key)
    return auth_payload(updated, request.state.session_token)


@app.post(
    "/api/auth/password/email-challenge",
    response_model=PasswordEmailChallengeResponse,
    tags=["账号"],
    summary="忘记密码：向绑定邮箱发送重置验证码",
)
async def password_email_challenge(payload: PasswordEmailChallengeRequest, request: Request) -> dict:
    auth_store: AuthStore = app.state.auth_store
    mail_provider: MailProviderService = app.state.mail_provider
    if auth_store.setup_required():
        raise HTTPException(status_code=409, detail="请先在工作站本机完成管理员初始化")
    available, reason = mail_provider.availability()
    if not available:
        raise HTTPException(status_code=503, detail=reason or "邮件服务尚未配置，请联系管理员重置密码")
    normalized_email = normalize_email(payload.email)
    key = f"mail-send:{rate_limit_key(request, normalized_email)}"
    enforce_login_limit(key, detail="验证码发送过于频繁，请稍后再试")
    masked = mask_email(normalized_email)
    user = auth_store.get_user_by_email(normalized_email)
    if user is None:
        # 不暴露账号是否存在：统一返回已受理，实际不发送邮件。
        record_login_failure(key)
        return {"sent": True, "masked_email": masked, "expires_in_minutes": RESET_CODE_TTL_MINUTES}
    code = f"{secrets.randbelow(1_000_000):06d}"
    auth_store.set_password_reset_code(user["id"], code)
    try:
        await asyncio.to_thread(
            mail_provider.send_password_reset,
            to=str(user.get("email") or normalized_email),
            code=code,
            display_name=user.get("display_name"),
            ttl_minutes=RESET_CODE_TTL_MINUTES,
        )
    except MailProviderError as error:
        record_login_failure(key)
        auth_store.clear_password_reset_code(user["id"])
        auth_store.audit(
            "password_reset_email_failed", "user", target_id=user["id"],
            detail=str(error)[:200], ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail="验证码邮件发送失败，请稍后重试或联系管理员") from error
    auth_store.audit(
        "password_reset_email_sent", "user", target_id=user["id"], ip_address=client_ip(request),
    )
    return {"sent": True, "masked_email": masked, "expires_in_minutes": RESET_CODE_TTL_MINUTES}


@app.post(
    "/api/auth/password/email-reset",
    response_model=AuthStatusResponse,
    tags=["账号"],
    summary="忘记密码：校验邮箱验证码并重置密码",
)
def password_email_reset(
    payload: PasswordEmailResetRequest, request: Request, response: Response,
) -> dict:
    auth_store: AuthStore = app.state.auth_store
    normalized_email = normalize_email(payload.email)
    key = f"mail-verify:{rate_limit_key(request, normalized_email)}"
    enforce_login_limit(key, detail="验证码错误次数过多，请重新获取验证码")
    user = auth_store.get_user_by_email(normalized_email)
    if user is None or not auth_store.consume_password_reset_code(user["id"], payload.code.strip()):
        record_login_failure(key)
        auth_store.audit(
            "password_reset_failed", "session", detail=f"email={normalized_email}",
            ip_address=client_ip(request),
        )
        raise HTTPException(status_code=400, detail="验证码不正确或已过期")
    try:
        updated = auth_store.set_password(user["id"], payload.new_password, must_change_password=False)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    clear_login_failure_key(key)
    token, _ = auth_store.create_session(updated["id"])
    set_session_cookie(response, token)
    auth_store.audit(
        "password_reset", "user", actor_user_id=updated["id"], target_id=updated["id"],
        detail="via email code", ip_address=client_ip(request),
    )
    return auth_payload(updated, token)


@app.get("/api/admin/users", response_model=list[UserResponse], tags=["管理后台"], summary="列出员工账号")
def list_users(_: Annotated[dict, Depends(admin_user)]) -> list[dict]:
    users = app.state.auth_store.list_users()
    for user in users:
        blocked_seconds = login_block_remaining_seconds(user)
        user["login_blocked"] = blocked_seconds > 0
        user["login_blocked_seconds"] = blocked_seconds
    _attach_enterprise_names(users)
    return users


def _attach_enterprise_names(users: list[dict]) -> None:
    """给账号列表补 enterprise_name（企业被删/表缺失时留空）。"""
    if not users:
        return
    names: dict[str, str] = {}
    try:
        for enterprise in app.state.store.list_enterprises():
            names[enterprise["id"]] = enterprise["name"]
    except Exception:
        names = {}
    for user in users:
        enterprise_id = user.get("enterprise_id")
        user["enterprise_name"] = names.get(enterprise_id) if enterprise_id else None


def _enterprise_or_404(enterprise_id: str) -> dict:
    try:
        return app.state.store.get_enterprise(enterprise_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="企业不存在") from error


def _validate_enterprise_binding(enterprise_id: str | None) -> None:
    """创建/更新账号时的企业归属校验：企业必须存在且未停用。"""
    if not enterprise_id:
        return
    enterprise = _enterprise_or_404(enterprise_id)
    if enterprise.get("status") != "active":
        raise HTTPException(status_code=409, detail="企业已停用，无法分配账号")


def ensure_manageable_role(actor: dict, role: UserRole) -> None:
    if actor["role"] == UserRole.ADMIN.value and role != UserRole.EMPLOYEE:
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")


@app.post("/api/admin/users", response_model=UserResponse, status_code=201, tags=["管理后台"], summary="创建员工账号")
def create_user(
    payload: CreateUserRequest, request: Request, actor: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    ensure_manageable_role(actor, payload.role)
    _validate_enterprise_binding(payload.enterprise_id)
    try:
        user = app.state.auth_store.create_user(
            payload.username, payload.display_name, payload.password, payload.role,
            must_change_password=True, email=payload.email, enterprise_id=payload.enterprise_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "create_user", "user", actor_user_id=actor["id"], target_id=user["id"],
        detail=f"role={user['role']},enterprise={user.get('enterprise_id') or '-'}", ip_address=client_ip(request),
    )
    _attach_enterprise_names([user])
    return user


@app.post(
    "/api/admin/users/batch", response_model=BatchCreateUsersResponse, status_code=201,
    tags=["管理后台"], summary="按企业批量创建员工账号",
)
def batch_create_users(
    payload: BatchCreateUsersRequest, request: Request,
    actor: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _validate_enterprise_binding(payload.enterprise_id)
    try:
        users = app.state.auth_store.create_users_bulk(
            enterprise_id=payload.enterprise_id,
            username_prefix=payload.username_prefix,
            start_index=payload.start_index,
            count=payload.count,
            display_name_prefix=payload.display_name_prefix,
            password=payload.password,
        )
    except BatchUsernameConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "batch_create_users", "enterprise", actor_user_id=actor["id"],
        target_id=payload.enterprise_id,
        detail=f"count={len(users)},range={users[0]['username']}-{users[-1]['username']}",
        ip_address=client_ip(request),
    )
    return {
        "enterprise_id": payload.enterprise_id,
        "count": len(users),
        "first_username": users[0]["username"],
        "last_username": users[-1]["username"],
        "users": [
            {
                "id": user["id"], "username": user["username"],
                "display_name": user["display_name"], "enterprise_id": user.get("enterprise_id"),
            }
            for user in users
        ],
    }


@app.patch("/api/admin/users/{user_id}", response_model=UserResponse, tags=["管理后台"], summary="更新员工姓名、角色或状态")
def update_user(
    user_id: str, payload: UpdateUserRequest, request: Request,
    actor: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    try:
        target = app.state.auth_store.get_user(user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    # model_fields_set 区分「未传」与「显式传 null 解除企业归属」。
    update_enterprise = "enterprise_id" in payload.model_fields_set
    if update_enterprise:
        _validate_enterprise_binding(payload.enterprise_id)
    if (
        actor["role"] == UserRole.ADMIN.value
        and target["role"] != UserRole.EMPLOYEE.value
        and (payload.role is not None or payload.is_active is not None
             or payload.email is not None or update_enterprise)
    ):
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")
    if payload.role is not None:
        ensure_manageable_role(actor, payload.role)
    removing_last_super_admin = (
        target["role"] == UserRole.SUPER_ADMIN.value
        and (payload.role not in {None, UserRole.SUPER_ADMIN} or payload.is_active is False)
        and app.state.auth_store.active_super_admin_count() <= 1
    )
    if removing_last_super_admin:
        raise HTTPException(status_code=409, detail="不能停用或降级最后一个超级管理员")
    if actor["id"] == user_id and payload.is_active is False:
        raise HTTPException(status_code=409, detail="不能停用当前登录账号")
    update_email = payload.email is not None
    normalized_email: str | None = None
    if update_email and (payload.email or "").strip():
        try:
            normalized_email = validate_email(payload.email or "")
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    try:
        updated = app.state.auth_store.update_user(
            user_id, display_name=payload.display_name, role=payload.role, is_active=payload.is_active,
            email=normalized_email, update_email=update_email,
            enterprise_id=payload.enterprise_id, update_enterprise=update_enterprise,
        )
    except LastSuperAdminError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    app.state.auth_store.audit(
        "update_user", "user", actor_user_id=actor["id"], target_id=user_id,
        detail=f"display_name={updated['display_name']},role={updated['role']},active={updated['is_active']},enterprise={updated.get('enterprise_id') or '-'}",
        ip_address=client_ip(request),
    )
    _attach_enterprise_names([updated])
    if update_enterprise and target.get("enterprise_id") and target.get("enterprise_id") != updated.get("enterprise_id"):
        app.state.store.delete_enterprise_member_quota(target["enterprise_id"], user_id)
    return updated


@app.post("/api/admin/users/{user_id}/reset-password", response_model=UserResponse, tags=["管理后台"], summary="重置员工密码")
def reset_user_password(
    user_id: str, payload: ResetPasswordRequest, request: Request,
    actor: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    try:
        target = app.state.auth_store.get_user(user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    if actor["role"] == UserRole.ADMIN.value and target["role"] != UserRole.EMPLOYEE.value:
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")
    try:
        updated = app.state.auth_store.set_password(user_id, payload.password, must_change_password=True)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    cleared_login_blocks = clear_login_failures_for_username(target["username"])
    app.state.auth_store.audit(
        "reset_password", "user", actor_user_id=actor["id"], target_id=user_id,
        detail=f"cleared_login_blocks={cleared_login_blocks}", ip_address=client_ip(request),
    )
    return updated


@app.post(
    "/api/admin/users/{user_id}/unlock-login", response_model=UnlockLoginResponse,
    tags=["管理后台"], summary="解除员工登录失败锁定",
)
def unlock_user_login(
    user_id: str, request: Request, actor: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    """Clear the 15-minute failed-login block without touching the password.

    Only administrators may clear it: the block exists to slow down password guessing,
    so letting the blocked client lift it would defeat the purpose.
    """
    try:
        target = app.state.auth_store.get_user(user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    if actor["role"] == UserRole.ADMIN.value and target["role"] != UserRole.EMPLOYEE.value:
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")
    cleared = clear_login_failures_for_identifiers(*login_identifiers(target))
    app.state.auth_store.audit(
        "unlock_login", "user", actor_user_id=actor["id"], target_id=user_id,
        detail=f"cleared_login_blocks={cleared}", ip_address=client_ip(request),
    )
    return {
        "ok": True,
        "cleared": cleared,
        "username": target["username"],
        "login_blocked_seconds": login_block_remaining_seconds(target),
    }


@app.get("/api/storage", response_model=StorageCapabilityResponse, tags=["资源"], summary="获取资源交付能力")
def storage_capability(_: Annotated[dict, Depends(current_user)]) -> dict:
    return {
        "provider": app.state.resource_storage.provider_id,
        "delivery": "browser-directory",
        "temporary_server_staging": not app.state.resource_storage.persistent_outputs,
        "requires_local_directory": not app.state.resource_storage.persistent_outputs,
        "qiniu_compatible": True,
    }


@app.get("/api/health", response_model=HealthResponse, tags=["系统"], summary="检查服务状态")
def health() -> dict:
    provider = app.state.grs_provider
    config = provider.public_config()
    comfy_provider = getattr(app.state, "comfy_provider", None)
    url_resolver = comfy_provider.current_url if comfy_provider is not None else None
    comfy_url = url_resolver() if url_resolver is not None else settings.comfy_url
    comfy_status = app.state.health_cache.get_or_create(
        comfy_url,
        lambda: ComfyService(settings, url_resolver=url_resolver).health(),
    )
    return {
        "webui": "ok",
        "comfy": comfy_status,
        "grs": {
            "configured": config["has_api_key"],
            "enabled": config["enabled"],
            "credential_ready": config["credential_ready"],
            "available": config["available"],
            "last_test_status": config["last_test_status"],
            "last_test_at": config["last_test_at"],
            "message": config["unavailable_reason"] or config["last_test_message"],
        },
    }


def _cloud_provider_availability(
    provider: str | None, workflow_id: str | None = None, *, api_key: str | None = None,
) -> tuple[bool, str | None]:
    """云端视频供应商可用性：未初始化/未启用/缺 Key 时返回可读原因；api_key 为企业 BYOK 覆盖。"""
    available, reason = False, "云端视频服务尚未初始化。"
    if provider and hasattr(app.state, "cloud_video"):
        try:
            service = CloudVideoService.instance()
            if workflow_id is None or not dashscope_profile_for_workflow(workflow_id):
                return service.availability(provider, api_key=api_key)
            return service.workflow_availability(provider, workflow_id, api_key=api_key)
        except CloudVideoError as error:
            available, reason = False, str(error)
    return available, reason


def _attach_billing(payload: dict, definition) -> dict:
    """把积分计价语义与选项价格标注挂到 /api/modes 返回体（游客也可看价格）。"""
    credits = getattr(app.state, "credits", None)
    if credits is None:
        return payload
    billing = credits.billing_info(definition.id)
    if billing is None:
        return payload
    payload["billing"] = billing
    if is_grs_image_workflow(definition.id) or is_openai_image_workflow(definition.id):
        # 生图 credit_cost 原始值是上游积分标价；展示口径统一按计费换算成平台积分，游客兜底「N 积分/张」与实扣一致。
        provider_model = (
            ((definition.option_schema or {}).get("properties") or {}).get("provider_model") or {}
        ).get("default")
        payload["credit_cost"] = credits.grs_image_unit_price(
            definition.id, str(provider_model) if provider_model else None,
        )
    if is_cloud_video_workflow(definition.id):
        apply_billing_option_hints(
            payload, definition,
            billing.get("resolved_unit_by_variant") or billing.get("unit_by_variant"),
        )
    return payload


def mode_payload(definition) -> dict:
    payload = definition.payload()
    if is_grs_image_workflow(definition.id):
        available, reason = app.state.grs_provider.availability(definition.id)
        payload["available"] = available
        payload["unavailable_reason"] = reason
    elif is_openai_image_workflow(definition.id):
        available, reason = app.state.openai_image_provider.availability(definition.id)
        payload["available"] = available
        payload["unavailable_reason"] = reason
    elif is_cloud_video_workflow(definition.id):
        available, reason = _cloud_provider_availability(definition.cloud_provider, definition.id)
        payload["available"] = available
        payload["unavailable_reason"] = reason
    return _attach_billing(payload, definition)


def _credit_billing_callback(user: dict):
    """导演台提交的积分预扣回调；积分服务未配置（降级/测试）时返回 None 跳过计费。"""
    credits = getattr(app.state, "credits", None)
    if credits is None:
        return None
    return credits.billing_callback(user)


def listed_workflows():
    image_workflows = []
    if hasattr(app.state, "grs_provider"):
        image_workflows.extend(app.state.grs_provider.enabled_image_workflows())
    if hasattr(app.state, "openai_image_provider"):
        image_workflows.extend(app.state.openai_image_provider.enabled_image_workflows())
    visible = [item for item in WORKFLOWS if not item.hidden_from_catalog]
    return [*image_workflows, *visible, *enabled_dashscope_video_workflows()]


@app.get("/api/modes", response_model=ModesResponse, tags=["工作流"], summary="获取工作流注册表")
def modes(user: Annotated[dict | None, Depends(optional_current_user)]) -> dict:
    # Guests can compose locally; generation and every private resource keep
    # their existing current_user / mutating_user dependencies.
    def public_payload(item) -> dict:
        return _attach_billing(item.public_payload(), item)

    payload = mode_payload if user else public_payload
    # 企业成员只看企业开放的工作流（展示层过滤；提交层 ensure_mode_allowed 强制校验）。
    definitions = filter_workflow_definitions(app.state.store, user.get("id") if user else None, listed_workflows())
    return {"modes": [payload(item) for item in definitions], "image_sizes": [], "presets": PRESETS}


@app.get(
    "/api/modes/{mode_id}",
    response_model=ModeResponse,
    tags=["工作流"],
    summary="获取指定工作流的参数定义",
    description="返回 `POST /api/jobs` 中该工作流可提交的 multipart 字段、参考图约束与 H3 options schema。",
)
def mode_detail(mode_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    ensure_mode_allowed(app.state.store, user["id"], mode_id)
    try:
        return mode_payload(workflow_for(mode_id))
    except KeyError as error:
        raise HTTPException(status_code=404, detail="工作流不存在") from error


def _image_generation_pricing(credits: CreditService | None) -> dict:
    """生图价格页数据：模型列表来自图片服务目录（管理端排序），单价来自 grs_image:global 实际生效价。

    只含图片服务目录模型（与创作页生图下拉同源）；复合图片工作流（局部重绘/消除笔/扩图）
    本身不计费，不在此展示。
    """
    models: list[dict] = []
    if credits is not None and hasattr(app.state, "grs_provider"):
        catalog = app.state.grs_provider.catalog_payload()["models"]
        enabled = [item for item in catalog if item.get("enabled")]
        enabled.sort(key=lambda item: (item.get("sort_order") or 0, str(item.get("display_name") or "")))
        for item in enabled:
            mode = str(item.get("workflow_id") or "")
            if not mode:
                continue
            provider_model = str(item.get("provider_model") or "").strip() or None
            models.append({
                "key": mode,
                "label": str(item.get("display_name") or mode),
                "description": str(item.get("description") or ""),
                "credits_per_image": credits.grs_image_unit_price(mode, provider_model),
                "is_default": bool(item.get("is_default")),
            })
    return {"pricing_kind": "per_item", "models": models}


def _reference_number(reference: dict, key: str) -> float | None:
    value = reference.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _current_provider_model(scope: str) -> str:
    """价格页解释积分来源时使用的当前模型；未初始化供应商时返回空串。"""
    try:
        service = app.state.llm_provider if scope == "llm" else app.state.vlm_provider
        return str(service.public_config().get("model") or "")
    except Exception:
        return ""


def _ai_call_pricing(credits: CreditService | None) -> dict:
    """AI 大模型按次价格页数据：条目来自 llm/vlm 价格表，单价为实际生效值。

    per_call 条目直接取单价；per_token 条目取典型用量估算价（estimate_call），
    billing_mode 一并下发供前端标注「按 token 估算」。
    """
    items: list[dict] = []
    if credits is not None:
        for scope, kinds in (("llm", LLM_BILLING_KINDS), ("vlm", VLM_BILLING_KINDS)):
            for kind in kinds:
                rule = credits.price_rule(f"{scope}:{kind}")
                if rule is None:
                    continue
                note = str(rule.get("note") or "").strip()
                extra = rule.get("extra_config") or {}
                reference = extra.get("cost_reference")
                reference = reference if isinstance(reference, dict) else {}
                calculated = compute_call_cost(rule, model=_current_provider_model(scope))
                items.append({
                    "key": f"{scope}:{kind}",
                    "scope": scope,
                    "kind": kind,
                    # 价格表 note 以「功能名（计费口径…）」书写；取括号前为功能名，全文作说明。
                    "label": note.split("（", 1)[0] or f"{scope}:{kind}",
                    "description": note,
                    "unit_credits": credits.estimate_call(scope, kind),
                    "billing_mode": billing_mode(rule),
                    # 按 token 条目额外下发上游单价与加价系数，价格页可解释积分来源。
                    "input_per_mtok": (calculated or {}).get("input_per_mtok", _reference_number(reference, "input_per_mtok")),
                    "cached_input_per_mtok": (calculated or {}).get(
                        "cached_input_per_mtok", _reference_number(reference, "cached_input_per_mtok"),
                    ),
                    "output_per_mtok": (calculated or {}).get("output_per_mtok", _reference_number(reference, "output_per_mtok")),
                    "billing_margin": extra.get("billing_margin"),
                    "price_source": reference.get("reference_source") or "manual",
                })
    return {"items": items}


@app.get("/api/pricing", tags=["积分"], summary="价格页数据")
def cloud_video_pricing() -> dict:
    """价格页数据：云端视频档位结构来自注册表，生图/大模型条目来自价格表。

    单价/原生价/输入图片费/按次价全部来自 credit_price_rules 实际生效值，
    管理端改价后刷新页面即生效。公开接口，游客与登录用户同价。
    """
    credits = getattr(app.state, "credits", None)
    providers: list[dict] = []
    dynamic_workflows = enabled_dashscope_video_workflows()
    for spec in (*CLOUD_PRICING_PROVIDERS, *dashscope_video_pricing_specs(dynamic_workflows)):
        try:
            definition = workflow_for(spec["workflow_id"])
        except KeyError:
            continue
        billing = credits.billing_info(definition.id) if credits is not None else None
        profile = dashscope_profile_for_workflow(definition.id)
        if billing is None or not dashscope_workflow_pricing_ready(definition.id, billing):
            continue
        units = billing.get("resolved_unit_by_variant") or {}
        native_prices = billing.get("native_variant_prices") or {}
        input_prices = billing.get("input_image_price") or {}
        free_quota = max(0, int(billing.get("input_image_free_quota") or 0))
        models: list[dict] = []
        for model in spec["models"]:
            resolutions: list[dict] = []
            for value in model["resolutions"]:
                variant = (
                    f"{model['key']}:{value}" if spec.get("variant_by") == "model:resolution" else value
                )
                if model.get("audio_price_suffix"):
                    variant = f"{value}:{model['audio_price_suffix']}"
                per_second = int(units.get(variant) or 0)
                if per_second <= 0:
                    continue
                durations = dashscope_video_durations(profile, value) if profile else None
                duration_meta = {"duration_min": min(durations), "duration_max": max(durations)} if durations else {}
                if durations and len(durations) != max(durations) - min(durations) + 1:
                    duration_meta["duration_choices"] = list(durations)
                resolutions.append({
                    "value": value,
                    "label": value,
                    "credits_per_second": per_second,
                    "native_price_per_second": native_prices.get(variant),
                    "credits_5s": per_second * 5 if durations is None or 5 in durations else None,
                    "credits_10s": per_second * 10 if durations is None or 10 in durations else None,
                    **duration_meta,
                })
            if not resolutions:
                continue
            native_image_price = input_prices.get(model["key"])
            models.append({
                "key": model["key"],
                "label": model["label"],
                "tagline": model["tagline"],
                "description": model["description"],
                "resolutions": resolutions,
                "input_image_native_price": native_image_price,
                "input_image_credits": native_price_to_credits(native_image_price, {
                    "credits_per_native_unit": billing.get("credits_per_native_unit"),
                    "provider_coefficient": billing.get("provider_coefficient"),
                }),
            })
        if not models:
            continue
        available, reason = _cloud_provider_availability(spec.get("provider_key", spec["key"]), definition.id)
        workflows = [definition] if profile else [item for item in WORKFLOWS if item.cloud_family == spec["family"]]
        providers.append({
            "key": spec["key"],
            "label": spec["label"],
            "subtitle": spec["subtitle"],
            "description": spec["description"],
            "available": available,
            "unavailable_reason": reason,
            "workflow_ids": [item.id for item in workflows],
            "max_reference_images": max((item.max_references for item in workflows), default=0),
            "modes": list(spec["modes"]),
            "models": models,
            "input_image_free_quota": free_quota,
            "notes": list(spec["notes"]),
        })
    return {
        "credits_per_yuan": 100,
        "billing_policy": {
            "anchor": "100 积分 = 1 元",
            "settlement": "提交预扣，任务失败自动全额退回",
            "local": "本地生成工作流不计费",
        },
        "providers": providers,
        "image_generation": _image_generation_pricing(credits),
        "ai_calls": _ai_call_pricing(credits),
    }


# ---------------------------------------------------------------------------
# 积分体系：用户侧账户/流水/预估 + 管理端充值/价格表（锚定 100 积分 = 1 元）
# ---------------------------------------------------------------------------

@app.get("/api/credits/me", response_model=CreditAccountResponse, tags=["积分"], summary="我的积分账户")
def my_credit_account(user: Annotated[dict, Depends(current_user)]) -> dict:
    account = app.state.store.billing_account_snapshot(user["id"])
    enterprise_id = account["enterprise_id"]
    if not enterprise_id:
        return {**account, "scope": "user", "enterprise": None}
    enterprise = _enterprise_or_404(enterprise_id)
    return {
        **account,
        "user_id": user["id"],
        "enterprise": {
            "id": enterprise["id"], "name": enterprise["name"],
            "status": enterprise["status"], "code": enterprise.get("code"),
        },
    }


@app.get(
    "/api/credits/transactions", response_model=list[CreditTransactionResponse],
    tags=["积分"], summary="我的积分流水（扣费/退款/充值记录）",
)
def my_credit_transactions(
    user: Annotated[dict, Depends(current_user)],
    limit: Annotated[int, Query(description="单页返回条数，最大 200。")] = 50,
    offset: Annotated[int, Query(description="分页偏移量。")] = 0,
) -> list[dict]:
    return app.state.store.list_credit_transactions(
        user_id=user["id"], scope="all", limit=limit, offset=offset,
    )


@app.post(
    "/api/credits/estimate", response_model=CreditEstimateResponse,
    tags=["积分"], summary="预估一次提交将扣减的积分",
)
def estimate_credits(payload: CreditEstimateRequest, user: Annotated[dict, Depends(current_user)]) -> dict:
    try:
        options = normalize_options(payload.mode, payload.options or {})
    except (KeyError, ValueError):
        # 预估是尽力而为：参数尚未通过完整校验时按原始值估算，最终以提交时的实扣为准。
        options = payload.options or {}
    if payload.input_video_seconds > 0:
        options = {**options, "input_video_seconds": payload.input_video_seconds}
    byok_active = False
    if is_cloud_video_workflow(payload.mode):
        from .enterprise_byok import default_service as byok_default_service

        byok_service = byok_default_service()
        byok_active = bool(byok_service and byok_service.is_active_for_user(user["id"], "video"))
    estimate = app.state.credits.estimate_job(
        payload.mode, options, reference_counts=[payload.reference_count],
    )
    # 企业成员展示企业钱包余额（提交时实际扣费来源），保证「余额是否充足」预判正确。
    account = app.state.store.billing_account_snapshot(user["id"])
    balance = int(account.get("balance") or 0)
    credits = 0 if byok_active else int(estimate.get("credits") or 0)
    return {
        "mode": payload.mode,
        "credits": credits,
        "unit_credits": int(estimate.get("unit_credits") or 0),
        "items": int(estimate.get("items") or 0),
        "breakdown": "企业自有 Key 生成，不消耗积分" if byok_active else (estimate.get("breakdown") or ""),
        "input_image_credits": int(estimate.get("input_image_credits") or 0),
        "input_image_count": int(estimate.get("input_image_count") or 0),
        "input_image_unit_credits": int(estimate.get("input_image_unit_credits") or 0),
        "price_key": estimate.get("price_key"),
        "balance": balance,
        "sufficient": True if byok_active else balance >= credits,
    }


@app.get(
    "/api/admin/credits/accounts", response_model=list[CreditAccountResponse],
    tags=["管理后台"], summary="用户积分账户列表（可按用户名搜索）",
)
def admin_credit_accounts(
    _: Annotated[dict, Depends(admin_user)],
    query: Annotated[str | None, Query(max_length=128, description="按用户名、昵称、企业名或账号 ID 搜索。")] = None,
    limit: Annotated[int, Query(ge=1, le=1000, description="单页返回条数。")] = 500,
    offset: Annotated[int, Query(ge=0, description="分页偏移量。")] = 0,
) -> list[dict]:
    return app.state.store.list_credit_accounts(query=query, limit=limit, offset=offset)


@app.post(
    "/api/admin/credits/adjust", response_model=CreditAccountResponse,
    tags=["管理后台"], summary="充值/调整用户积分（本期手动录入入口）",
)
def admin_credit_adjust(
    payload: CreditAdjustRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    try:
        app.state.auth_store.get_user(payload.user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    try:
        account = app.state.credits.adjust(
            payload.user_id, payload.delta, reason=payload.reason, actor_user_id=user["id"],
            request_id=payload.request_id,
        )
    except CreditWalletConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if not account.get("replayed"):
        app.state.auth_store.audit(
            "adjust_credit", "user", actor_user_id=user["id"], target_id=payload.user_id,
            detail=f"delta={payload.delta} reason={payload.reason}", ip_address=client_ip(request),
        )
    return account


@app.get(
    "/api/admin/credits/transactions", response_model=list[CreditTransactionResponse],
    tags=["管理后台"], summary="积分流水查询（可按用户/类型过滤）",
)
def admin_credit_transactions(
    _: Annotated[dict, Depends(admin_user)],
    user_id: Annotated[str | None, Query(description="按用户 ID 过滤。")] = None,
    type: Annotated[str | None, Query(description="按类型过滤：admin_recharge/admin_adjust/consume/refund。")] = None,
    scope: Annotated[Literal["user", "enterprise", "all"], Query(description="钱包范围；默认仅个人流水。")] = "user",
    query: Annotated[str | None, Query(max_length=128, description="按用户、企业或任务引用搜索。")] = None,
    limit: Annotated[int, Query(ge=1, le=200, description="单页返回条数，最大 200。")] = 50,
    offset: Annotated[int, Query(ge=0, description="分页偏移量。")] = 0,
) -> list[dict]:
    return app.state.store.list_credit_transactions(
        user_id=user_id, type=type, scope=scope, query=query, limit=limit, offset=offset, include_actor=True,
    )


def _credit_price_rules_payload(rules: list[dict]) -> list[dict]:
    """价格表返回前解析实际扣费分档，管理端可同时看到原生价与平台价。"""
    for rule in rules:
        rule["resolved_unit_by_variant"] = resolve_price_rule_units(rule)
        # LLM/VLM 按次条目附成本预览：单次上游成本、覆盖率与建议积分。
        if rule.get("scope") in {"llm", "vlm"}:
            rule["cost_preview"] = compute_cost_preview(rule)
    return rules


@app.get(
    "/api/admin/credits/usage-report", response_model=CreditUsageReportResponse,
    tags=["管理后台"], summary="积分用量与毛利报表（按条目/模型/账号/企业/日期聚合）",
)
def admin_credit_usage_report(
    _: Annotated[dict, Depends(admin_user)],
    start: Annotated[date | None, Query(description="开始日期（北京时间，含当日），默认结束日期前 29 天。")] = None,
    end: Annotated[date | None, Query(description="结束日期（北京时间，含当日），默认今天。")] = None,
    group_by: Annotated[Literal["price_key", "model", "user", "enterprise", "day"], Query(description="聚合维度。")] = "price_key",
    scope: Annotated[Literal["user", "enterprise", "all"], Query(description="钱包范围。")] = "all",
) -> dict:
    try:
        start_day, end_day, start_at, end_at = resolve_range(start, end)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    rows = app.state.store.list_credit_usage_transactions(
        start_at=start_at, end_at=end_at, scope=scope,
    )
    return build_usage_report(
        rows, start=start_day, end=end_day, group_by=group_by, scope=scope,
    )


@app.get(
    "/api/admin/credits/prices", response_model=list[CreditPriceRuleResponse],
    tags=["管理后台"], summary="积分价格表（对标市场初始值，可覆盖）",
)
def admin_credit_prices(_: Annotated[dict, Depends(admin_user)]) -> list[dict]:
    return _credit_price_rules_payload(app.state.store.list_credit_price_rules())


@app.put(
    "/api/admin/credits/prices", response_model=list[CreditPriceRuleResponse],
    tags=["管理后台"], summary="更新积分价格表（按 rule_key 局部更新）",
)
def admin_update_credit_prices(
    payload: CreditPriceRulesUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> list[dict]:
    try:
        for item in payload.rules:
            item.validate_pricing_config()
        rules = app.state.store.update_credit_price_rules([item.model_dump(exclude_none=True) for item in payload.rules])
    except CreditPriceConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_credit_prices", "provider", actor_user_id=user["id"], target_id="credit_prices",
        detail=f"rules={len(payload.rules)}", ip_address=client_ip(request),
    )
    return _credit_price_rules_payload(rules)


def _pricing_provider_context(scope: str) -> dict:
    """LLM/VLM 当前生效的供应商、模型与解密后的 Key，只在本进程内使用。"""
    service = app.state.llm_provider if scope == "llm" else app.state.vlm_provider
    config = service.public_config()
    try:
        api_key = service.api_key()
    except Exception:
        api_key = None
    base_url = str(config.get("base_url") or "").rstrip("/")
    return {
        "provider": provider_key_for_base_url(base_url),
        "base_url": base_url,
        "model": str(config.get("model") or "").strip(),
        "api_key": api_key,
        "enabled": bool(config.get("enabled")),
    }


def _resolve_provider_price(
    scope: str, *, margin: float, usd_cny: float, refresh: bool,
) -> tuple[dict, dict | None, list[dict], str | None]:
    """返回（供应商上下文、命中价目、同供应商价目清单、说明）。"""
    context = _pricing_provider_context(scope)
    upstream: list[dict] = []
    error = None
    if refresh and context["base_url"]:
        upstream, error = fetch_upstream_prices(
            context["base_url"], context["api_key"], usd_cny=usd_cny,
        )
    matched = resolve_price(context["provider"], context["model"], upstream)
    entries = catalog_for_provider(context["provider"], upstream, margin=margin)
    if matched is not None and matched.get("free"):
        entries = [public_price(matched, margin), *entries]
    prefix = ""
    if error and error != "供应商模型目录未返回 token 单价":
        prefix = f"{error}；"
    elif error:
        prefix = "供应商 /models 未提供 token 单价，"
    if matched is None:
        message = (
            f"{prefix}未收录模型 {context['model'] or '（未配置）'} 的供应商单价，"
            "请在成本参考中手工填写后使用"
        )
    elif matched.get("source") == "upstream":
        message = f"已从供应商 /models 拉取到 token 单价（{matched.get('verified_at')}）"
    else:
        message = (
            f"{prefix}已使用内置核验价目"
            f"（{matched.get('verified_at') or '未标注'} 核验），可打开来源链接核对"
        )
    return context, matched, entries, message


@app.get(
    "/api/admin/credits/provider-prices", response_model=ProviderPriceCatalogResponse,
    tags=["管理后台"], summary="拉取供应商 LLM/VLM 价目并换算积分",
)
def admin_provider_price_catalog(
    _: Annotated[dict, Depends(admin_user)],
    scope: Annotated[Literal["llm", "vlm"], Query(description="拉取 LLM 还是 VLM 的价目。")] = "llm",
    margin: Annotated[float, Query(gt=0, le=20, description="加价系数：积分 = 成本 × 100 × margin。")] = 1.5,
    usd_cny: Annotated[float, Query(gt=0, le=100, description="上游美元价折算汇率；只影响 USD 计价条目。")] = 7.2,
    refresh: Annotated[bool, Query(description="是否实时拉取供应商 /models；失败自动回退内置价目。")] = True,
) -> dict:
    context, matched, entries, message = _resolve_provider_price(
        scope, margin=margin, usd_cny=usd_cny, refresh=refresh,
    )
    return {
        "scope": scope,
        "provider": context["provider"],
        "base_url": context["base_url"],
        "model": context["model"],
        "margin": margin,
        "matched": public_price(matched, margin) if matched is not None else None,
        "entries": entries,
        "message": message,
    }


@app.post(
    "/api/admin/credits/provider-prices/apply", response_model=ProviderPriceApplyResponse,
    tags=["管理后台"], summary="把供应商价目换算成积分并写入价格表",
)
def admin_apply_provider_prices(
    payload: ProviderPriceApplyRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    """按当前配置的模型同步价目：写 model_prices + 分时价，切 per_token 并给出兜底单价。

    未收录价格或官方免费模型会逐条 skipped，不猜价、也不把免费模型改成按 token 扣费。
    """
    scopes = ["llm", "vlm"] if payload.scope == "all" else [payload.scope]
    all_rules = app.state.store.list_credit_price_rules()
    applied: list[dict] = []
    updates: list[dict] = []
    notes: list[str] = []
    for scope in scopes:
        context, matched, _, message = _resolve_provider_price(
            scope, margin=payload.margin, usd_cny=payload.usd_cny, refresh=True,
        )
        scope_rules = [
            rule for rule in all_rules
            if rule.get("scope") == scope and rule.get("enabled")
        ]
        if not context["base_url"]:
            for rule in scope_rules:
                applied.append({
                    "scope": scope, "rule_key": rule["rule_key"], "model": context["model"],
                    "status": "skipped", "reason": f"{scope.upper()} 未配置 Base URL",
                })
            notes.append(f"{scope.upper()} 未配置接口地址")
            continue
        if matched is None:
            for rule in scope_rules:
                applied.append({
                    "scope": scope, "rule_key": rule["rule_key"], "model": context["model"],
                    "status": "skipped", "reason": message,
                })
            notes.append(message)
            continue
        if matched.get("free") or not any(
            float(matched.get(key) or 0) > 0
            for key in ("input_per_mtok", "cached_input_per_mtok", "output_per_mtok")
        ):
            for rule in scope_rules:
                applied.append({
                    "scope": scope, "rule_key": rule["rule_key"], "model": context["model"],
                    "source": matched.get("source"), "status": "skipped",
                    "reason": "供应商官方免费模型，保留原有按次价格",
                })
            notes.append(f"{context['model']} 是免费模型，未改写按 token 价格")
            continue
        for rule in scope_rules:
            plan = plan_rule_sync(
                rule, matched, model=context["model"], margin=payload.margin,
                min_credits=payload.min_credits, billing_mode=payload.billing_mode,
            )
            updates.append({
                "rule_key": rule["rule_key"],
                "unit_credits": plan["unit_credits"],
                "extra_config": plan["extra_config"],
                "expected_updated_at": rule.get("updated_at"),
            })
            applied.append({
                "scope": scope, "rule_key": rule["rule_key"], "model": context["model"],
                "source": matched.get("source"), "unit_credits": plan["unit_credits"],
                "status": "applied",
            })
        notes.append(
            f"{scope.upper()} 已按 {context['model']} 的{'上游' if matched.get('source') == 'upstream' else '官方'}价目"
            f"换算 {len(scope_rules)} 条（加价系数 {payload.margin:g}）"
        )
    try:
        if updates:
            app.state.store.update_credit_price_rules(updates)
    except CreditPriceConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if updates:
        app.state.auth_store.audit(
            "sync_provider_prices", "provider", actor_user_id=user["id"], target_id="credit_prices",
            detail=f"scope={payload.scope} margin={payload.margin} rules={len(updates)}",
            ip_address=client_ip(request),
        )
    return {
        "rules": _credit_price_rules_payload(app.state.store.list_credit_price_rules()),
        "applied": applied,
        "message": "；".join(notes),
    }


# ---------------------------------------------------------------------------
# 企业管理：企业入驻、成员归属、企业钱包充值、成员用量统计与模型访问策略
# ---------------------------------------------------------------------------

@app.get(
    "/api/admin/enterprises", response_model=list[EnterpriseResponse],
    tags=["管理后台"], summary="企业列表（含成员数与企业钱包概况）",
)
def admin_list_enterprises(
    _: Annotated[dict, Depends(admin_user)],
    query: Annotated[str | None, Query(description="按企业名称或编码模糊搜索。")] = None,
) -> list[dict]:
    return app.state.store.list_enterprises(query=query)


@app.post(
    "/api/admin/enterprises", response_model=EnterpriseResponse, status_code=201,
    tags=["管理后台"], summary="新增企业（入驻登记）",
)
def admin_create_enterprise(
    payload: EnterpriseCreateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    try:
        enterprise = app.state.store.create_enterprise(
            payload.name, code=payload.code, contact_name=payload.contact_name,
            contact_phone=payload.contact_phone, notes=payload.notes,
            status=payload.status, created_by=user["id"], parent_id=payload.parent_id,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "create_enterprise", "enterprise", actor_user_id=user["id"], target_id=enterprise["id"],
        detail=f"name={enterprise['name']}", ip_address=client_ip(request),
    )
    return enterprise


@app.get(
    "/api/admin/enterprises/{enterprise_id}", response_model=EnterpriseDetailResponse,
    tags=["管理后台"], summary="企业详情（主档 + 模型访问策略 + 可勾选模型清单）",
)
def admin_enterprise_detail(enterprise_id: str, _: Annotated[dict, Depends(admin_user)]) -> dict:
    enterprise = _enterprise_or_404(enterprise_id)
    policies = policies_map(app.state.store, enterprise_id)
    catalog = policy_catalog()
    return {
        "enterprise": enterprise,
        "policies": [
            {"model_kind": kind, "mode": entry["mode"], "models": entry["models"]}
            for kind, entry in policies.items()
        ],
        "catalog": catalog,
    }


@app.patch(
    "/api/admin/enterprises/{enterprise_id}", response_model=EnterpriseResponse,
    tags=["管理后台"], summary="更新企业资料或状态",
)
def admin_update_enterprise(
    enterprise_id: str, payload: EnterpriseUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    fields_set = payload.model_fields_set
    try:
        enterprise = app.state.store.update_enterprise(
            enterprise_id,
            name=payload.name if "name" in fields_set else None,
            code=payload.code, update_code="code" in fields_set,
            contact_name=payload.contact_name, update_contact_name="contact_name" in fields_set,
            contact_phone=payload.contact_phone, update_contact_phone="contact_phone" in fields_set,
            notes=payload.notes, update_notes="notes" in fields_set,
            status=payload.status if "status" in fields_set else None,
            parent_id=payload.parent_id, update_parent_id="parent_id" in fields_set,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_enterprise", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        detail=f"fields={sorted(fields_set)}", ip_address=client_ip(request),
    )
    return enterprise


@app.delete(
    "/api/admin/enterprises/{enterprise_id}", status_code=204,
    tags=["管理后台"], summary="删除企业（仅限无成员且无钱包余额/流水的企业）",
)
def admin_delete_enterprise(
    enterprise_id: str, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> Response:
    try:
        app.state.store.delete_enterprise(enterprise_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="企业不存在") from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "delete_enterprise", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        ip_address=client_ip(request),
    )
    return Response(status_code=204)


@app.get(
    "/api/admin/enterprises/{enterprise_id}/members", response_model=list[EnterpriseMemberResponse],
    tags=["管理后台"], summary="企业成员列表（含每人口径的积分用量统计）",
)
def admin_enterprise_members(enterprise_id: str, _: Annotated[dict, Depends(admin_user)]) -> list[dict]:
    _enterprise_or_404(enterprise_id)
    members = app.state.store.list_enterprise_members(enterprise_id)
    usage = {entry["user_id"]: entry for entry in app.state.store.enterprise_member_usage(enterprise_id)}
    quotas = app.state.store.list_enterprise_member_quotas(enterprise_id)
    month_usage = app.state.store.enterprise_member_consumed_in_month(enterprise_id)
    merged = []
    for member in members:
        stats = usage.get(member["id"], {})
        quota = quotas.get(member["id"]) or {}
        period = str(quota.get("period") or "none")
        net_consumed = int(stats.get("net_consumed") or 0)
        month_consumed = int(month_usage.get(member["id"]) or 0)
        merged.append({
            **member,
            "gross_consumed": int(stats.get("gross_consumed") or 0),
            "refunded": int(stats.get("refunded") or 0),
            "net_consumed": net_consumed,
            "tx_count": int(stats.get("tx_count") or 0),
            "last_active_at": stats.get("last_active_at"),
            "quota_period": period,
            "quota_limit": int(quota.get("credit_limit") or 0),
            "quota_used": month_consumed if period == "monthly" else (net_consumed if period == "total" else 0),
            "month_consumed": month_consumed,
        })
    merged.sort(key=lambda item: (-int(item["net_consumed"]), str(item["created_at"])))
    return merged


@app.post(
    "/api/admin/enterprises/{enterprise_id}/members", response_model=EnterpriseMemberResponse, status_code=201,
    tags=["管理后台"], summary="把账号分配给企业（成员归属迁移）",
)
def admin_bind_enterprise_member(
    enterprise_id: str, payload: EnterpriseMemberBindRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    enterprise = _enterprise_or_404(enterprise_id)
    if enterprise.get("status") != "active":
        raise HTTPException(status_code=409, detail="企业已停用，无法分配账号")
    try:
        target = app.state.auth_store.get_user(payload.user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    if user["role"] == UserRole.ADMIN.value and target["role"] != UserRole.EMPLOYEE.value:
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")
    try:
        updated = app.state.auth_store.update_user(
            payload.user_id, enterprise_id=enterprise_id, update_enterprise=True,
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    previous_enterprise_id = target.get("enterprise_id")
    app.state.auth_store.audit(
        "bind_enterprise_member", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        detail=f"user={payload.user_id} prev={target.get('enterprise_id') or '-'}", ip_address=client_ip(request),
    )
    _attach_enterprise_names([updated])
    if previous_enterprise_id and previous_enterprise_id != enterprise_id:
        app.state.store.delete_enterprise_member_quota(previous_enterprise_id, payload.user_id)
    return {**updated, "gross_consumed": 0, "refunded": 0, "net_consumed": 0, "tx_count": 0, "last_active_at": None}


@app.delete(
    "/api/admin/enterprises/{enterprise_id}/members/{user_id}", response_model=UserResponse,
    tags=["管理后台"], summary="把账号移出企业（解除归属，恢复个人钱包结算）",
)
def admin_unbind_enterprise_member(
    enterprise_id: str, user_id: str, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    try:
        target = app.state.auth_store.get_user(user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    if target.get("enterprise_id") != enterprise_id:
        raise HTTPException(status_code=409, detail="该账号不属于当前企业")
    if user["role"] == UserRole.ADMIN.value and target["role"] != UserRole.EMPLOYEE.value:
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")
    updated = app.state.auth_store.update_user(user_id, enterprise_id=None, update_enterprise=True)
    app.state.auth_store.audit(
        "unbind_enterprise_member", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        detail=f"user={user_id}", ip_address=client_ip(request),
    )
    _attach_enterprise_names([updated])
    app.state.store.delete_enterprise_member_quota(enterprise_id, user_id)
    return updated


@app.put(
    "/api/admin/enterprises/{enterprise_id}/members/{user_id}/quota",
    response_model=EnterpriseMemberQuotaResponse,
    tags=["管理后台"], summary="设置企业成员的积分额度上限",
)
def admin_set_enterprise_member_quota(
    enterprise_id: str, user_id: str, payload: EnterpriseMemberQuotaRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    try:
        target = app.state.auth_store.get_user(user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="账号不存在") from error
    if target.get("enterprise_id") != enterprise_id:
        raise HTTPException(status_code=409, detail="该账号不属于当前企业")
    if user["role"] == UserRole.ADMIN.value and target["role"] != UserRole.EMPLOYEE.value:
        raise HTTPException(status_code=403, detail="管理员只能管理员工账号")
    if payload.period != "none" and payload.credit_limit <= 0:
        raise HTTPException(status_code=422, detail="额度上限必须大于 0")
    try:
        quota = app.state.store.set_enterprise_member_quota(
            enterprise_id, user_id, period=payload.period, credit_limit=payload.credit_limit,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    period = str(quota.get("period") or "none")
    month_consumed = int(app.state.store.enterprise_member_consumed_in_month(enterprise_id).get(user_id) or 0)
    net_consumed = next(
        (int(entry["net_consumed"]) for entry in app.state.store.enterprise_member_usage(enterprise_id)
         if entry["user_id"] == user_id),
        0,
    )
    app.state.auth_store.audit(
        "set_enterprise_member_quota", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        detail=f"user={user_id},period={period},limit={payload.credit_limit}", ip_address=client_ip(request),
    )
    return {
        "user_id": user_id,
        "enterprise_id": enterprise_id,
        "quota_period": period,
        "quota_limit": int(quota.get("credit_limit") or 0),
        "quota_used": month_consumed if period == "monthly" else (net_consumed if period == "total" else 0),
        "month_consumed": month_consumed,
    }


@app.post(
    "/api/admin/enterprises/{enterprise_id}/credits", response_model=EnterpriseResponse,
    tags=["管理后台"], summary="企业钱包充值 / 调整（本期手动录入入口）",
)
def admin_adjust_enterprise_credit(
    enterprise_id: str, payload: EnterpriseCreditAdjustRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    try:
        wallet = app.state.store.adjust_enterprise_credit(
            enterprise_id, payload.delta, reason=payload.reason, actor_user_id=user["id"], request_id=payload.request_id,
        )
    except CreditWalletConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if not wallet.get("replayed"):
        app.state.auth_store.audit(
            "adjust_enterprise_credit", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
            detail=f"delta={payload.delta} reason={payload.reason}", ip_address=client_ip(request),
        )
    return {**_enterprise_or_404(enterprise_id), "balance": wallet["balance"]}


@app.get(
    "/api/admin/enterprises/{enterprise_id}/credits/transactions", response_model=list[EnterpriseCreditTransactionResponse],
    tags=["管理后台"], summary="企业积分流水（可按成员/类型过滤）",
)
def admin_enterprise_credit_transactions(
    enterprise_id: str,
    _: Annotated[dict, Depends(admin_user)],
    user_id: Annotated[str | None, Query(description="按消费成员过滤。")] = None,
    type: Annotated[str | None, Query(description="按流水类型过滤：admin_recharge | admin_adjust | consume | refund。")] = None,
    limit: Annotated[int, Query(description="单页返回条数，最大 200。")] = 100,
    offset: Annotated[int, Query(description="分页偏移量。")] = 0,
) -> list[dict]:
    _enterprise_or_404(enterprise_id)
    return app.state.store.list_enterprise_credit_transactions(
        enterprise_id, user_id=user_id, type=type, limit=limit, offset=offset,
    )


@app.put(
    "/api/admin/enterprises/{enterprise_id}/policies", response_model=EnterpriseDetailResponse,
    tags=["管理后台"], summary="整表保存企业模型访问策略（视频/生图/大语言/视觉理解）",
)
def admin_update_enterprise_policies(
    enterprise_id: str, payload: EnterprisePoliciesUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    try:
        app.state.store.set_enterprise_model_policies(
            enterprise_id, [item.model_dump(exclude_none=False) for item in payload.policies],
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_enterprise_policies", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        detail="; ".join(f"{item.model_kind}={item.mode}({len(item.models)})" for item in payload.policies),
        ip_address=client_ip(request),
    )
    return {
        "enterprise": _enterprise_or_404(enterprise_id),
        "policies": [
            {"model_kind": kind, "mode": entry["mode"], "models": entry["models"]}
            for kind, entry in policies_map(app.state.store, enterprise_id).items()
        ],
        "catalog": policy_catalog(),
    }


def _enterprise_byok_service() -> EnterpriseByokService:
    service = getattr(app.state, "enterprise_byok", None)
    if service is None:
        raise HTTPException(status_code=503, detail="企业自有 Key 服务尚未初始化，请重启工作台后端")
    return service


@app.get(
    "/api/admin/enterprises/{enterprise_id}/byok",
    response_model=EnterpriseByokSettingsResponse,
    tags=["管理后台"], summary="获取企业 BYOK（自带 Key）配置（Key 只回掩码）",
)
def get_enterprise_byok(
    enterprise_id: Annotated[str, ApiPath(description="企业 ID")],
    _: Annotated[dict, Depends(admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    return _enterprise_byok_service().public_settings(enterprise_id)


@app.put(
    "/api/admin/enterprises/{enterprise_id}/byok",
    response_model=EnterpriseByokSettingsResponse,
    tags=["管理后台"], summary="更新企业 BYOK 配置（api_key 缺省=保留，空串=清除）",
)
def update_enterprise_byok(
    enterprise_id: Annotated[str, ApiPath(description="企业 ID")],
    payload: EnterpriseByokUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    service = _enterprise_byok_service()
    changed: list[str] = []
    try:
        for channel, item in payload.channels.items():
            config = service.save_channel(
                enterprise_id, channel,
                enabled=item.enabled, base_url=item.base_url, model=item.model,
                api_key=item.api_key if item.api_key is not None else "__keep__",
            )
            changed.append(
                f"{channel}: {'启用' if config.get('enabled') else '停用'}"
                + ("，Key 已更新" if item.api_key else ("，Key 已清除" if item.api_key == "" else ""))
                + (f"，端点={config.get('base_url') or '-'}" if channel == "llm" else ""),
            )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_enterprise_byok", "enterprise", actor_user_id=user["id"], target_id=enterprise_id,
        detail="; ".join(changed), ip_address=client_ip(request),
    )
    return service.public_settings(enterprise_id)


@app.post(
    "/api/admin/enterprises/{enterprise_id}/byok/{channel}/test",
    response_model=EnterpriseByokTestResponse,
    tags=["管理后台"], summary="测试企业 BYOK 连通性",
)
async def test_enterprise_byok(
    enterprise_id: Annotated[str, ApiPath(description="企业 ID")],
    channel: Annotated[str, ApiPath(description="BYOK 渠道：llm（大模型）或 video（云端视频）")],
    payload: EnterpriseByokTestRequest | None,
    request: Request,
    user: Annotated[dict, Depends(mutating_admin_user)],
) -> dict:
    _enterprise_or_404(enterprise_id)
    service = _enterprise_byok_service()
    if channel not in {"llm", "video"}:
        raise HTTPException(status_code=404, detail="未知的 BYOK 渠道")
    arguments = payload or EnterpriseByokTestRequest()
    inputs = service.resolve_test_inputs(
        enterprise_id, channel,
        submitted_api_key=arguments.api_key, submitted_base_url=arguments.base_url,
        submitted_model=arguments.model,
    )
    ok, message = False, ""
    try:
        if channel == "llm":
            # llm_provider.test 失败时抛异常，走到这里即为成功。
            result = await asyncio.to_thread(
                app.state.llm_provider.test,
                {
                    "base_url": inputs.get("base_url") or "",
                    "api_key": inputs.get("api_key") or "",
                    "model": inputs.get("model") or "",
                },
            )
            ok = True
            message = str(result.get("last_test_message") or "连接成功")
        else:
            # 视频渠道按平台已启用的云厂商逐个用企业 Key 测试，取第一个成功者；
            # 直接构造 client 而不走 test_provider，避免覆盖平台配置的 last_test_*。
            attempts = []
            for key in cloud_video_provider_keys():
                settings_row = CloudVideoService.instance().provider_settings(key)
                if not settings_row.get("enabled"):
                    continue
                attempts.append(key)
                try:
                    client = await asyncio.to_thread(
                        CloudVideoService.instance().client, key,
                        api_key=inputs.get("api_key"),
                    )
                    reply = await asyncio.to_thread(client.test_connection)
                    ok, message = True, f"「{key}」连接成功：{str(reply or '')[:120]}"
                    break
                except Exception as error:  # noqa: BLE001 — 逐个厂商尝试，失败记录继续
                    message = f"「{key}」{error}"
            if not attempts:
                message = "平台尚未启用任何云端视频供应商，请先在管理设置中启用。"
    except Exception as error:  # noqa: BLE001 — 测试失败转为 failed 结果而非 500
        ok, message = False, str(error)
    service.set_test_result(enterprise_id, channel, ok=ok, message=message)
    app.state.auth_store.audit(
        f"test_enterprise_byok_{channel}", "enterprise", actor_user_id=user["id"],
        target_id=enterprise_id,
        detail=("ok" if ok else f"failed: {message[:180]}"),
        ip_address=client_ip(request),
    )
    return {"ok": ok, "message": message or None}


@app.get("/api/admin/providers/grs", response_model=GrsProviderResponse, tags=["管理后台"])
def get_grs_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.grs_provider.public_config()


@app.get("/api/admin/providers/comfy", response_model=ComfyProviderResponse, tags=["管理后台"], summary="获取 ComfyUI 连接地址")
def get_comfy_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.comfy_provider.public_config()


@app.put("/api/admin/providers/comfy", response_model=ComfyProviderResponse, tags=["管理后台"], summary="更新 ComfyUI 连接地址")
def update_comfy_provider(
    payload: ComfyProviderUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.comfy_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_comfy_provider", "provider", actor_user_id=user["id"], target_id="comfy",
        detail=f"base_url={result['base_url']}", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/comfy/test", response_model=ComfyProviderResponse, tags=["管理后台"], summary="测试 ComfyUI 连接")
async def test_comfy_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: ComfyProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = None if payload is None else payload.model_dump()
        result = await asyncio.to_thread(app.state.comfy_provider.test, arguments)
    except (ValueError, ComfyProviderError) as error:
        app.state.auth_store.audit(
            "test_comfy_provider_failed", "provider", actor_user_id=user["id"], target_id="comfy",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_comfy_provider", "provider", actor_user_id=user["id"], target_id="comfy",
        detail="success", ip_address=client_ip(request),
    )
    return result


@app.get("/api/providers/grs/balance", response_model=GrsBalanceSnapshotResponse, tags=["创作台"])
async def get_grs_balance_snapshot(_: Annotated[dict, Depends(current_user)]) -> dict:
    return await asyncio.to_thread(app.state.grs_provider.refresh_balance_snapshot)


def refresh_resource_storage() -> None:
    storage = app.state.qiniu_provider.enabled_storage() or create_resource_storage(
        settings.resource_provider, settings.staging_dir,
    )
    app.state.resource_storage = storage
    app.state.worker.resource_storage = storage
    app.state.worker.comfy.resource_storage = storage


@app.get("/api/admin/providers/qiniu", response_model=QiniuProviderResponse, tags=["管理后台"])
def get_qiniu_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.qiniu_provider.public_config()


@app.put("/api/admin/providers/qiniu", response_model=QiniuProviderResponse, tags=["管理后台"])
def update_qiniu_provider(
    payload: QiniuProviderUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.qiniu_provider.update(payload.model_dump())
        refresh_resource_storage()
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_qiniu_provider", "provider", actor_user_id=user["id"], target_id="qiniu",
        detail="updated qiniu storage configuration", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/qiniu/test", response_model=QiniuProviderResponse, tags=["管理后台"])
async def test_qiniu_provider(
    request: Request, user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: QiniuProviderUpdateRequest | None = None,
) -> dict:
    try:
        arguments = None if payload is None else payload.model_dump()
        result = await asyncio.to_thread(app.state.qiniu_provider.test_connection, arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "test_qiniu_provider_failed", "provider", actor_user_id=user["id"], target_id="qiniu",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_qiniu_provider", "provider", actor_user_id=user["id"], target_id="qiniu",
        detail="success", ip_address=client_ip(request),
    )
    return result


@app.put("/api/admin/providers/grs", response_model=GrsProviderResponse, tags=["管理后台"])
def update_grs_provider(
    payload: GrsProviderUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.grs_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_grs_provider", "provider", actor_user_id=user["id"], target_id="grs",
        detail="updated provider configuration", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/grs/test", response_model=GrsProviderResponse, tags=["管理后台"])
async def test_grs_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: GrsProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = {} if payload is None else {"base_url": payload.base_url, "api_key": payload.api_key}
        result = await asyncio.to_thread(app.state.grs_provider.test_connection, **arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "test_grs_provider_failed", "provider", actor_user_id=user["id"], target_id="grs",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_grs_provider", "provider", actor_user_id=user["id"], target_id="grs",
        detail="success", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/grs/balance", response_model=GrsBalanceResponse, tags=["管理后台"])
async def query_grs_balance(
    request: Request, user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        credits, queried_at = await asyncio.to_thread(app.state.grs_provider.balance)
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "query_grs_balance", "provider", actor_user_id=user["id"], target_id="grs",
        detail="balance queried", ip_address=client_ip(request),
    )
    return {"credits": credits, "queried_at": queried_at}


@app.get("/api/admin/providers/grs/models", response_model=GrsImageModelsResponse, tags=["管理后台"], summary="获取 GRS 生图模型目录")
def list_grs_image_models(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.grs_provider.catalog_payload()


@app.put("/api/admin/providers/grs/models", response_model=GrsImageModelsResponse, tags=["管理后台"], summary="更新 GRS 生图模型目录")
def update_grs_image_models(
    payload: GrsImageModelsUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        app.state.store.update_grs_image_models([item.model_dump() for item in payload.models])
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_grs_image_models", "provider", actor_user_id=user["id"], target_id="grs",
        detail=f"updated {len(payload.models)} image models", ip_address=client_ip(request),
    )
    return app.state.grs_provider.catalog_payload()


@app.post("/api/admin/providers/grs/models", response_model=GrsImageModelsResponse, tags=["管理后台"], summary="添加 GRS 生图模型")
def add_grs_image_model(
    payload: GrsImageModelCreateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        created = app.state.store.add_grs_image_model(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "add_grs_image_model", "provider", actor_user_id=user["id"], target_id="grs",
        detail=created["workflow_id"], ip_address=client_ip(request),
    )
    return app.state.grs_provider.catalog_payload()


@app.post("/api/admin/providers/grs/models/sync", response_model=GrsImageModelsResponse, tags=["管理后台"], summary="同步 GRS 内置生图模型目录")
def sync_grs_image_models(
    request: Request, user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    app.state.store.sync_builtin_grs_image_models()
    app.state.auth_store.audit(
        "sync_grs_image_models", "provider", actor_user_id=user["id"], target_id="grs",
        detail="synced builtin image model catalog", ip_address=client_ip(request),
    )
    return app.state.grs_provider.catalog_payload()


@app.post("/api/admin/providers/grs/models/fetch", response_model=GrsPlatformModelsResponse, tags=["管理后台"], summary="动态拉取 GRS 平台在售生图模型")
async def fetch_grs_platform_models(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: GrsProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = {} if payload is None else {"base_url": payload.base_url, "api_key": payload.api_key}
        result = await asyncio.to_thread(app.state.grs_provider.fetch_platform_models, **arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "fetch_grs_platform_models_failed", "provider", actor_user_id=user["id"], target_id="grs",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "fetch_grs_platform_models", "provider", actor_user_id=user["id"], target_id="grs",
        detail=f"image={len(result['models'])} total={result['total']}", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/grs/models/import", response_model=GrsPlatformModelImportResponse, tags=["管理后台"], summary="把 GRS 平台模型导入生图目录")
async def import_grs_platform_models(
    payload: GrsPlatformModelImportRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = await asyncio.to_thread(
            app.state.grs_provider.import_platform_models,
            [item.model_dump() for item in payload.models],
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "import_grs_platform_models", "provider", actor_user_id=user["id"], target_id="grs",
        detail=f"created={len(result['created'])} skipped={len(result['skipped'])}", ip_address=client_ip(request),
    )
    return result


@app.get(
    "/api/admin/providers/openai-image",
    response_model=OpenAIImageProviderResponse,
    tags=["管理后台"],
    summary="获取 OpenAI 官方生图配置",
)
def get_openai_image_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.openai_image_provider.public_config()


@app.put(
    "/api/admin/providers/openai-image",
    response_model=OpenAIImageProviderResponse,
    tags=["管理后台"],
    summary="更新 OpenAI 官方生图配置",
)
def update_openai_image_provider(
    payload: OpenAIImageProviderUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.openai_image_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_openai_image_provider", "provider", actor_user_id=user["id"], target_id="openai_image",
        detail=f"enabled={result['enabled']} base_url={result['base_url']}", ip_address=client_ip(request),
    )
    return result


@app.post(
    "/api/admin/providers/openai-image/test",
    response_model=OpenAIImageProviderResponse,
    tags=["管理后台"],
    summary="测试 OpenAI 官方生图连接",
)
async def test_openai_image_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: OpenAIImageProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = {} if payload is None else {"base_url": payload.base_url, "api_key": payload.api_key}
        result = await asyncio.to_thread(app.state.openai_image_provider.test_connection, **arguments)
    except Exception as error:  # noqa: BLE001 — 上游错误统一转 502
        app.state.auth_store.audit(
            "test_openai_image_provider_failed", "provider", actor_user_id=user["id"], target_id="openai_image",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_openai_image_provider", "provider", actor_user_id=user["id"], target_id="openai_image",
        detail="success", ip_address=client_ip(request),
    )
    return result


@app.get(
    "/api/admin/providers/openai-image/models",
    response_model=OpenAIImageModelsResponse,
    tags=["管理后台"],
    summary="获取 OpenAI 官方生图模型目录",
)
def list_openai_image_models(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.openai_image_provider.catalog_payload()


@app.put(
    "/api/admin/providers/openai-image/models",
    response_model=OpenAIImageModelsResponse,
    tags=["管理后台"],
    summary="更新 OpenAI 官方生图模型目录",
)
def update_openai_image_models(
    payload: OpenAIImageModelsUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        app.state.store.update_openai_image_models([item.model_dump() for item in payload.models])
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_openai_image_models", "provider", actor_user_id=user["id"], target_id="openai_image",
        detail=f"updated {len(payload.models)} image models", ip_address=client_ip(request),
    )
    return app.state.openai_image_provider.catalog_payload()


@app.post(
    "/api/admin/providers/openai-image/models",
    response_model=OpenAIImageModelsResponse,
    tags=["管理后台"],
    summary="添加 OpenAI 官方生图模型",
)
def add_openai_image_model(
    payload: OpenAIImageModelCreateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        created = app.state.store.add_openai_image_model(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "add_openai_image_model", "provider", actor_user_id=user["id"], target_id="openai_image",
        detail=created["workflow_id"], ip_address=client_ip(request),
    )
    return app.state.openai_image_provider.catalog_payload()


@app.post(
    "/api/admin/providers/openai-image/models/fetch",
    response_model=OpenAIImagePlatformModelsResponse,
    tags=["管理后台"],
    summary="拉取 OpenAI 官方在售生图模型",
)
async def fetch_openai_image_models(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: OpenAIImageProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = {} if payload is None else {"base_url": payload.base_url, "api_key": payload.api_key}
        result = await asyncio.to_thread(app.state.openai_image_provider.fetch_platform_models, **arguments)
    except Exception as error:  # noqa: BLE001 — 上游错误统一转 502
        app.state.auth_store.audit(
            "fetch_openai_image_models_failed", "provider", actor_user_id=user["id"], target_id="openai_image",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "fetch_openai_image_models", "provider", actor_user_id=user["id"], target_id="openai_image",
        detail=f"image={len(result['models'])} total={result['total']}", ip_address=client_ip(request),
    )
    return result


@app.post(
    "/api/admin/providers/openai-image/models/import",
    response_model=OpenAIImagePlatformModelImportResponse,
    tags=["管理后台"],
    summary="把 OpenAI 官方模型导入生图目录",
)
async def import_openai_image_models(
    payload: OpenAIImagePlatformModelImportRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = await asyncio.to_thread(
            app.state.openai_image_provider.import_platform_models,
            [item.model_dump() for item in payload.models],
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "import_openai_image_models", "provider", actor_user_id=user["id"], target_id="openai_image",
        detail=f"created={len(result['created'])} skipped={len(result['skipped'])}",
        ip_address=client_ip(request),
    )
    return result


@app.get("/api/admin/providers/model-presets", response_model=ModelProviderPresetsResponse, tags=["管理后台"], summary="获取文本与视觉模型官方服务预设及费用标记")
def get_model_provider_presets(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return model_provider_presets()


@app.get("/api/admin/providers/llm", response_model=LlmProviderResponse, tags=["管理后台"], summary="获取 LLM 大模型配置")
def get_llm_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.llm_provider.public_config()


@app.put("/api/admin/providers/llm", response_model=LlmProviderResponse, tags=["管理后台"], summary="更新 LLM 大模型配置")
def update_llm_provider(
    payload: LlmProviderUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.llm_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_llm_provider", "provider", actor_user_id=user["id"], target_id="llm",
        detail=f"model={payload.model}", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/llm/test", response_model=LlmProviderResponse, tags=["管理后台"], summary="测试 LLM 大模型连接")
async def test_llm_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: LlmProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = None if payload is None else payload.model_dump()
        result = await asyncio.to_thread(app.state.llm_provider.test, arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "test_llm_provider_failed", "provider", actor_user_id=user["id"], target_id="llm",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_llm_provider", "provider", actor_user_id=user["id"], target_id="llm",
        detail="success", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/llm/models", response_model=LlmModelCatalogResponse, tags=["管理后台"], summary="拉取上游 LLM 模型目录")
async def list_llm_models(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: LlmModelCatalogRequest | None = None,
) -> dict:
    try:
        arguments = None if payload is None else payload.model_dump()
        result = await asyncio.to_thread(app.state.llm_provider.list_catalog, arguments)
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "list_llm_models", "provider", actor_user_id=user["id"], target_id="llm",
        detail=f"count={len(result.get('models') or [])}", ip_address=client_ip(request),
    )
    return result


@app.get("/api/admin/providers/vlm", response_model=LlmProviderResponse, tags=["管理后台"], summary="获取 VLM 视觉模型配置")
def get_vlm_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.vlm_provider.public_config()


@app.put("/api/admin/providers/vlm", response_model=LlmProviderResponse, tags=["管理后台"], summary="更新 VLM 视觉模型配置")
def update_vlm_provider(
    payload: VlmProviderUpdateRequest, request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.vlm_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_vlm_provider", "provider", actor_user_id=user["id"], target_id="vlm",
        detail=f"model={payload.model}", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/vlm/test", response_model=LlmProviderResponse, tags=["管理后台"], summary="测试 VLM 视觉模型连接")
async def test_vlm_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: VlmProviderTestRequest | None = None,
) -> dict:
    try:
        arguments = None if payload is None else payload.model_dump()
        result = await asyncio.to_thread(app.state.vlm_provider.test, arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "test_vlm_provider_failed", "provider", actor_user_id=user["id"], target_id="vlm",
            detail=type(error).__name__, ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_vlm_provider", "provider", actor_user_id=user["id"], target_id="vlm",
        detail="success", ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/vlm/models", response_model=LlmModelCatalogResponse, tags=["管理后台"], summary="拉取上游 VLM 视觉模型目录")
async def list_vlm_models(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: VlmModelCatalogRequest | None = None,
) -> dict:
    try:
        arguments = None if payload is None else payload.model_dump()
        result = await asyncio.to_thread(app.state.vlm_provider.list_catalog, arguments)
    except Exception as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "list_vlm_models", "provider", actor_user_id=user["id"], target_id="vlm",
        detail=f"count={len(result.get('models') or [])}", ip_address=client_ip(request),
    )
    return result


@app.get("/api/admin/providers/tts", response_model=TtsProviderResponse, tags=["管理后台"], summary="获取独立 TTS 配置")
def get_tts_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.tts_provider.public_config()


@app.put("/api/admin/providers/tts", response_model=TtsProviderResponse, tags=["管理后台"], summary="更新独立 TTS 配置")
def update_tts_provider(
    payload: TtsProviderUpdateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.tts_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_tts_provider", "provider", actor_user_id=user["id"], target_id="tts",
        ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/tts/test", response_model=TtsProviderResponse, tags=["管理后台"], summary="测试独立 TTS 连接")
async def test_tts_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: TtsProviderTestRequest | None = None,
) -> dict:
    arguments = None if payload is None else payload.model_dump(exclude_none=True)
    try:
        result = await asyncio.to_thread(app.state.tts_provider.test, arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "test_tts_provider_failed", "provider", actor_user_id=user["id"], target_id="tts",
            detail=str(error)[:200], ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_tts_provider", "provider", actor_user_id=user["id"], target_id="tts",
        ip_address=client_ip(request),
    )
    return result


# ------------------------------ 邮件服务（SMTP 找回密码） ------------------------------


@app.get("/api/admin/providers/mail", response_model=MailProviderResponse, tags=["管理后台"], summary="获取邮件服务配置")
def get_mail_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.mail_provider.public_config()


@app.put("/api/admin/providers/mail", response_model=MailProviderResponse, tags=["管理后台"], summary="更新邮件服务配置")
def update_mail_provider(
    payload: MailProviderUpdateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.mail_provider.update(payload.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_mail_provider", "provider", actor_user_id=user["id"], target_id="mail",
        ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/mail/test", response_model=MailProviderResponse, tags=["管理后台"], summary="测试邮件服务连接")
async def test_mail_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: MailProviderTestRequest | None = None,
) -> dict:
    arguments = None if payload is None else payload.model_dump(exclude_none=True)
    try:
        result = await asyncio.to_thread(app.state.mail_provider.test, arguments)
    except Exception as error:
        app.state.auth_store.audit(
            "test_mail_provider_failed", "provider", actor_user_id=user["id"], target_id="mail",
            detail=str(error)[:200], ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_mail_provider", "provider", actor_user_id=user["id"], target_id="mail",
        ip_address=client_ip(request),
    )
    return result


# ------------------------------ 音乐生成（远端 YuE2 Studio） ------------------------------


def _music_job_response(record: dict) -> dict:
    return MusicJobResponse(**record).model_dump()


def _music_scope_owner_id(user: dict, user_id: str | None) -> str | None:
    """音乐任务/对话列表的归属作用域。

    管理员可传 `user_id`（具体账号 id 或 `all`）查看其他用户数据；普通账号始终只看本人。
    """
    if user["role"] in {"admin", "super_admin"} and user_id is not None:
        return None if user_id == "all" else user_id
    return user["id"]


def _music_read_owner_id(user: dict) -> str | None:
    """单项读取（任务详情、歌词、对话详情）的归属过滤：管理员可只读访问任意账号，普通账号仅限本人。"""
    return None if user["role"] in {"admin", "super_admin"} else user["id"]


def _music_retry_owner_id(user: dict) -> str | None:
    """重试的归属过滤：管理员可跨账号重试失败任务，普通账号仅限本人。"""
    return None if user["role"] in {"admin", "super_admin"} else user["id"]


@app.get("/api/admin/providers/music", response_model=MusicProviderResponse, tags=["管理后台"], summary="获取音乐生成服务配置")
def get_music_provider(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return app.state.music_jobs.public_config()


@app.put("/api/admin/providers/music", response_model=MusicProviderResponse, tags=["管理后台"], summary="更新音乐生成服务配置")
def update_music_provider(
    payload: MusicProviderUpdateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        result = app.state.music_jobs.update_provider(payload.base_url, payload.access_key)
    except (MusicServiceError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_music_provider", "provider", actor_user_id=user["id"], target_id="music",
        ip_address=client_ip(request),
    )
    return result


@app.post("/api/admin/providers/music/test", response_model=MusicProviderResponse, tags=["管理后台"], summary="测试音乐生成服务连接")
async def test_music_provider(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: MusicProviderTestRequest | None = None,
) -> dict:
    arguments = payload or MusicProviderTestRequest()
    try:
        result = await asyncio.to_thread(app.state.music_jobs.test, arguments.base_url, arguments.access_key)
    except Exception as error:
        app.state.auth_store.audit(
            "test_music_provider_failed", "provider", actor_user_id=user["id"], target_id="music",
            detail=str(error)[:200], ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_music_provider", "provider", actor_user_id=user["id"], target_id="music",
        ip_address=client_ip(request),
    )
    return result


@app.get("/api/music/status", tags=["音乐"], summary="音乐生成服务状态（供音乐页提示条）")
def music_status(user: Annotated[dict, Depends(current_user)]) -> dict:
    config = app.state.music_jobs.public_config()
    return {"configured": config["configured"], "base_url": config["base_url"], "credential_ready": config["credential_ready"]}


def provider_limits_payload() -> dict:
    manager: ProviderLimitManager = app.state.provider_limits
    policies, runtime = manager.snapshot()
    pools: dict[tuple[str, str], dict] = {}
    models: dict[tuple[str, str], set[str]] = {}
    llm_labels = {
        "dashscope": "阿里云百炼", "siliconflow": "硅基流动", "modelscope": "魔搭",
        "deepseek": "DeepSeek", "zhipu": "智谱", "qiniu": "七牛云", "internai": "端砚",
    }

    def add(pool: str, kind: str, model: str = "", label: str | None = None) -> None:
        key = (pool, kind)
        if key not in pools:
            pools[key] = {"pool": pool, "kind": kind, "label": label or llm_labels.get(pool, pool)}
            models[key] = set()
        if model:
            models[key].add(model)

    for key in cloud_video_provider_keys():
        add(key, "video", label=cloud_video_provider_spec(key).label)
    for workflow in (*WORKFLOWS, *enabled_dashscope_video_workflows()):
        if workflow.cloud_provider and workflow.cloud_model:
            add(workflow.cloud_provider, "video", workflow.cloud_model)

    store = app.state.store
    llm_config = store.get_llm_settings()
    vlm_config = store.get_vlm_settings()
    llm_url = llm_config.get("base_url") or ""
    vlm_url = app.state.vlm_provider.base_url(vlm_config)
    add("dashscope", "llm")
    if llm_url:
        pool = llm_pool_key(llm_url)
        add(pool, "llm", llm_config.get("model") or "")
        for model in app.state.llm_provider.assistant_models():
            add(pool, "llm", model)
    if vlm_url:
        add(llm_pool_key(vlm_url), "llm", vlm_config.get("model") or "")
    for settings_row in store.list_llm_endpoint_credentials():
        if base_url := settings_row.get("base_url"):
            add(llm_pool_key(base_url), "llm", settings_row.get("model") or "")
    for row in (*policies, *runtime):
        add(row["pool"], row["kind"], row["model"])
    return {
        "pools": [dict(value, models=sorted(models[key])) for key, value in pools.items()],
        "policies": policies,
        "runtime": runtime,
    }


@app.get("/api/admin/providers/limits", tags=["管理后台"], summary="获取供应商限流配置与状态")
def get_provider_limit_settings(_: Annotated[dict, Depends(super_admin_user)]) -> dict:
    return provider_limits_payload()


@app.patch("/api/admin/providers/limits", tags=["管理后台"], summary="更新供应商或模型限流配置")
def update_provider_limit_settings(
    payload: ProviderLimitPolicy,
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    if not any(
        scope["pool"] == payload.pool and scope["kind"] == payload.kind
        for scope in provider_limits_payload()["pools"]
    ):
        raise HTTPException(status_code=404, detail="供应商限流范围不存在")
    app.state.provider_limits.save(payload)
    app.state.auth_store.audit(
        "update_provider_limits", "provider", actor_user_id=user["id"],
        target_id=f"{payload.kind}:{payload.pool}", ip_address=client_ip(request),
        detail=payload.model_dump_json(exclude={"pool", "kind"}, exclude_none=True),
    )
    return provider_limits_payload()


@app.get(
    "/api/admin/providers/cloud-video",
    response_model=list[CloudVideoProviderResponse],
    tags=["管理后台"],
    summary="获取云端视频供应商配置列表",
)
def get_cloud_video_providers(_: Annotated[dict, Depends(super_admin_user)]) -> list[dict]:
    return CloudVideoService.instance().public_configs()


@app.put(
    "/api/admin/providers/cloud-video/{provider_key}",
    response_model=CloudVideoProviderResponse,
    tags=["管理后台"],
    summary="更新云端视频供应商配置",
)
def update_cloud_video_provider(
    provider_key: Annotated[str, ApiPath(description="云端视频供应商标识（如 dashscope）")],
    payload: CloudVideoProviderUpdateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    if provider_key not in cloud_video_provider_keys():
        raise HTTPException(status_code=404, detail="云端视频供应商不存在")
    try:
        result = CloudVideoService.instance().update_provider(provider_key, payload.model_dump(exclude_unset=True))
    except (CloudVideoError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "update_cloud_video_provider", "provider", actor_user_id=user["id"],
        target_id=f"cloud-video:{provider_key}", ip_address=client_ip(request),
    )
    return result


@app.post(
    "/api/admin/providers/cloud-video/{provider_key}/test",
    response_model=CloudVideoProviderResponse,
    tags=["管理后台"],
    summary="测试云端视频供应商连接",
)
async def test_cloud_video_provider(
    provider_key: Annotated[str, ApiPath(description="云端视频供应商标识（如 dashscope）")],
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: CloudVideoProviderTestRequest | None = None,
) -> dict:
    arguments = payload or CloudVideoProviderTestRequest()
    if provider_key not in cloud_video_provider_keys():
        raise HTTPException(status_code=404, detail="云端视频供应商不存在")
    try:
        result = await asyncio.to_thread(
            CloudVideoService.instance().test_provider, provider_key,
            base_url=arguments.base_url, api_key=arguments.api_key, api_secret=arguments.api_secret,
            reuse_llm_api_key=arguments.reuse_llm_api_key,
        )
    except Exception as error:
        app.state.auth_store.audit(
            "test_cloud_video_provider_failed", "provider", actor_user_id=user["id"],
            target_id=f"cloud-video:{provider_key}", detail=str(error)[:200], ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=str(error)) from error
    app.state.auth_store.audit(
        "test_cloud_video_provider", "provider", actor_user_id=user["id"],
        target_id=f"cloud-video:{provider_key}", ip_address=client_ip(request),
    )
    return result


def _dashscope_catalog_before_enable(connection: Any, model_id: str, prices: list[dict[str, Any]]) -> None:
    """在目录启用事务中校验并初始化该模型的计费规则。

    工作流注册表负责模型能力与官方价格分档，本层只负责把回调接入目录事务。
    动态目录未接入注册表模板或价格不完整时，整个启用操作回滚。
    """
    try:
        from .workflow_registry import ensure_dashscope_video_price_rules
    except ImportError as error:  # pragma: no cover - rolling deployments
        raise ValueError("百炼视频模型注册表尚未提供计费规则检查") from error
    if not prices:
        raise ValueError("该模型的上游目录没有返回已核对的官方计费分档，不能启用")
    ensure_dashscope_video_price_rules(connection, model_id, prices)


def _dashscope_catalog_public_error(error: Exception, action: str) -> str:
    """给目录管理页返回可操作提示，不把数据库/驱动原始异常透出。"""
    if isinstance(error, (ValueError, TypeError)):
        return str(error)[:500] or f"{action}失败。"
    return f"{action}失败，请稍后重试并检查服务日志。"


@app.get(
    "/api/admin/providers/cloud-video/dashscope/models",
    tags=["管理后台"],
    summary="获取百炼视频模型目录",
)
def get_dashscope_video_models(
    _: Annotated[dict, Depends(super_admin_user)],
    include_history: bool = Query(default=False, description="是否附带每个模型最近的同步快照"),
    limit: int = Query(default=1000, ge=1, le=5000, description="最多返回的模型条目数"),
) -> dict[str, Any]:
    return CloudVideoService.instance().dashscope_video_catalog(
        include_history=include_history,
        limit=limit,
    )


@app.get(
    "/api/admin/providers/cloud-video/dashscope/models/history",
    tags=["管理后台"],
    summary="获取百炼视频模型目录同步历史",
)
def get_dashscope_video_model_history(
    _: Annotated[dict, Depends(super_admin_user)],
    limit: int = Query(default=100, ge=1, le=1000, description="最多返回的目录同步记录数"),
) -> dict[str, Any]:
    return {"history": CloudVideoService.instance().dashscope_video_catalog_history(limit=limit)}


@app.post(
    "/api/admin/providers/cloud-video/dashscope/models/sync",
    tags=["管理后台"],
    summary="同步百炼视频模型目录",
)
async def sync_dashscope_video_models(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict[str, Any]:
    try:
        result = await asyncio.to_thread(
            CloudVideoService.instance().sync_dashscope_video_models,
        )
    except Exception as error:
        app.state.auth_store.audit(
            "sync_dashscope_video_models_failed", "provider", actor_user_id=user["id"],
            target_id="cloud-video:dashscope",
            detail=f"{type(error).__name__}: {str(error)[:200]}", ip_address=client_ip(request),
        )
        raise HTTPException(status_code=502, detail=_dashscope_catalog_public_error(error, "同步百炼模型目录")) from error
    app.state.auth_store.audit(
        "sync_dashscope_video_models", "provider", actor_user_id=user["id"],
        target_id="cloud-video:dashscope", ip_address=client_ip(request),
    )
    return result


@app.put(
    "/api/admin/providers/cloud-video/dashscope/models",
    tags=["管理后台"],
    summary="更新百炼视频模型启用状态",
)
def update_dashscope_video_models(
    request: Request,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
    payload: dict[str, Any],
) -> dict[str, Any]:
    raw_items = payload.get("models") if isinstance(payload, dict) else None
    if raw_items is None and isinstance(payload, dict):
        raw_items = [payload]
    if not isinstance(raw_items, list) or not raw_items:
        raise HTTPException(status_code=422, detail="models 必须是非空数组")
    try:
        result = CloudVideoService.instance().update_dashscope_video_models(
            raw_items,
            before_enable=_dashscope_catalog_before_enable,
        )
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail=_dashscope_catalog_public_error(error, "更新百炼模型状态")) from error
    except Exception as error:
        app.state.auth_store.audit(
            "update_dashscope_video_models_failed", "provider", actor_user_id=user["id"],
            target_id="cloud-video:dashscope",
            detail=f"{type(error).__name__}: {str(error)[:200]}", ip_address=client_ip(request),
        )
        raise HTTPException(status_code=500, detail="更新百炼模型状态失败，请稍后重试并检查服务日志。") from error
    app.state.auth_store.audit(
        "update_dashscope_video_models", "provider", actor_user_id=user["id"],
        target_id="cloud-video:dashscope", ip_address=client_ip(request),
    )
    return result


@app.get("/api/music/config", tags=["音乐"], summary="音乐创建表单的远端能力快照（LoRA 适配器）")
async def music_config(user: Annotated[dict, Depends(current_user)]) -> dict:
    return await asyncio.to_thread(app.state.music_jobs.remote_config)


@app.get("/api/music/jobs", response_model=list[MusicJobResponse], tags=["音乐"], summary="音乐任务列表（管理员可查全部用户）")
def list_music_jobs(
    user: Annotated[dict, Depends(current_user)],
    limit: int = Query(default=100, ge=1, le=200),
    user_id: str | None = Query(default=None, description="管理员查看指定账号（或 all）的音乐任务"),
) -> list[dict]:
    rows = app.state.store.list_music_jobs(_music_scope_owner_id(user, user_id), limit=limit)
    return [_music_job_response(row) for row in rows]


@app.post("/api/music/jobs", response_model=MusicJobResponse, tags=["音乐"], summary="提交音乐生成任务")
async def create_music_job(
    payload: MusicJobCreateRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        record = await asyncio.to_thread(
            app.state.music_jobs.enqueue,
            user["id"],
            title=payload.title,
            style=payload.style,
            lyrics=payload.lyrics,
            duration_seconds=payload.duration_seconds,
            output_format=payload.output_format,
            steps=payload.steps,
            seed=payload.seed,
            lm_seed=payload.lm_seed,
            cot=payload.cot,
            adapters=[item.model_dump() for item in (payload.adapters or [])] or None,
        )
    except MusicServiceError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YuE2Error as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return _music_job_response(record)


@app.post("/api/music/vibe", response_model=MusicJobResponse, tags=["音乐"], summary="一句话描述生成音乐（大模型扩写风格与歌词后提交）")
async def create_music_from_vibe(
    payload: MusicVibeRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        record = await asyncio.to_thread(
            app.state.music_jobs.create_from_vibe,
            user["id"],
            description=payload.description,
            duration_seconds=payload.duration_seconds,
            instrumental=payload.instrumental,
            llm_provider=app.state.llm_provider,
        )
    except MusicServiceError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except LlmRateLimitError:
        raise
    except LlmError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except YuE2Error as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return _music_job_response(record)


@app.post("/api/music/jobs/{job_id}/retry", response_model=MusicJobResponse, tags=["音乐"], summary="重试失败的音乐任务（优先复用远端已生成的歌曲）")
async def retry_music_job(job_id: Annotated[str, ApiPath(description="音乐任务 ID")], user: Annotated[dict, Depends(mutating_user)]) -> dict:
    owner_scope = _music_retry_owner_id(user)
    record = app.state.store.get_music_job(job_id, owner_user_id=owner_scope)
    if not record:
        raise HTTPException(status_code=404, detail="音乐任务不存在")
    try:
        record = await asyncio.to_thread(app.state.music_jobs.retry_job, job_id, owner_scope)
    except MusicServiceError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return _music_job_response(record)


def _music_chat_message_response(record: dict) -> dict:
    return MusicChatMessageResponse(**record).model_dump()


def _music_chat_response(record: dict) -> dict:
    return MusicChatResponse(**record).model_dump()


@app.post("/api/music/chats", response_model=MusicChatResponse, tags=["音乐"], summary="新建音乐对话（可锚定已有歌曲迭代）")
async def create_music_chat(
    payload: MusicChatCreateRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        record = await asyncio.to_thread(
            create_music_chat_record, app.state.store, user["id"], anchor_job_id=payload.anchor_job_id,
        )
    except MusicChatNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return _music_chat_response(record)


@app.get("/api/music/chats", response_model=list[MusicChatResponse], tags=["音乐"], summary="音乐对话列表（管理员可查全部用户）")
def list_music_chats(
    user: Annotated[dict, Depends(current_user)],
    user_id: str | None = Query(default=None, description="管理员查看指定账号（或 all）的音乐对话"),
) -> dict:
    rows = app.state.store.list_music_chats(_music_scope_owner_id(user, user_id))
    return [_music_chat_response(row) for row in rows]


@app.patch("/api/music/chats/{chat_id}", response_model=MusicChatResponse, tags=["音乐"], summary="重命名音乐对话")
async def rename_music_chat(
    chat_id: Annotated[str, ApiPath(description="音乐对话 ID")],
    payload: MusicChatUpdateRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    chat = app.state.store.get_music_chat(chat_id, owner_user_id=user["id"])
    if not chat:
        raise HTTPException(status_code=404, detail="对话不存在")
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="对话名称不能为空")
    record = await asyncio.to_thread(app.state.store.update_music_chat, chat_id, title=title)
    return _music_chat_response(record or chat)


@app.get("/api/music/chats/{chat_id}", response_model=MusicChatDetailResponse, tags=["音乐"], summary="音乐对话详情（消息 + 锚点歌曲摘要；管理员可只读查看）")
def get_music_chat_detail(
    chat_id: Annotated[str, ApiPath(description="音乐对话 ID")],
    user: Annotated[dict, Depends(current_user)],
) -> dict:
    read_owner = _music_read_owner_id(user)
    chat = app.state.store.get_music_chat(chat_id, owner_user_id=read_owner)
    if not chat:
        raise HTTPException(status_code=404, detail="对话不存在")
    messages = [_music_chat_message_response(row) for row in app.state.store.list_music_chat_messages(chat_id)]
    anchor_job_id = str(chat.get("anchor_job_id") or "")
    anchor = app.state.store.get_music_job(anchor_job_id, owner_user_id=read_owner) if anchor_job_id else None
    return MusicChatDetailResponse(
        **_music_chat_response(chat),
        messages=messages,
        anchor_job=_music_job_response(anchor) if anchor else None,
    ).model_dump()


@app.post("/api/music/chats/{chat_id}/messages", response_model=MusicChatDetailResponse, tags=["音乐"], summary="音乐对话发消息（返回本轮助手提案）")
async def send_music_chat_message_endpoint(
    chat_id: Annotated[str, ApiPath(description="音乐对话 ID")],
    payload: MusicChatMessageRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    chat = app.state.store.get_music_chat(chat_id, owner_user_id=user["id"])
    if not chat:
        raise HTTPException(status_code=404, detail="对话不存在")
    try:
        result = await asyncio.to_thread(
            send_music_chat_message, app.state.store, chat_id, user["id"], payload.content, app.state.llm_provider,
            duration_seconds=payload.duration_seconds, instrumental=payload.instrumental,
        )
    except MusicChatNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except MusicChatError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except LlmRateLimitError:
        raise
    except LlmError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    chat = app.state.store.get_music_chat(chat_id, owner_user_id=user["id"]) or result["chat"]
    anchor_job_id = str(chat.get("anchor_job_id") or "")
    anchor = app.state.store.get_music_job(anchor_job_id, owner_user_id=user["id"]) if anchor_job_id else None
    return MusicChatDetailResponse(
        **_music_chat_response(chat),
        messages=[
            _music_chat_message_response(result["user_message"]),
            _music_chat_message_response(result["assistant_message"]),
        ],
        anchor_job=_music_job_response(anchor) if anchor else None,
    ).model_dump()


@app.post("/api/music/chats/{chat_id}/messages/stream", tags=["音乐"], summary="音乐对话发消息（SSE 流式：user_message/delta/done/error）")
async def stream_music_chat_message_endpoint(
    chat_id: Annotated[str, ApiPath(description="音乐对话 ID")],
    payload: MusicChatMessageRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> StreamingResponse:
    chat = app.state.store.get_music_chat(chat_id, owner_user_id=user["id"])
    if not chat:
        raise HTTPException(status_code=404, detail="对话不存在")
    generator = stream_music_chat_message(
        app.state.store, chat_id, user["id"], payload.content, app.state.llm_provider,
        duration_seconds=payload.duration_seconds, instrumental=payload.instrumental,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/music/chats/{chat_id}/generate", response_model=MusicJobResponse, tags=["音乐"], summary="把对话提案入队生成（幂等）")
async def generate_music_chat_proposal(
    chat_id: Annotated[str, ApiPath(description="音乐对话 ID")],
    payload: MusicChatGenerateRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        record = await asyncio.to_thread(
            generate_from_proposal, app.state.store, chat_id, user["id"], payload.message_id,
        )
    except MusicChatNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except MusicChatError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except MusicServiceError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except YuE2Error as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    return _music_job_response(record)


@app.delete("/api/music/chats/{chat_id}", tags=["音乐"], summary="删除音乐对话")
async def delete_music_chat(
    chat_id: Annotated[str, ApiPath(description="音乐对话 ID")],
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    chat = app.state.store.get_music_chat(chat_id, owner_user_id=user["id"])
    if not chat:
        raise HTTPException(status_code=404, detail="对话不存在")
    await asyncio.to_thread(app.state.store.delete_music_chat, chat_id, user["id"])
    return {"ok": True}


@app.get("/api/music/jobs/{job_id}", response_model=MusicJobResponse, tags=["音乐"], summary="音乐任务详情（管理员可只读查看）")
def get_music_job(job_id: Annotated[str, ApiPath(description="音乐任务 ID")], user: Annotated[dict, Depends(current_user)]) -> dict:
    record = app.state.store.get_music_job(job_id, owner_user_id=_music_read_owner_id(user))
    if not record:
        raise HTTPException(status_code=404, detail="音乐任务不存在")
    return _music_job_response(record)


@app.get("/api/music/jobs/{job_id}/lyrics", response_model=MusicLyricsResponse, tags=["音乐"], summary="获取歌曲歌词时间轴（管理员可只读查看）")
def get_music_lyrics(job_id: Annotated[str, ApiPath(description="音乐任务 ID")], user: Annotated[dict, Depends(current_user)]) -> MusicLyricsResponse:
    if not app.state.store.get_music_job(job_id, owner_user_id=_music_read_owner_id(user)):
        raise HTTPException(status_code=404, detail="音乐任务不存在")
    return music_lyrics_status(app.state.store, job_id)


@app.post("/api/music/jobs/{job_id}/lyrics", response_model=MusicLyricsResponse, tags=["音乐"], summary="对齐歌曲歌词")
def align_music_lyrics(job_id: Annotated[str, ApiPath(description="音乐任务 ID")], user: Annotated[dict, Depends(mutating_user)]) -> MusicLyricsResponse:
    record = app.state.store.get_music_job(job_id, owner_user_id=user["id"])
    if not record:
        raise HTTPException(status_code=404, detail="音乐任务不存在")
    if record["status"] != "succeeded" or not record["result_url"]:
        raise HTTPException(status_code=409, detail="歌曲生成完成后可对齐歌词")
    try:
        return start_music_lyrics(app.state.store, record)
    except MusicLyricsBusy as error:
        raise HTTPException(status_code=429, detail=str(error)) from error


@app.delete("/api/music/jobs/{job_id}", tags=["音乐"], summary="删除音乐任务记录")
async def delete_music_job(
    job_id: Annotated[str, ApiPath(description="音乐任务 ID")],
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    record = app.state.store.get_music_job(job_id, owner_user_id=user["id"])
    if not record:
        raise HTTPException(status_code=404, detail="音乐任务不存在")
    if record.get("status") in ("queued", "running"):
        raise HTTPException(status_code=409, detail="任务进行中，暂不能删除")
    await asyncio.to_thread(app.state.store.delete_music_job, job_id, user["id"])
    return {"ok": True}


@app.post(
    "/api/admin/providers/secret",
    response_model=ProviderSecretRevealResponse,
    tags=["管理后台"],
    summary="取回已保存的明文凭据（界面「复制 Key」）",
)
def admin_reveal_provider_secret(
    payload: ProviderSecretRevealRequest,
    request: Request,
    response: Response,
    user: Annotated[dict, Depends(mutating_super_admin_user)],
) -> dict:
    try:
        value = reveal_secret(app.state, payload.provider, payload.field, provider_key=payload.provider_key)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    response.headers["Cache-Control"] = "no-store"
    target = f"{payload.provider}.{payload.field}"
    if payload.provider_key:
        target = f"{payload.provider}.{payload.provider_key}.{payload.field}"
    app.state.auth_store.audit(
        "reveal_provider_secret", "provider", actor_user_id=user["id"],
        target_id=target,
        detail="revealed" if value else "empty", ip_address=client_ip(request),
    )
    return {"provider": payload.provider, "field": payload.field, "value": value}


@app.get("/api/llm/skills", response_model=SkillsListResponse, tags=["大模型"], summary="获取 MiniMax H3 官方提示词技能列表")
def get_llm_skills(_: Annotated[dict, Depends(current_user)]) -> dict:
    from .llm_minimax_skills import list_h3_skills_payload
    return {"skills": list_h3_skills_payload()}


@app.get("/api/skill-packs", response_model=SkillPackListResponse, tags=["导演台"], summary="列出导演台技能包配方")
def get_skill_packs(_: Annotated[dict, Depends(current_user)]) -> dict:
    from .skill_packs import list_pack_catalog

    return {"packs": list_pack_catalog()}


@app.get("/api/llm/status", response_model=LlmStatusResponse, tags=["大模型"], summary="查询大模型服务可用状态")
def get_llm_status(_: Annotated[dict, Depends(current_user)]) -> dict:
    available, reason = app.state.llm_provider.availability()
    config = app.state.llm_provider.public_config()
    vlm = getattr(app.state, "vlm_provider", None)
    vlm_available = False
    vlm_model = None
    if vlm is not None:
        vlm_available, _vlm_reason = vlm.availability()
        vlm_config = vlm.public_config()
        vlm_model = vlm_config.get("model")
    vision = llm_status_vision_fields(
        llm_available=available,
        llm_model=config.get("model"),
        vlm_available=vlm_available,
        vlm_model=vlm_model,
    )
    return {
        "available": available,
        "message": reason,
        "model": config.get("model"),
        **vision,
    }


@app.get("/api/vlm/status", response_model=VlmStatusResponse, tags=["大模型"], summary="查询视觉模型服务可用状态")
def get_vlm_status(_: Annotated[dict, Depends(current_user)]) -> dict:
    vlm = getattr(app.state, "vlm_provider", None)
    if vlm is None:
        return {"available": False, "message": "视觉模型尚未启用。请在管理设置 → VLM 视觉模型 中配置后再使用看图功能。", "model": None}
    available, reason = vlm.availability()
    config = vlm.public_config()
    return {
        "available": available,
        "message": reason,
        "model": config.get("model"),
    }


@app.post("/api/llm/optimize-prompt", response_model=PromptOptimizeResponse, tags=["大模型"], summary="优化视频或图片生成提示词")
async def optimize_prompt_endpoint(
    payload: PromptOptimizeRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    available, reason = app.state.llm_provider.availability()
    if not available:
        raise HTTPException(status_code=503, detail=reason or "大模型服务暂未启用或不可用")

    pack_id = str(payload.skill_pack_id or "").strip() or None
    if pack_id:
        from .skill_packs import UnknownSkillPackError, validate_skill_pack_id

        try:
            validate_skill_pack_id(pack_id)
        except UnknownSkillPackError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    # 积分按次计费：调用前预检余额，成功后扣费（失败不扣）；未配置积分服务时跳过。
    credits = getattr(app.state, "credits", None)
    if credits is not None:
        try:
            credits.require_call_balance(user, "llm", "optimize_prompt")
        except CreditInsufficientError as error:
            raise HTTPException(status_code=402, detail=str(error)) from error
    try:
        with LlmUsageCollector() as collector:
            optimized = await asyncio.to_thread(
                app.state.llm_provider.optimize_prompt,
                payload.prompt,
                media_type=payload.media_type,
                workflow_name=payload.workflow_name,
                skill_id=payload.skill_id,
                skill_pack_id=pack_id,
                reference_count=payload.reference_count or 0,
                workflow_id=payload.workflow_id,
                image_urls=payload.image_urls,
                duration_seconds=payload.duration_seconds,
            )
    except (LlmError, requests.exceptions.RequestException) as error:
        raise_as_llm_http(error)
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"提示词优化异常：{error}") from error
    if credits is not None:
        credits.consume_call(
            user, "llm", "optimize_prompt", usage=collector.usage(),
            model=app.state.store.get_llm_settings().get("model"),
        )


    app.state.auth_store.audit(
        "optimize_prompt", "llm", actor_user_id=user["id"], target_id="prompt",
        detail=f"media_type={payload.media_type}; skill_id={payload.skill_id or 'default'}; skill_pack_id={pack_id or 'default'}; refs={payload.reference_count or 0}",
        ip_address=client_ip(request),
    )
    return {
        "original_prompt": payload.prompt,
        "optimized_prompt": optimized["optimized_prompt"],
        "optimized_prompt_zh": optimized["optimized_prompt_zh"],
        "skill_id": payload.skill_id,
        "skill_pack_id": pack_id,
    }


def _image_upload_to_data_url(upload: UploadFile, content: bytes) -> str:
    import base64

    mime = upload.content_type or "image/png"
    if not mime.startswith("image/"):
        mime = "image/png"
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


@app.post("/api/llm/analyze-subject", response_model=AnalyzeSubjectResponse, tags=["大模型"], summary="根据参考图提取主体外貌描述")
async def analyze_subject_endpoint(
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
    image: Annotated[UploadFile, File(description="主体参考图")],
    kind: Annotated[str, Form()] = "character",
    name: Annotated[str, Form()] = "主体",
) -> dict:
    if app.state.vlm_provider.vision_model_name() is None:
        raise HTTPException(status_code=503, detail=ANALYSIS_UNAVAILABLE_MESSAGE)
    content = await image.read()
    if not content:
        raise HTTPException(status_code=422, detail="请上传主体参考图后再提取外貌")
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="参考图超过 8MB，请压缩后再试")
    if image.content_type and not image.content_type.startswith("image/"):
        raise HTTPException(status_code=422, detail="主体分析仅接受图片文件")
    credits = getattr(app.state, "credits", None)
    if credits is not None:
        try:
            credits.require_call_balance(user, "vlm", "analyze_subject")
        except CreditInsufficientError as error:
            raise HTTPException(status_code=402, detail=str(error)) from error

    try:
        with LlmUsageCollector() as collector:
            description = await asyncio.to_thread(
                app.state.vlm_provider.analyze_subject,
                image_data_url=_image_upload_to_data_url(image, content),
                kind=kind,
                name=name,
            )
    except (LlmError, requests.exceptions.RequestException) as error:
        raise_as_llm_http(error)
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"主体特征提取异常：{error}") from error
    if credits is not None:
        credits.consume_call(
            user, "vlm", "analyze_subject", usage=collector.usage(),
            model=app.state.vlm_provider.vision_model_name(),
        )

    app.state.auth_store.audit(
        "analyze_subject", "vlm", actor_user_id=user["id"], target_id="director",
        detail=f"kind={kind}; name={name}",
        ip_address=client_ip(request),
    )
    return {"description": description, "kind": kind, "name": name}


@app.post("/api/llm/reverse-prompt", response_model=PromptReverseResponse, tags=["大模型"], summary="根据参考图反推生成提示词")
async def reverse_prompt_endpoint(
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
    image: Annotated[UploadFile, File(description="待反推的参考图")],
    media_type: Annotated[str, Form()] = "video",
    hint: Annotated[str, Form(max_length=200)] = "",
) -> dict:
    if app.state.vlm_provider.vision_model_name() is None:
        raise HTTPException(status_code=503, detail=ANALYSIS_UNAVAILABLE_MESSAGE)
    media_key = str(media_type or "video").strip().lower()
    if media_key not in {"video", "image"}:
        raise HTTPException(status_code=422, detail="media_type 仅支持 video 或 image")
    content = await image.read()
    if not content:
        raise HTTPException(status_code=422, detail="请上传参考图后再反推提示词")
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="参考图超过 8MB，请压缩后再试")
    if image.content_type and not image.content_type.startswith("image/"):
        raise HTTPException(status_code=422, detail="提示词反推仅接受图片文件")
    credits = getattr(app.state, "credits", None)
    if credits is not None:
        try:
            credits.require_call_balance(user, "vlm", "reverse_prompt")
        except CreditInsufficientError as error:
            raise HTTPException(status_code=402, detail=str(error)) from error

    try:
        with LlmUsageCollector() as collector:
            result = await asyncio.to_thread(
                app.state.vlm_provider.reverse_prompt,
                image_data_url=_image_upload_to_data_url(image, content),
                media_type=media_key,
                hint=str(hint or "").strip()[:200],
            )
    except (LlmError, requests.exceptions.RequestException) as error:
        raise_as_llm_http(error)
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"提示词反推异常：{error}") from error
    if credits is not None:
        credits.consume_call(
            user, "vlm", "reverse_prompt", usage=collector.usage(),
            model=app.state.vlm_provider.vision_model_name(),
        )

    app.state.auth_store.audit(
        "reverse_prompt", "vlm", actor_user_id=user["id"], target_id="prompt",
        detail=f"media_type={media_key}",
        ip_address=client_ip(request),
    )
    return {
        "chinese_prompt": result["chinese_prompt"],
        "english_prompt": result["english_prompt"],
        "media_type": media_key,
    }


@app.post("/api/llm/split-script", response_model=ScriptSplitResponse, tags=["大模型"], summary="AI 剧本智能拆解为分镜头脚本")
async def split_script_endpoint(
    payload: ScriptSplitRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    available, reason = app.state.llm_provider.availability()
    if not available:
        raise HTTPException(status_code=503, detail=reason or "大模型服务暂未启用或不可用")

    credits = getattr(app.state, "credits", None)
    if credits is not None:
        try:
            credits.require_call_balance(user, "llm", "split_script")
        except CreditInsufficientError as error:
            raise HTTPException(status_code=402, detail=str(error)) from error
    try:
        with LlmUsageCollector() as collector:
            split_result = await asyncio.to_thread(
                app.state.llm_provider.split_script,
                payload.script,
                shot_count=payload.shot_count or 4,
                style_vibe=payload.style_vibe,
                cast_names=payload.cast_names,
                script_mode=payload.script_mode,
            )
    except (LlmError, requests.exceptions.RequestException) as error:
        raise_as_llm_http(error)
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"剧本拆解异常：{error}") from error
    if credits is not None:
        credits.consume_call(
            user, "llm", "split_script", usage=collector.usage(),
            model=app.state.store.get_llm_settings().get("model"),
        )

    app.state.auth_store.audit(
        "split_script", "llm", actor_user_id=user["id"], target_id="director",
        detail=f"shot_count={payload.shot_count or 4}; style={payload.style_vibe or 'default'}; mode={payload.script_mode}",
        ip_address=client_ip(request),
    )
    return split_result

@app.post("/api/llm/repair-continuity", tags=["大模型"], summary="局部修复相邻镜头连续性")
async def repair_continuity_endpoint(
    payload: DirectorContinuityRepairRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    available, reason = app.state.llm_provider.availability()
    if not available:
        raise HTTPException(status_code=503, detail=reason or "大模型服务不可用")
    credits = getattr(app.state, "credits", None)
    if credits is not None:
        try:
            credits.require_call_balance(user, "llm", "repair_continuity")
        except CreditInsufficientError as error:
            raise HTTPException(status_code=402, detail=str(error)) from error
    try:
        with LlmUsageCollector() as collector:
            result = await asyncio.to_thread(
                app.state.llm_provider.repair_director_continuity,
                payload.recipe,
                from_shot=payload.from_shot,
                to_shot=payload.to_shot,
            )
    except (LlmError, requests.exceptions.RequestException) as error:
        raise_as_llm_http(error)
    except Exception as error:
        raise HTTPException(status_code=400, detail=f"连续性局部修复异常：{error}") from error
    if credits is not None:
        credits.consume_call(
            user, "llm", "repair_continuity", usage=collector.usage(),
            model=app.state.store.get_llm_settings().get("model"),
        )
    app.state.auth_store.audit("repair_continuity", "llm", actor_user_id=user["id"], target_id="director", detail=f"from={payload.from_shot};to={payload.to_shot}", ip_address=client_ip(request))
    return result


@app.get(
    "/api/director/art-styles",
    response_model=DirectorArtStyleCatalogResponse,
    tags=["导演台"],
    summary="读取 34 条画风目录",
)
def list_director_art_styles(user: Annotated[dict, Depends(current_user)]) -> dict:
    del user
    return art_style_catalog_payload()


@app.get(
    "/api/director/art-styles/{style_id}/preview",
    tags=["导演台"],
    summary="读取画风预览图",
    responses={200: {"content": {"image/jpeg": {}}}},
)
def director_art_style_preview(style_id: str, user: Annotated[dict, Depends(current_user)]) -> FileResponse:
    del user
    try:
        path = ensure_art_style_preview(style_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="画风不存在") from None
    except ArtStyleCatalogError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=502, detail=f"画风预览暂不可用：{error}") from error
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@app.get("/api/voice-bank", tags=["导演台2"], summary="读取内置短剧配音声线")
def list_builtin_voice_bank(user: Annotated[dict, Depends(current_user)]) -> dict:
    del user
    return {"voices": list_voice_presets()}


@app.get(
    "/api/voice-bank/{preset_id}/audio",
    tags=["导演台2"],
    summary="读取内置声线参考音",
    responses={200: {"content": {"audio/wav": {}}}},
)
def builtin_voice_audio(preset_id: Annotated[str, ApiPath(description="内置声线 ID")], user: Annotated[dict, Depends(current_user)]) -> FileResponse:
    del user
    try:
        path = ensure_voice_prompt(preset_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="内置声线不存在") from None
    except VoiceBankError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=502, detail=f"内置参考音暂不可用：{error}") from error
    return FileResponse(
        path,
        media_type="audio/wav",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ------------------------------ 画布音频节点（TTS 配音） ------------------------------

_CANVAS_AUDIO_NAME = re.compile(r"^[0-9a-f]{32}\.(mp3|wav|ogg|m4a)$")


def _canvas_audio_dir(user_id: str) -> Path:
    directory = settings.uploads_dir / user_id / "canvas-audio"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _canvas_audio_suffix(body: bytes) -> str:
    if body[:4] == b"RIFF":
        return "wav"
    if body[:4] == b"OggS":
        return "ogg"
    if len(body) >= 12 and body[4:8] == b"ftyp":
        return "m4a"
    return "mp3"


@app.get(
    "/api/canvas/audio/options",
    tags=["画布"],
    summary="画布音频节点的音色目录与音乐服务状态",
)
def canvas_audio_options(_: Annotated[dict, Depends(current_user)]) -> dict:
    tts = app.state.tts_provider
    available, reason = tts.availability()
    provider = tts.provider_name()
    music = app.state.music_jobs.public_config()
    return {
        "tts": {
            "configured": bool(available),
            "reason": reason or "",
            "provider": provider,
            "voice": tts.voice(),
            "voices": voices_for_provider(provider),
        },
        "music": {"configured": bool(music.get("configured"))},
    }


@app.post(
    "/api/canvas/audio/tts",
    tags=["画布"],
    summary="按文本合成配音，返回可播放地址",
)
def canvas_audio_tts(
    payload: CanvasTtsRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    text = str(payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="请先输入要生成的说话内容")
    try:
        audio = app.state.tts_provider.synthesize(text, voice=(payload.voice or None))
    except LlmError as error:
        raise HTTPException(status_code=502, detail=str(error)) from error
    except Exception as error:  # noqa: BLE001 - 上游音色/网络错误统一转 502
        raise HTTPException(status_code=502, detail=f"语音合成失败：{error}") from error
    if not audio:
        raise HTTPException(status_code=502, detail="语音合成返回了空音频")
    name = f"{secrets.token_hex(16)}.{_canvas_audio_suffix(audio)}"
    _canvas_audio_dir(user["id"]).joinpath(name).write_bytes(audio)
    app.state.auth_store.audit(
        "canvas_tts", "canvas", actor_user_id=user["id"], target_id=name,
        detail=f"{len(audio)} bytes", ip_address=client_ip(request),
    )
    return {"url": f"/api/canvas/audio/files/{name}", "bytes": len(audio)}


@app.get(
    "/api/canvas/audio/files/{name}",
    tags=["画布"],
    summary="读取画布音频节点生成的音频",
)
def canvas_audio_file(
    name: Annotated[str, ApiPath(description="画布音频文件名（含扩展名，由 TTS 生成接口返回）。")],
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    if not _CANVAS_AUDIO_NAME.match(name):
        raise HTTPException(status_code=404, detail="音频不存在")
    path = _canvas_audio_dir(user["id"]) / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="音频不存在")
    return FileResponse(
        path,
        media_type=mimetypes.guess_type(name)[0] or "audio/mpeg",
        headers={"Cache-Control": "private, max-age=86400"},
    )


# ------------------------------ 画布本地上传 ------------------------------

_CANVAS_MEDIA_KINDS = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".gif": "image", ".bmp": "image", ".avif": "image",
    ".mp4": "video", ".mov": "video", ".webm": "video", ".mkv": "video",
    ".m4v": "video", ".avi": "video",
}
_CANVAS_MEDIA_NAME = re.compile(r"^[0-9a-f]{32}\.(png|jpe?g|webp|gif|bmp|avif|mp4|mov|webm|mkv|m4v|avi)$")


def _canvas_media_dir(user_id: str) -> Path:
    directory = settings.uploads_dir / user_id / "canvas-media"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@app.post(
    "/api/canvas/media",
    tags=["画布"],
    summary="上传本地图片或视频，返回画布可用的素材地址",
)
async def canvas_media_upload(
    file: Annotated[UploadFile, File(description="本地图片或视频文件")],
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix == ".jpeg":
        suffix = ".jpg"
    kind = _CANVAS_MEDIA_KINDS.get(suffix)
    if kind is None:
        raise HTTPException(
            status_code=422,
            detail="仅支持上传图片（PNG / JPG / WebP / GIF）或视频（MP4 / MOV / WebM / MKV / AVI）文件",
        )
    name = f"{secrets.token_hex(16)}{suffix}"
    destination = _canvas_media_dir(user["id"]) / name
    max_bytes = MAX_UPLOAD_BYTES if kind == "image" else CANVAS_VIDEO_MAX_UPLOAD_BYTES
    try:
        await save_upload(file, destination, max_bytes=max_bytes)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    size = destination.stat().st_size
    app.state.auth_store.audit(
        "canvas_media_upload", "canvas", actor_user_id=user["id"], target_id=name,
        detail=f"{kind} {size} bytes", ip_address=client_ip(request),
    )
    return {
        "url": f"/api/canvas/media/files/{name}",
        "kind": kind,
        "label": Path(file.filename or "").stem.strip() or ("本地视频" if kind == "video" else "本地图片"),
        "bytes": size,
    }


@app.get(
    "/api/canvas/media/files/{name}",
    tags=["画布"],
    summary="读取画布本地上传的图片或视频",
)
def canvas_media_file(
    name: Annotated[str, ApiPath(description="画布媒体文件名（含扩展名，由上传接口返回）。")],
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    if not _CANVAS_MEDIA_NAME.match(name):
        raise HTTPException(status_code=404, detail="素材不存在")
    path = _canvas_media_dir(user["id"]) / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="素材不存在")
    return FileResponse(
        path,
        media_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
        headers={"Cache-Control": "private, max-age=86400"},
    )



@app.get(
    "/api/canvas/projects",
    response_model=list[CanvasProjectListItem],
    tags=["画布"],
    summary="列出当前用户的无限画布",
)
def list_canvas_projects(
    user: Annotated[dict, Depends(current_user)],
    trashed: bool = False,
) -> list[dict]:
    return app.state.canvas_store.list_projects(user["id"], trashed=trashed)


@app.post(
    "/api/canvas/projects",
    response_model=CanvasProjectResponse,
    status_code=201,
    tags=["画布"],
    summary="创建无限画布",
)
def create_canvas_project(
    payload: CanvasProjectCreateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        created = app.state.canvas_store.create_project(user["id"], payload.title)
    except CanvasValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "create_canvas_project", "canvas", actor_user_id=user["id"], target_id=created["id"],
        detail=f"title={created['title']}",
        ip_address=client_ip(request),
    )
    return created


@app.post(
    "/api/canvas/linked",
    response_model=CanvasProjectResponse,
    tags=["画布"],
    summary="获取或创建导演项目绑定的资产画布",
)
def ensure_linked_canvas_project(
    payload: CanvasLinkedProjectRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    if not ProjectService.allows_user(payload.director_project_id, user["id"]):
        raise HTTPException(status_code=404, detail="项目不存在")
    try:
        project = app.state.canvas_store.get_or_create_linked(
            user["id"], payload.director_project_id, payload.title or "资产画布",
        )
    except CanvasValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "ensure_linked_canvas_project", "canvas", actor_user_id=user["id"], target_id=project["id"],
        detail=f"director_project_id={payload.director_project_id}",
        ip_address=client_ip(request),
    )
    return project


@app.get(
    "/api/canvas/projects/{canvas_id}",
    response_model=CanvasProjectResponse,
    tags=["画布"],
    summary="读取画布及当前草稿",
)
def get_canvas_project(canvas_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    try:
        return app.state.canvas_store.get_project(user["id"], canvas_id)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error


@app.patch(
    "/api/canvas/projects/{canvas_id}",
    response_model=CanvasProjectResponse,
    tags=["画布"],
    summary="更新画布标题、标签或收藏",
)
def update_canvas_project(
    canvas_id: str,
    payload: CanvasProjectUpdateRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        return app.state.canvas_store.update_project(
            user["id"],
            canvas_id,
            title=payload.title,
            tags=payload.tags,
            is_favorite=payload.is_favorite,
        )
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error
    except CanvasValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post(
    "/api/canvas/projects/{canvas_id}/credit-stats",
    tags=["画布"],
    summary="画布项目积分消耗统计（按节点引用的任务聚合净消耗）",
)
def canvas_project_credit_stats(
    canvas_id: str,
    payload: CanvasProjectCreditStatsRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        app.state.canvas_store.get_project(user["id"], canvas_id)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error
    return app.state.store.canvas_project_credit_stats(user["id"], payload.job_ids)


@app.post(
    "/api/canvas/projects/{canvas_id}/trash",
    tags=["画布"],
    summary="将画布移入回收站",
)
def trash_canvas_project(
    canvas_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        trashed = app.state.canvas_store.trash_project(user["id"], canvas_id)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error
    app.state.auth_store.audit(
        "trash_canvas_project", "canvas", actor_user_id=user["id"], target_id=canvas_id,
        ip_address=client_ip(request),
    )
    return {"ok": True, **trashed}


@app.post(
    "/api/canvas/projects/{canvas_id}/restore",
    response_model=CanvasProjectResponse,
    tags=["画布"],
    summary="从回收站恢复画布",
)
def restore_canvas_project(
    canvas_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        restored = app.state.canvas_store.restore_project(user["id"], canvas_id)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在或不在回收站") from error
    app.state.auth_store.audit(
        "restore_canvas_project", "canvas", actor_user_id=user["id"], target_id=canvas_id,
        ip_address=client_ip(request),
    )
    return restored


@app.delete(
    "/api/canvas/projects/{canvas_id}",
    tags=["画布"],
    summary="删除画布及其草稿历史",
)
def delete_canvas_project(
    canvas_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        app.state.canvas_store.delete_project(user["id"], canvas_id)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error
    app.state.auth_store.audit(
        "delete_canvas_project", "canvas", actor_user_id=user["id"], target_id=canvas_id,
        ip_address=client_ip(request),
    )
    return {"ok": True}


@app.put(
    "/api/canvas/projects/{canvas_id}/draft",
    response_model=CanvasDraftSaveResponse,
    tags=["画布"],
    summary="保存画布草稿（乐观版本校验）",
)
def save_canvas_draft(
    canvas_id: str,
    payload: CanvasDraftSaveRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        return app.state.canvas_store.save_draft(
            user["id"], canvas_id, payload.base_version, payload.content, payload.checksum,
        )
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error
    except CanvasConflictError as error:
        raise HTTPException(
            status_code=409,
            detail={"message": str(error), "current_version": error.current_version},
        ) from error
    except CanvasValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.get(
    "/api/canvas/projects/{canvas_id}/versions",
    response_model=list[CanvasDraftVersionItem],
    tags=["画布"],
    summary="列出画布草稿历史版本",
)
def list_canvas_versions(canvas_id: str, user: Annotated[dict, Depends(current_user)]) -> list[dict]:
    try:
        return app.state.canvas_store.list_versions(user["id"], canvas_id)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布不存在") from error


@app.post(
    "/api/canvas/projects/{canvas_id}/versions/{version}/restore",
    response_model=CanvasDraftSaveResponse,
    tags=["画布"],
    summary="恢复画布历史版本",
)
def restore_canvas_version(
    canvas_id: str,
    version: int,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        restored = app.state.canvas_store.restore_version(user["id"], canvas_id, version)
    except CanvasNotFoundError as error:
        raise HTTPException(status_code=404, detail="画布或版本不存在") from error
    except CanvasValidationError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    app.state.auth_store.audit(
        "restore_canvas_version", "canvas", actor_user_id=user["id"], target_id=canvas_id,
        detail=f"version={version}",
        ip_address=client_ip(request),
    )
    return restored


@app.post(
    "/api/director/projects",
    response_model=DirectorProjectResponse,
    status_code=201,
    tags=["导演台"],
    summary="创建导演工程",
)
def create_director_project(
    payload: DirectorProjectCreateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    title = payload.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="请填写工程标题")
    try:
        created = app.state.store.create_director_project(
            user["id"],
            title,
            project_id=payload.id,
            summary=payload.summary,
            source_script=payload.source_script,
            style_vibe=payload.style_vibe,
            requested_shot_count=payload.requested_shot_count,
            payload=payload.payload,
            created_at=payload.created_at,
            updated_at=payload.updated_at,
        )
    except DirectorPayloadError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.auth_store.audit(
        "create_director_project", "director", actor_user_id=user["id"], target_id=created["id"],
        detail=f"title={title}",
        ip_address=client_ip(request),
    )
    return public_director_project(created)


@app.get(
    "/api/director/projects/{project_id}",
    response_model=DirectorProjectResponse,
    tags=["导演台"],
    summary="读取导演工程（含原文与时间轴）",
)
def get_director_project(project_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    record = director_project_or_404(app.state.store, project_id, user)
    kind = payload_kind(record.get("payload"))
    if kind == PAYLOAD_KIND_RECIPE:
        record = dict(record)
        storage = getattr(app.state, "resource_storage", None)
        latest_recipe = normalize_recipe_payload(record["payload"])
        recipe = sync_recipe_asset_images(app.state.store, latest_recipe, resource_storage=storage)
        merged_execution = merge_recipe_execution(latest_recipe, recipe, scope="all")
        if merged_execution != latest_recipe:
            record = persist_recipe_execution(app.state.store, project_id, recipe, scope="all")
        else:
            record["payload"] = recipe
    elif kind == PAYLOAD_KIND_BATCH:
        record = dict(record)
        record["payload"] = sync_batch_items(app.state.store, record["payload"])
    data = public_director_project(record)
    active = app.state.store.get_active_director_operation(project_id)
    if active is not None:
        data["active_operation"] = public_director_operation(active)
    return data


@app.put(
    "/api/director/projects/{project_id}",
    response_model=DirectorProjectResponse,
    tags=["导演台"],
    summary="更新导演工程",
)
def update_director_project(
    project_id: str,
    payload: DirectorProjectUpdateRequest,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    current = director_project_or_404(app.state.store, project_id, user)
    title = payload.title.strip() if payload.title is not None else None
    if title is not None and not title:
        raise HTTPException(status_code=422, detail="请填写工程标题")
    try:
        updated = app.state.store.update_director_project(
            project_id,
            title=title,
            summary=payload.summary,
            source_script=payload.source_script,
            style_vibe=payload.style_vibe,
            requested_shot_count=payload.requested_shot_count,
            payload=payload.payload,
            update_style_vibe="style_vibe" in payload.model_fields_set,
            update_requested_shot_count="requested_shot_count" in payload.model_fields_set,
            expected_content_revision=payload.expected_content_revision,
            force=payload.force,
            content_update=True,
            payload_merger=(
                (lambda latest, incoming: merge_recipe_creative(
                    latest, incoming, deleted_take_ids=payload.deleted_take_ids
                ))
                if payload.payload is not None
                and payload_kind(current.get("payload")) == PAYLOAD_KIND_RECIPE
                and payload_kind(payload.payload) == PAYLOAD_KIND_RECIPE
                else None
            ),
        )
    except DirectorProjectConflictError as error:
        raise director_content_conflict_http(error) from error
    except DirectorPayloadError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return public_director_project(updated)


@app.delete(
    "/api/director/projects/{project_id}",
    status_code=204,
    tags=["导演台"],
    summary="删除导演工程",
)
def delete_director_project(
    project_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> Response:
    director_project_or_404(app.state.store, project_id, user)
    try:
        app.state.store.delete_director_project(project_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="工程不存在") from error
    app.state.auth_store.audit(
        "delete_director_project", "director", actor_user_id=user["id"], target_id=project_id,
        ip_address=client_ip(request),
    )
    return Response(status_code=204)


@app.get(
    "/api/director/library-assets",
    response_model=list[DirectorLibraryAssetResponse],
    tags=["导演台"],
    summary="列出当前用户的人物/场景/道具资产",
)
def list_director_library_assets(
    user: Annotated[dict, Depends(current_user)],
    kind: str | None = None,
) -> list[dict]:
    filter_kind = None
    if kind:
        try:
            filter_kind = normalize_library_kind(kind)
        except DirectorLibraryError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    return [
        public_library_asset(item)
        for item in app.state.store.list_director_library_assets(user["id"], kind=filter_kind)
    ]


@app.post(
    "/api/director/library-assets",
    response_model=DirectorLibraryAssetResponse,
    tags=["导演台"],
    summary="新建员工级资产",
)
def create_director_library_asset(
    payload: DirectorLibraryAssetCreateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    try:
        fields = normalize_library_asset_fields(payload.model_dump())
    except DirectorLibraryError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    created = app.state.store.create_director_library_asset(
        user["id"],
        kind=fields["kind"],
        name=fields["name"],
        description=fields.get("description") or "",
        prompt_text=fields.get("prompt_text") or "",
        gender=fields.get("gender") or "",
        image_url=fields.get("image_url"),
        image_job_id=fields.get("image_job_id"),
    )
    app.state.auth_store.audit(
        "create_director_library_asset", "director", actor_user_id=user["id"], target_id=created["id"],
        detail=created["kind"], ip_address=client_ip(request),
    )
    return public_library_asset(created)


@app.put(
    "/api/director/library-assets/{asset_id}",
    response_model=DirectorLibraryAssetResponse,
    tags=["导演台"],
    summary="更新员工级资产",
)
def update_director_library_asset(
    asset_id: str,
    payload: DirectorLibraryAssetUpdateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    director_library_asset_or_404(app.state.store, asset_id, user)
    raw = payload.model_dump(exclude_unset=True)
    try:
        fields = normalize_library_asset_fields(raw, partial=True) if raw else {}
    except DirectorLibraryError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    updated = app.state.store.update_director_library_asset(
        asset_id,
        kind=fields.get("kind"),
        name=fields.get("name"),
        description=fields.get("description"),
        prompt_text=fields.get("prompt_text"),
        gender=fields.get("gender"),
        image_url=fields.get("image_url"),
        image_job_id=fields.get("image_job_id"),
        update_image_url="image_url" in fields,
        update_image_job_id="image_job_id" in fields,
    )
    app.state.auth_store.audit(
        "update_director_library_asset", "director", actor_user_id=user["id"], target_id=asset_id,
        ip_address=client_ip(request),
    )
    return public_library_asset(updated)


@app.delete(
    "/api/director/library-assets/{asset_id}",
    status_code=204,
    tags=["导演台"],
    summary="删除员工级资产",
)
def delete_director_library_asset(
    asset_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> Response:
    current = director_library_asset_or_404(app.state.store, asset_id, user)
    app.state.store.delete_director_library_asset(asset_id)
    delete_library_asset_files(str(current.get("owner_user_id") or user["id"]), asset_id)
    app.state.auth_store.audit(
        "delete_director_library_asset", "director", actor_user_id=user["id"], target_id=asset_id,
        ip_address=client_ip(request),
    )
    return Response(status_code=204)


@app.post(
    "/api/director/library-assets/{asset_id}/image",
    response_model=DirectorLibraryAssetResponse,
    tags=["导演台"],
    summary="上传资产参考图",
)
async def upload_director_library_asset_image(
    asset_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
    file: Annotated[UploadFile, File(description="人物/场景/道具参考图")],
) -> dict:
    current = director_library_asset_or_404(app.state.store, asset_id, user)
    if file.content_type and not file.content_type.startswith("image/"):
        raise HTTPException(status_code=422, detail="资产图必须为图片")
    suffix = Path(file.filename or "image.png").suffix or ".png"
    staging = settings.staging_dir / f"director-library-{secrets.token_urlsafe(6)}{suffix}"
    staging.parent.mkdir(parents=True, exist_ok=True)
    await save_upload(file, staging)
    try:
        dest = save_library_asset_image(
            owner_user_id=str(current.get("owner_user_id") or user["id"]),
            asset_id=asset_id,
            source=staging,
        )
    finally:
        staging.unlink(missing_ok=True)
    updated = app.state.store.update_director_library_asset(
        asset_id,
        image_url=library_image_url(asset_id),
        image_path=str(dest),
        update_image_url=True,
        update_image_path=True,
    )
    app.state.auth_store.audit(
        "upload_director_library_image", "director", actor_user_id=user["id"], target_id=asset_id,
        ip_address=client_ip(request),
    )
    return public_library_asset(updated)


@app.get(
    "/api/director/library-assets/{asset_id}/image",
    tags=["导演台"],
    summary="读取资产参考图",
)
def download_director_library_asset_image(
    asset_id: str,
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    current = director_library_asset_or_404(app.state.store, asset_id, user)
    path = find_library_asset_file(
        str(current.get("owner_user_id") or user["id"]),
        asset_id,
        current.get("image_path") if isinstance(current.get("image_path"), str) else None,
    )
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="资产图不存在")
    media = "image/png"
    if path.suffix.lower() in {".jpg", ".jpeg"}:
        media = "image/jpeg"
    elif path.suffix.lower() == ".webp":
        media = "image/webp"
    elif path.suffix.lower() == ".gif":
        media = "image/gif"
    return FileResponse(path, media_type=media)



async def _enqueue_job_ids(job_ids: list[str]) -> None:
    for job_id in job_ids:
        await app.state.worker.enqueue(job_id)


def _format_sse_event(event: dict) -> str:
    name = str(event.get("event") or "message")
    seq = int(event.get("seq") or 0)
    payload = json.dumps(event.get("data") or {}, ensure_ascii=False)
    return f"id: {seq}\nevent: {name}\ndata: {payload}\n\n"


@app.get(
    "/api/director/operations/{operation_id}/events",
    tags=["导演台"],
    summary="订阅导演操作事件流（SSE）",
    description=(
        "以 `text/event-stream` 推送导演长操作的过程事件：`status`（状态/进度）、"
        "`agent`（Agent 状态变化）、`script_delta`（剧本字段流式增量，field 为 title/summary/fullStory）、"
        "以及终态 `done`/`cancelled`/`error`。连接即重放 `since` 之后的缓冲事件，收到终态事件后服务端关闭流；"
        "事件仅在内存中短期缓冲，重连过旧或服务重启后请回退到轮询接口。"
    ),
)
async def stream_director_operation_events(
    operation_id: str,
    request: Request,
    user: Annotated[dict, Depends(current_user)],
    since: Annotated[int, Query(description="只重放 seq 大于该值的缓冲事件；0 表示从头重放缓冲区")] = 0,
) -> StreamingResponse:
    director_operation_or_404(app.state.store, operation_id, user)
    bus = app.state.director_operations.events

    async def event_stream():
        queue, replay = bus.subscribe(operation_id, since=max(0, since))
        last_seq = max(0, since)
        try:
            for event in replay:
                last_seq = max(last_seq, int(event.get("seq") or 0))
                yield _format_sse_event(event)
                if event.get("terminal"):
                    return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    try:
                        current = app.state.store.get_director_operation(operation_id)
                    except KeyError:
                        current = {"status": "failed", "error": "导演操作不存在"}
                    if current.get("status") in TERMINAL_OPERATION_STATUSES:
                        yield _format_sse_event(
                            terminal_event_for_status(
                                str(current["status"]),
                                result=current.get("result"),
                                message=current.get("error"),
                            )
                        )
                        return
                    yield ": keep-alive\n\n"
                    continue
                if item is None:
                    return
                seq = int(item.get("seq") or 0)
                if seq <= last_seq:
                    continue
                last_seq = seq
                yield _format_sse_event(item)
                if item.get("terminal"):
                    return
        finally:
            bus.unsubscribe(operation_id, queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ---------------------------------------------------------------------------
# 复刻台（shot_replication）：参考片上传 / 拉片产物服务 / 拉片与转绘操作
# ---------------------------------------------------------------------------


def replication_project_or_404(store: JobStore, project_id: str, user: dict) -> dict:
    record = director_project_or_404(store, project_id, user)
    if payload_kind(record.get("payload")) != PAYLOAD_KIND_REPLICATION:
        raise HTTPException(status_code=422, detail="只有复刻工程可以使用该接口")
    return record


@app.post(
    "/api/director/replications/{project_id}/source-video",
    response_model=DirectorProjectResponse,
    tags=["复刻台"],
    summary="上传复刻参考片",
)
async def upload_replication_source_video(
    project_id: str,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
    file: Annotated[UploadFile, File(description="参考片视频文件（mp4/mov/webm，≤2GB）")],
    expected_content_revision: Annotated[
        int | None,
        Form(ge=1, description="客户端最后读取的创作内容版本；不匹配时返回 409。"),
    ] = None,
) -> dict:
    replication_project_or_404(app.state.store, project_id, user)
    suffix = validate_source_video(file.filename or "", file.size)
    staging = settings.staging_dir / f"replication-source-{secrets.token_urlsafe(6)}{suffix}"
    staging.parent.mkdir(parents=True, exist_ok=True)
    await save_upload(file, staging)
    try:
        try:
            probe = probe_source_video(staging)
        except VideoAnalysisError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        saved_path, public_url = save_replication_source(
            user["id"], project_id, source=staging, original_name=file.filename or "reference.mp4",
        )
        try:
            saved = app.state.store.mutate_director_project_payload(
                project_id,
                lambda latest: _bind_replication_source(
                    normalize_replication_payload(latest),
                    path=str(saved_path), url=public_url, name=file.filename or saved_path.name,
                    probe=probe,
                ),
                content_update=True,
                expected_content_revision=expected_content_revision,
            )
        except DirectorProjectConflictError as error:
            raise director_content_conflict_http(error) from error
    finally:
        staging.unlink(missing_ok=True)
    app.state.auth_store.audit(
        "upload_replication_source", "director", actor_user_id=user["id"], target_id=project_id,
        detail=saved_path.name, ip_address=client_ip(request),
    )
    return public_director_project(saved)


def _bind_replication_source(payload: dict, *, path: str, url: str, name: str, probe) -> dict:
    payload["sourceVideo"] = {
        "path": path,
        "url": url,
        "name": name,
        "width": probe.width,
        "height": probe.height,
        "fps": round(probe.fps, 3),
        "durationSec": round(probe.duration, 3),
    }
    analysis = payload.get("analysis") or {}
    analysis.update({"status": "idle", "depthStatus": "idle", "error": None,
                     "depthPath": None, "depthUrl": None})
    payload["shots"] = []
    payload["subjects"] = []
    return payload


@app.get(
    "/api/director/replications/{project_id}/source",
    tags=["复刻台"],
    summary="读取复刻参考片",
)
def download_replication_source(
    project_id: str,
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    replication_project_or_404(app.state.store, project_id, user)
    path = find_replication_source_file(user["id"], project_id)
    if path is None:
        raise HTTPException(status_code=404, detail="尚未上传参考片")
    return FileResponse(path, media_type="video/mp4", filename=path.name)


@app.get(
    "/api/director/replications/{project_id}/depth",
    tags=["复刻台"],
    summary="读取全片深度视频",
)
def download_replication_depth(
    project_id: str,
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    replication_project_or_404(app.state.store, project_id, user)
    path = find_replication_depth_file(user["id"], project_id)
    if path is None:
        raise HTTPException(status_code=404, detail="深度视频尚未生成")
    return FileResponse(path, media_type="video/mp4", filename=path.name)


@app.get(
    "/api/director/replications/{project_id}/shots/{shot_id}/{slot}",
    tags=["复刻台"],
    summary="读取分镜拉片产物（segment/depth/key0/key1）",
)
def download_replication_shot_artifact(
    project_id: str,
    shot_id: str,
    slot: str,
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    replication_project_or_404(app.state.store, project_id, user)
    path = find_replication_artifact_file(
        owner_user_id=user["id"], project_id=project_id, shot_id=shot_id, slot=slot,
    )
    if path is None:
        raise HTTPException(status_code=404, detail="拉片产物不存在")
    media_type = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "video/mp4"
    return FileResponse(path, media_type=media_type, filename=path.name)


@app.post(
    "/api/director/replications/{project_id}/operations",
    response_model=DirectorOperationResponse,
    status_code=202,
    tags=["复刻台"],
    summary="创建复刻台长操作（analyze_reference_video / replicate_shots）",
)
async def create_replication_operation(
    project_id: str,
    payload: DirectorOperationCreateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    replication_project_or_404(app.state.store, project_id, user)
    if payload.kind not in {"analyze_reference_video", "replicate_shots"}:
        raise HTTPException(status_code=422, detail="复刻台仅支持拉片分析与批量转绘操作")
    if payload.kind == "analyze_reference_video":
        source = find_replication_source_file(user["id"], project_id)
        if source is None:
            raise HTTPException(status_code=422, detail="请先上传参考片")
    body = payload.model_dump(exclude_none=True)
    try:
        operation = app.state.store.create_director_operation(
            project_id=project_id,
            owner_user_id=user["id"],
            kind=payload.kind,
            request=body,
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    app.state.director_operations.start(operation["id"])
    app.state.auth_store.audit(
        "create_replication_operation", "director", actor_user_id=user["id"], target_id=project_id,
        detail=f"{payload.kind}:{operation['id']}", ip_address=client_ip(request),
    )
    return public_director_operation(operation)



def _image_media_type(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed and guessed.startswith("image/"):
        return guessed
    try:
        header = path.read_bytes()[:16]
    except OSError:
        return "image/png"
    signatures = (
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"GIF87a", "image/gif"),
        (b"GIF89a", "image/gif"),
        (b"BM", "image/bmp"),
    )
    for signature, media in signatures:
        if header.startswith(signature):
            return media
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"



@app.post(
    "/api/director/batches",
    response_model=DirectorProjectResponse,
    status_code=201,
    tags=["导演台"],
    summary="短视频批量：主题裂变并排队 H3 文生",
)
async def create_director_batch(
    payload: DirectorBatchCreateRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    available, reason = app.state.llm_provider.availability()
    if not available:
        raise HTTPException(status_code=503, detail=reason or "大模型服务暂未启用或不可用")
    art_style = None
    if payload.art_style_id:
        found = find_art_style(payload.art_style_id)
        if found is None:
            raise HTTPException(status_code=422, detail="画风必须选自目录")
        art_style = art_style_ref_for_recipe(found)
    batch_project: dict | None = None
    if payload.project_id:
        batch_project = director_project_or_404(app.state.store, payload.project_id, user)
        if payload_kind(batch_project.get("payload")) != PAYLOAD_KIND_BATCH:
            raise HTTPException(status_code=422, detail="只有批量短视频工程可以重新裂变，请新建批量工程")
    try:
        scripts = await asyncio.to_thread(
            app.state.llm_provider.fission_batch_scripts,
            theme=payload.theme.strip(),
            count=payload.count,
            duration_sec=payload.duration_sec,
            aspect_ratio=payload.aspect_ratio,
            art_style=art_style,
        )
    except LlmError as error:
        raise_as_llm_http(error)
    batch = empty_batch_payload(
        theme=payload.theme.strip(),
        count=payload.count,
        aspect_ratio=payload.aspect_ratio,
        duration_sec=payload.duration_sec,
        video_workflow_family=payload.video_workflow_family,
    )
    batch["artStyle"] = art_style
    batch["items"] = [
        {
            "title": item["title"],
            "description": item.get("description") or item["title"],
            "script": item["script"],
            "status": "idle",
        }
        for item in scripts
    ]
    title = (payload.title or payload.theme.strip()[:24] or "批量短视频").strip()
    if batch_project is not None:
        saved = app.state.store.update_director_project(
            batch_project["id"],
            title=title,
            summary=payload.theme.strip(),
            source_script=payload.theme.strip(),
            payload=batch,
        )
    else:
        saved = app.state.store.create_director_project(
            user["id"],
            title,
            summary=payload.theme.strip(),
            source_script=payload.theme.strip(),
            payload=batch,
        )
    try:
        updated_payload, job_ids = render_batch_items(
            app.state.store,
            owner_user_id=user["id"],
            payload=saved["payload"],
            billing=_credit_billing_callback(user),
        )
    except CreditInsufficientError as error:
        raise HTTPException(status_code=402, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    saved = app.state.store.update_director_project(saved["id"], payload=updated_payload)
    await _enqueue_job_ids(job_ids)
    app.state.auth_store.audit(
        "create_director_batch", "director", actor_user_id=user["id"], target_id=saved["id"],
        detail=f"count={payload.count}", ip_address=client_ip(request),
    )
    return public_director_project(saved)


@app.post(
    "/api/director/batches/{project_id}/render",
    response_model=DirectorProjectResponse,
    tags=["导演台"],
    summary="短视频批量：重提交指定条目",
)
async def render_director_batch_items(
    project_id: str,
    payload: DirectorRenderBatchRequest,
    request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    record = director_project_or_404(app.state.store, project_id, user)
    if payload_kind(record.get("payload")) != PAYLOAD_KIND_BATCH:
        raise HTTPException(status_code=422, detail="只有批量工程可以按条重提交")
    try:
        updated_payload, job_ids = render_batch_items(
            app.state.store,
            owner_user_id=user["id"],
            payload=record["payload"],
            item_ids=payload.item_ids,
            billing=_credit_billing_callback(user),
        )
    except CreditInsufficientError as error:
        raise HTTPException(status_code=402, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if not job_ids:
        raise HTTPException(status_code=409, detail="没有可重提交的条目")
    saved = app.state.store.update_director_project(record["id"], payload=updated_payload)
    await _enqueue_job_ids(job_ids)
    app.state.auth_store.audit(
        "render_director_batch", "director", actor_user_id=user["id"], target_id=project_id,
        detail=f"jobs={len(job_ids)}", ip_address=client_ip(request),
    )
    return public_director_project(saved)


def _validate_reference_upload(definition, index: int, upload: UploadFile, count: int | None = None) -> None:
    content_type = (upload.content_type or "").split(";")[0].strip().lower()
    if definition is not None and (definition.reference_audio_limit or definition.reference_video_limit):
        # 按类型分槽：同一 references 列表里可同时出现图片/音频/视频，按文件本身校验。
        kind = reference_media_kind(upload)
        extension = Path(upload.filename or "").suffix.lower()
        if kind == "audio":
            if extension not in AUDIO_REFERENCE_SUFFIXES or (
                content_type and not (
                    content_type.startswith("audio/") or content_type == "application/octet-stream"
                )
            ):
                raise HTTPException(
                    status_code=422,
                    detail=f"{definition.name}的第 {index} 项参考音频仅支持 MP3 / WAV / M4A / AAC / FLAC / OGG 文件",
                )
        elif kind == "video":
            if extension != ".mp4" or (
                content_type and content_type not in {"video/mp4", "application/octet-stream"}
            ):
                raise HTTPException(
                    status_code=422,
                    detail=f"{definition.name}的参考视频仅支持 MP4 文件（第 {index} 项不符合）",
                )
        elif content_type and not content_type.startswith("image/"):
            raise HTTPException(status_code=422, detail=f"{definition.name}的第 {index} 项素材必须是图片")
        return
    kind = definition.reference_kind(index, count) if definition is not None else "image"
    if kind == "audio":
        if content_type and not (content_type.startswith("audio/") or content_type == "application/octet-stream"):
            raise HTTPException(status_code=422, detail="数字人口播的第 2 项素材必须是音频文件")
    elif kind == "media":
        # 音频或视频均可（人声/伴奏分离的 LoadAudio 会自动抽取视频音轨）。
        extension = Path(upload.filename or "").suffix.lower()
        type_ok = (
            not content_type
            or content_type.startswith("audio/")
            or content_type.startswith("video/")
            or content_type == "application/octet-stream"
        )
        extension_ok = extension in {
            ".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma",
            ".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi",
        }
        if not (type_ok and extension_ok):
            raise HTTPException(
                status_code=422,
                detail=f"{definition.name}的第 {index} 项素材必须是音频（MP3 / WAV / FLAC / M4A）或视频（MP4 / MOV / WebM）文件",
            )
    elif kind == "video":
        extension = Path(upload.filename or "").suffix.lower()
        if extension not in {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"} or (
            content_type and not (content_type.startswith("video/") or content_type == "application/octet-stream")
        ):
            if definition is not None and getattr(definition, "reference_slots", ()):
                raise HTTPException(status_code=422, detail=f"{definition.name}的第 {index} 项素材必须是视频文件（MP4 / MOV / WebM）")
            raise HTTPException(status_code=422, detail="动作迁移的第 2 项素材必须是动作参考视频（MP4 / MOV / WebM）")
    elif content_type and not content_type.startswith("image/"):
        detail = f"{definition.name}的第 {index} 项素材必须是角色形象图" if definition is not None and definition.accepts_video_reference else "参考素材必须为图片"
        raise HTTPException(status_code=422, detail=detail)


async def _validate_saved_references(definition, paths: list[str], options: dict, upload_dir: Path) -> None:
    if definition.reference_audio_limit or definition.reference_video_limit:
        # 按类型分槽：音频逐段限长，视频限总时长（上游按输入视频秒数计费）。
        runner = SystemFfmpegRunner()
        total_video_seconds = 0.0
        for path in paths:
            kind = reference_media_kind(path)
            if kind == "image":
                continue
            seconds = await asyncio.to_thread(runner.probe_duration, Path(path))
            if seconds <= 0:
                shutil.rmtree(upload_dir, ignore_errors=True)
                raise HTTPException(
                    status_code=422,
                    detail=f"无法读取参考{'音频' if kind == 'audio' else '视频'}时长，请使用标准{'MP3 / WAV' if kind == 'audio' else 'MP4'}文件。",
                )
            if kind == "audio" and seconds > GRS_WAN_MAX_AUDIO_SECONDS + 0.2:
                shutil.rmtree(upload_dir, ignore_errors=True)
                raise HTTPException(
                    status_code=422,
                    detail=(
                        f"参考音频 {Path(path).name} 为 {seconds:.1f} 秒，"
                        f"超过单段 {GRS_WAN_MAX_AUDIO_SECONDS} 秒上限，请裁剪后重试。"
                    ),
                )
            if kind == "video":
                total_video_seconds += seconds
        if total_video_seconds > GRS_WAN_MAX_VIDEO_SECONDS + 0.2:
            shutil.rmtree(upload_dir, ignore_errors=True)
            raise HTTPException(
                status_code=422,
                detail=(
                    f"参考视频合计 {total_video_seconds:.1f} 秒，超过 {GRS_WAN_MAX_VIDEO_SECONDS} 秒上限，"
                    "请裁剪后重试。"
                ),
            )
        if total_video_seconds > 0:
            # 上游按「生成秒数 + 输入视频秒数」计费；预扣与重试都读这个值。
            options["input_video_seconds"] = round(total_video_seconds, 3)
        return
    if definition.id == JobMode.KEEP_FACE_RESTORE.value:
        try:
            options.update(await asyncio.to_thread(validate_face_restore_sources, paths, options["duration"]))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return
    if definition.id == JobMode.MINIMAX_H3_VIDEO_EDIT.value:
        from .h3_video_edit_workflow import validate_video_edit_source, video_edit_dimensions

        try:
            source = await asyncio.to_thread(validate_video_edit_source, Path(paths[0]), options.get("duration") or "5s")
            options["width"], options["height"] = video_edit_dimensions(source.width, source.height)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return
    if is_depth_workflow(definition.id):
        # 深度捕捉 references[0] 是原片视频；画布由分发层探测，这里只校验时长。
        from .h3_depth_workflow import validate_depth_source

        try:
            validate_depth_source(Path(paths[0]), options.get("duration") or "5s")
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return
    if is_lip_sync_workflow(definition.id):
        options["width"], options["height"] = await asyncio.to_thread(
            _probe_lipsync_source_canvas, Path(paths[0]), upload_dir,
        )
        options["scene_duration_seconds"] = await asyncio.to_thread(_probe_avatar_scene_duration, paths[1], upload_dir)
        return
    if definition.accepts_video_reference:
        try:
            from PIL import Image

            with Image.open(paths[0]) as image:
                image.verify()
        except Exception as error:
            raise HTTPException(status_code=422, detail="角色形象图无法读取，请上传有效的 PNG / JPEG / WebP 图片。") from error
        try:
            if definition.id == JobMode.SCAIL2_REPLACEMENT.value:
                options.update(await asyncio.to_thread(resolve_scail_video_options, Path(paths[1]), options["duration"]))
                options["width"], options["height"] = await asyncio.to_thread(probe_scail_canvas, Path(paths[1]))
            elif is_motion_ref_video_workflow(definition.id):
                # 多人版约定动作参考视频在 references 末位。
                await asyncio.to_thread(validate_motion_video, Path(paths[-1]), options["duration"])
            else:
                await asyncio.to_thread(validate_motion_video, Path(paths[1]), options["duration"])
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    if definition.accepts_audio_reference:
        options["scene_duration_seconds"] = await asyncio.to_thread(_probe_avatar_scene_duration, paths[1], upload_dir)


def _probe_lipsync_source_canvas(path: Path, upload_dir: Path) -> tuple[int, int]:
    """探测口型同步源视频尺寸并换算 32 对齐画布；时长需在官方 2-15 秒参考视频政策内。"""
    seconds = SystemFfmpegRunner().probe_duration(path)
    if seconds < LIPSYNC_SOURCE_MIN_SECONDS:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(
            status_code=422,
            detail=f"原视频仅 {seconds:.1f} 秒，口型同步要求至少 {LIPSYNC_SOURCE_MIN_SECONDS:.0f} 秒。",
        )
    if seconds > LIPSYNC_SOURCE_MAX_SECONDS:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(
            status_code=422,
            detail=f"原视频 {seconds:.1f} 秒超出 {LIPSYNC_SOURCE_MAX_SECONDS:.0f} 秒上限，请先裁剪视频。",
        )
    try:
        completed = subprocess.run(
            [
                SystemFfmpegRunner().require()[1], "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json", str(path),
            ],
            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
        )
        stream = (json.loads(completed.stdout or "{}").get("streams") or [{}])[0]
        width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
    except Exception:
        width = height = 0
    if width <= 0 or height <= 0:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail="无法读取原视频尺寸，请使用标准 MP4 / MOV / WebM 文件。")
    max_area = 1344 * 768
    aligned_w, aligned_h = max(256, round(width / 32) * 32), max(256, round(height / 32) * 32)
    if aligned_w * aligned_h > max_area:
        scale = math.sqrt(max_area / (aligned_w * aligned_h))
        aligned_w = max(256, round(aligned_w * scale / 32) * 32)
        aligned_h = max(256, round(aligned_h * scale / 32) * 32)
    return aligned_w, aligned_h


def _probe_avatar_scene_duration(path: str, upload_dir: Path) -> float:
    """探测口播音频时长并按单渲染窗口上限收敛；失败时清理任务目录并拒绝任务。"""
    seconds = 0.0
    try:
        seconds = SystemFfmpegRunner().probe_duration(Path(path))
    except Exception:
        seconds = 0.0
    if seconds <= 0 and str(path).lower().endswith(".wav"):
        try:
            with wave.open(str(path), "rb") as handle:
                seconds = handle.getnframes() / float(handle.getframerate() or 1)
        except Exception:
            seconds = 0.0
    if seconds <= 0:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail="无法读取口播音频时长，请使用标准 WAV 或 MP3 文件。")
    if seconds > AVATAR_MAX_SCENE_SECONDS + 0.2:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(
            status_code=422,
            detail=(
                f"口播音频 {seconds:.1f} 秒超出当前约 {AVATAR_MAX_SCENE_SECONDS:.0f} 秒的单次生成上限，"
                "请裁剪音频后重试；长音频分窗生成将在后续版本支持。"
            ),
        )
    return round(min(seconds, AVATAR_MAX_SCENE_SECONDS), 2)


@app.post(
    "/api/jobs",
    status_code=202,
    response_model=JobResponse,
    tags=["任务"],
    summary="创建生成任务",
    description="请求成功只表示任务已入队。返回体是入队后的当前任务快照：worker 尚未领取时为 queued，若已开始准备或已提交 ComfyUI 则为 running。轮询 `GET /api/jobs/{job_id}` 直到任务进入终态。",
)
async def create_job(
    user: Annotated[dict, Depends(mutating_user)],
    mode: Annotated[str, Form(description="生成模式；具体能力由 GET /api/modes 返回。")],
    prompt: Annotated[str, Form(description="创作提示词；支持默认提示词的工作流可留空。")]= "",
    negative_prompt: Annotated[str, Form(description="仅 image 模式生效。")]= "",
    image_size: Annotated[str | None, Form(description="仅 image 模式必填，值来自 image_sizes。")]= None,
    options: Annotated[str | None, Form(description="工作流参数 JSON；字段、默认值与约束见 GET /api/modes/{mode}。")]= None,
    title: Annotated[str | None, Form(description="任务标题。")]= None,
    display_prompt: Annotated[str | None, Form(description="中文展示提示词；省略时界面显示 prompt。")]= None,
    source_job_id: Annotated[str | None, Form(description="来源任务 ID；人脸修复支持视频来源，其他视频生成支持图片来源。")]= None,
    source_generation_item_id: Annotated[str | None, Form(description="来源生成项 ID。")]= None,
    source_output_index: Annotated[int | None, Form(description="来源输出序号。")]= None,
    origin: Annotated[str | None, Form(description="任务来源界面；画布等创作面提交时标记，缺省 studio。")]= None,
    references: list[UploadFile] = File(default=[], description="参考素材文件；类型、数量与顺序见工作流定义。"),
) -> dict:
    return await submit_generation(
        user=user, mode=mode, prompt=prompt, negative_prompt=negative_prompt, image_size=image_size,
        options=options, title=title, display_prompt=display_prompt, source_job_id=source_job_id,
        source_generation_item_id=source_generation_item_id, source_output_index=source_output_index,
        origin=origin,
        references=references,
    )


async def _prepare_uploaded_upscale(mode: str, generation_options: dict, source_path: str) -> None:
    """给「AI 工具 → 视频超分」上传的原片补齐宽高/帧数，并在入队前做能力与显存预检。"""
    relay = is_relayvsr_upscale_workflow(mode)
    seedvr2 = is_seedvr2_upscale_workflow(mode)
    try:
        probe = await asyncio.to_thread(probe_source_video, Path(source_path))
    except Exception as error:
        raise HTTPException(status_code=422, detail=f"无法读取原片信息：{error}") from error
    fps = float(getattr(probe, "fps", 0) or 0) or 24.0
    frames = int(round(float(getattr(probe, "duration", 0) or 0) * fps)) or 1
    width, height = int(probe.width), int(probe.height)
    generation_options.update({"width": width, "height": height, "frames": frames})

    comfy = getattr(app.state.worker, "comfy", None)
    if relay or not seedvr2:
        if comfy is not None and hasattr(comfy, "reject_relay_vsr_memory"):
            reason = (
                comfy.reject_relay_vsr_memory(mode, generation_options)
                if relay else comfy.reject_vsr_memory(mode, generation_options)
            )
        else:
            stats = comfy.system_stats() if comfy is not None and hasattr(comfy, "system_stats") else None
            reason = (
                relay_vsr_memory_rejection(
                    width, height, frames,
                    vram_total=comfy_vram_total_bytes(stats),
                    device_name=comfy_vram_device_name(stats),
                )
                if relay else vsr_memory_rejection(width, height, frames)
            )
        if reason:
            raise HTTPException(status_code=422, detail=reason)

    check = (
        getattr(comfy, "require_relay_vsr", None) if relay
        else getattr(comfy, "require_seedvr2", None) if seedvr2
        else getattr(comfy, "require_rtx_vsr_node", None)
    )
    if callable(check):
        try:
            await asyncio.to_thread(check)
        except Exception as error:
            raise HTTPException(status_code=422, detail=str(error)) from error


async def submit_generation(
    *, user: dict, mode: str, prompt: str, negative_prompt: str = "", image_size: str | None = None,
    options: str | None = None, title: str | None = None, display_prompt: str | None = None,
    source_job_id: str | None = None,
    source_generation_item_id: str | None = None, source_output_index: int | None = None,
    origin: str | None = None,
    references: list[UploadFile] | None = None, job_id: str | None = None,
) -> dict:
    """Shared creation path for browser forms and authenticated MCP tools."""
    references = references or []
    if origin and origin.strip() not in JOB_ORIGINS:
        raise HTTPException(status_code=422, detail="未知任务来源")
    try:
        definition = workflow_for(mode)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="工作流不存在") from error
    # 企业模型访问策略：企业成员只能提交企业开放的工作流（浏览器/MCP/导演台共用入口）。
    ensure_mode_allowed(app.state.store, user["id"], mode)
    prompt = prompt.strip() or definition.default_prompt or ""
    if not prompt:
        raise HTTPException(status_code=422, detail="请填写创作提示词")
    if is_upscale_workflow(mode):
        # 超分必须有原片：要么对已成功的成片调用 /api/jobs/{id}/upscale，
        # 要么在「AI 工具 → 视频超分」上传一条原片（工作流只接受 1 条参考视频）。
        if len(references) != 1:
            raise HTTPException(
                status_code=422,
                detail="超分需要上传 1 条原片视频，或对已成功的成片调用超分接口",
            )
    if mode == JobMode.KEEP_FACE_RESTORE.value:
        check = getattr(getattr(app.state.worker, "comfy", None), "require_keep_face_restore", None)
        if callable(check):
            try:
                await asyncio.to_thread(check)
            except Exception as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
    try:
        raw_options = json.loads(options) if options is not None else {}
        if not isinstance(raw_options, dict):
            raise ValueError("生成参数必须为对象。")
        validate_references(mode, references)
        generation_options = normalize_options(mode, raw_options)
        validate_option_relationships(mode, generation_options, len(references))
    except (ValueError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    if is_composite_image_workflow(mode):
        # 复合图片工作流的生图模型不在任务表单里：跟随管理员启用的目录默认模型，
        # 避免注册表内置默认值被停用后任务必然失败。
        generation_options["provider_model"] = app.state.grs_provider.resolve_composite_model(
            generation_options.get("provider_model"),
        )

    if is_grs_image_workflow(mode):
        available, reason = app.state.grs_provider.availability(mode)
        if not available:
            raise HTTPException(status_code=409, detail=reason or "图片服务能力不可用")
    if is_openai_image_workflow(mode):
        available, reason = app.state.openai_image_provider.availability(mode)
        if not available:
            raise HTTPException(status_code=409, detail=reason or "OpenAI 生图能力不可用")

    byok_video = None
    if is_cloud_video_workflow(mode):
        from .enterprise_byok import default_service as byok_default_service

        byok_service = byok_default_service()
        byok_video = byok_service.active_for_user(user["id"], "video") if byok_service else None
        available, reason = _cloud_provider_availability(
            definition.cloud_provider, definition.id,
            api_key=byok_video.get("api_key") if byok_video else None,
        )
        if not available:
            raise HTTPException(status_code=409, detail=reason or "云端视频服务不可用")

    source: dict | None = None
    if source_job_id:
        if definition.media_type != "video":
            raise HTTPException(status_code=422, detail="只有视频任务可以记录图片转视频来源")
        source_job = job_or_404(app.state.store, source_job_id, user)
        source_item = next((
            item for round_data in source_job.get("rounds", []) for item in round_data.get("generation_items", [])
            if item["id"] == source_generation_item_id
        ), None)
        if source_item is None or source_output_index is None or not 0 <= source_output_index < len(source_item["outputs"]):
            raise HTTPException(status_code=422, detail="人脸修复来源视频不存在" if mode == JobMode.KEEP_FACE_RESTORE.value else "图片转视频来源不存在")
        expected_kind = "video" if mode == JobMode.KEEP_FACE_RESTORE.value else "image"
        if source_item["outputs"][source_output_index].get("kind") != expected_kind:
            raise HTTPException(status_code=422, detail="人脸修复来源必须是视频" if expected_kind == "video" else "图片转视频来源必须是图片")
        source = {"job_id": source_job_id, "generation_item_id": source_generation_item_id, "output_index": source_output_index}

    job_id = job_id or secrets.token_urlsafe(9).replace("-", "").replace("_", "")
    upload_dir = settings.uploads_dir / user["id"] / job_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    references_paths: list[str] = []
    try:
        for index, upload in enumerate(references, start=1):
            _validate_reference_upload(definition, index, upload, len(references))
            destination = upload_dir / f"{index}_{safe_name(upload.filename or 'upload.png')}"
            await save_upload(upload, destination, max_bytes=KEEP_MAX_UPLOAD_BYTES if definition is not None and definition.id == JobMode.KEEP_FACE_RESTORE.value else MAX_UPLOAD_BYTES)
            references_paths.append(str(destination))
        await _validate_saved_references(definition, references_paths, generation_options, upload_dir)
        if is_upscale_workflow(mode):
            await _prepare_uploaded_upscale(mode, generation_options, references_paths[0])
    except HTTPException:
        # Never leave partially-saved references behind when a later file
        # fails validation or exceeds the size limit.
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise

    store: JobStore = app.state.store
    normalized_display_prompt = display_prompt.strip() if display_prompt and display_prompt.strip() != prompt else None
    credits = getattr(app.state, "credits", None)
    try:
        quote = None if byok_video else (
            credits.quote_job(user, mode, generation_options, reference_counts=[len(references_paths)]) if credits is not None else None
        )
        await asyncio.to_thread(
            store.create,
            job_id,
            mode,
            prompt,
            negative_prompt.strip() if definition.accepts_negative_prompt else "",
            image_size if definition.accepts_image_size else None,
            references_paths,
            generation_options,
            submitted_options=raw_options if options is not None else None,
            owner_user_id=user["id"],
            title=title.strip() if title else None,
            source=source,
            display_prompt=normalized_display_prompt,
            credit_quote=quote,
            origin=origin,
            billing_channel="byok" if byok_video else None,
            billing_enterprise_id=str(byok_video.get("enterprise_id")) if byok_video else None,
        )
    except CreditInsufficientError as error:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=402, detail=str(error)) from error
    except CreditPriceConflictError as error:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=409, detail=str(error)) from error
    await app.state.worker.enqueue(job_id)
    return public_job(await asyncio.to_thread(store.get, job_id))


@app.post(
    "/api/jobs/{job_id}/rounds", status_code=202, response_model=JobResponse,
    tags=["任务"], summary="为同媒介任务创建下一轮",
)
async def create_job_round(
    job_id: str,
    user: Annotated[dict, Depends(mutating_user)],
    prompt: Annotated[str, Form()] = "",
    negative_prompt: Annotated[str, Form()] = "",
    image_size: Annotated[str | None, Form()] = None,
    options: Annotated[str | None, Form()] = None,
    display_prompt: Annotated[str | None, Form()] = None,
    references: list[UploadFile] = File(default=[]),
) -> dict:
    existing = job_or_404(app.state.store, job_id, user, include_references=True)
    if existing.get("legacy_read_only"):
        raise HTTPException(status_code=409, detail="旧版图片结果仅支持查看，不能再次生成")
    mode = existing["mode"]
    owner_user_id = existing.get("owner_user_id") or user["id"]
    ensure_mode_allowed(app.state.store, owner_user_id, mode)
    try:
        definition = workflow_for(mode)
    except KeyError:
        definition = None
    prompt = prompt.strip() or (definition.default_prompt if definition else None) or ""
    if not prompt:
        raise HTTPException(status_code=422, detail="请填写创作提示词")
    try:
        raw_options = json.loads(options) if options is not None else existing.get("options", {})
        if options is None and definition is not None and definition.accepts_video_reference:
            latest = existing["rounds"][-1]
            raw_options = dict(latest.get("options") or {})
            if "seed" in (definition.option_schema or {}).get("properties", {}):
                raw_options["seed"] = (latest.get("submitted_options") or {}).get("seed", 0)
        if not isinstance(raw_options, dict):
            raise ValueError("生成参数必须为对象。")
        reused_references = existing["rounds"][-1].get("references", []) if not references else []
        validate_references(mode, references or reused_references)
        generation_options = normalize_options(mode, raw_options) if options is not None or (
            definition is not None and definition.accepts_video_reference
        ) else existing.get("options", {})
        validate_option_relationships(mode, generation_options, len(references or reused_references))
    except (ValueError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if is_grs_image_workflow(mode):
        available, reason = app.state.grs_provider.availability(mode)
        if not available:
            raise HTTPException(status_code=409, detail=reason or "图片服务能力不可用")
    if is_openai_image_workflow(mode):
        available, reason = app.state.openai_image_provider.availability(mode)
        if not available:
            raise HTTPException(status_code=409, detail=reason or "OpenAI 生图能力不可用")
    byok_video = None
    if is_cloud_video_workflow(mode):
        from .enterprise_byok import default_service as byok_default_service

        byok_service = byok_default_service()
        byok_video = byok_service.active_for_user(user["id"], "video") if byok_service else None
        available, reason = _cloud_provider_availability(
            definition.cloud_provider, definition.id,
            api_key=byok_video.get("api_key") if byok_video else None,
        )
        if not available:
            raise HTTPException(status_code=409, detail=reason or "云端视频服务不可用")
    sequence = len(existing["rounds"]) + 1
    upload_dir = settings.uploads_dir / user["id"] / job_id / f"round-{sequence}-{secrets.token_hex(4)}"
    upload_dir.mkdir(parents=True, exist_ok=True)
    reference_paths: list[str] = list(reused_references)
    try:
        for index, upload in enumerate(references, start=1):
            _validate_reference_upload(definition, index, upload, len(references))
            destination = upload_dir / f"{index}_{safe_name(upload.filename or 'upload.png')}"
            await save_upload(upload, destination, max_bytes=KEEP_MAX_UPLOAD_BYTES if definition is not None and definition.id == JobMode.KEEP_FACE_RESTORE.value else MAX_UPLOAD_BYTES)
            reference_paths.append(str(destination))
        if definition is not None:
            await _validate_saved_references(definition, reference_paths, generation_options, upload_dir)
    except HTTPException:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    credits = getattr(app.state, "credits", None)
    owner = user if owner_user_id == user["id"] else owner_user_id
    try:
        quote = None if byok_video else (
            credits.quote_job(owner, mode, generation_options, reference_counts=[len(reference_paths)]) if credits is not None else None
        )
        await asyncio.to_thread(
            app.state.store.create_round,
            job_id, prompt=prompt,
            negative_prompt=negative_prompt.strip() if definition is not None and definition.accepts_negative_prompt else "",
            image_size=image_size if definition is not None and definition.accepts_image_size else None,
            references=reference_paths, options=generation_options,
            submitted_options=raw_options if options is not None or (
                definition is not None and definition.accepts_video_reference
            ) else None,
            display_prompt=display_prompt.strip() if display_prompt and display_prompt.strip() != prompt else None,
            credit_quote=quote,
            billing_channel="byok" if byok_video else None,
            billing_enterprise_id=str(byok_video.get("enterprise_id")) if byok_video else None,
        )
    except CreditInsufficientError as error:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=402, detail=str(error)) from error
    except ValueError as error:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=409, detail=str(error)) from error
    await app.state.worker.enqueue(job_id)
    return public_job(await asyncio.to_thread(app.state.store.get, job_id))


@app.post(
    "/api/jobs/{job_id}/rounds/{round_id}/retry-failed-items", status_code=202,
    response_model=JobResponse, tags=["任务"], summary="只重试轮次中的失败生成项",
)
async def retry_failed_generation_items(
    job_id: str, round_id: str, user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    job = job_or_404(app.state.store, job_id, user, include_references=True)
    target_round = next((item for item in job.get("rounds", []) if item["id"] == round_id), None)
    if target_round is None:
        raise HTTPException(status_code=404, detail="轮次不存在")
    owner_user_id = job.get("owner_user_id") or user["id"]
    ensure_mode_allowed(app.state.store, owner_user_id, job["mode"])
    byok_video = None
    if dashscope_profile_for_workflow(job["mode"]):
        from .enterprise_byok import default_service as byok_default_service

        byok_service = byok_default_service()
        byok_video = byok_service.active_for_user(user["id"], "video") if byok_service else None
        available, reason = _cloud_provider_availability(
            "dashscope", job["mode"], api_key=byok_video.get("api_key") if byok_video else None,
        )
        if not available:
            raise HTTPException(status_code=409, detail=reason or "百炼视频工作流不可用。")
    owner = user if owner_user_id == user["id"] else owner_user_id
    credits = getattr(app.state, "credits", None)
    try:
        quote = None if byok_video else credits.quote_job(
            owner, job["mode"], target_round.get("options") or {},
            reference_counts=[len(target_round.get("references") or [])],
        ) if credits is not None else None
        retried = await asyncio.to_thread(app.state.store.retry_failed_items, job_id, round_id, credit_quote=quote)
    except CreditInsufficientError as error:
        raise HTTPException(status_code=402, detail=str(error)) from error
    except CreditPriceConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except KeyError as error:
        raise HTTPException(status_code=404, detail="轮次不存在") from error
    if not retried:
        raise HTTPException(status_code=409, detail="当前轮次没有可重试的失败项")
    for item in retried:
        if item["executor"] in {"grs", "openai_image"}:
            app.state.worker.enqueue_generation(item["id"])
        else:
            await app.state.worker.enqueue(job_id)
    return public_job(await asyncio.to_thread(app.state.store.get, job_id))


@app.get("/api/jobs", response_model=list[JobResponse], tags=["任务"], summary="列出最近任务")
def list_jobs(
    user: Annotated[dict, Depends(current_user)],
    limit: Annotated[int, Query(description="返回条数上限，1-200，默认 100。")] = 100,
    user_id: Annotated[str | None, Query(description="管理员查看指定用户任务；all 表示全部用户，员工传入被忽略。")] = None,
    origin: Annotated[str | None, Query(description="按任务来源过滤（如 canvas 只看画布任务）；不传返回全部来源。")] = None,
) -> list[dict]:
    if origin and origin.strip() not in JOB_ORIGINS:
        raise HTTPException(status_code=422, detail="未知任务来源")
    if user["role"] in {"admin", "super_admin"} and user_id is not None:
        target_user_id = None if user_id == "all" else user_id
    else:
        target_user_id = user["id"]
    return [
        public_job(job)
        for job in app.state.store.list_jobs(
            target_user_id, max(1, min(limit, 200)), origin=normalize_job_origin(origin) if origin else None,
        )
    ]


@app.get("/api/jobs/{job_id}", response_model=JobResponse, tags=["任务"], summary="查询任务状态")
def get_job(job_id: str, user: Annotated[dict, Depends(current_user)]) -> dict:
    return public_job(job_or_404(app.state.store, job_id, user))


@app.patch("/api/jobs/{job_id}", response_model=JobResponse, tags=["任务"], summary="更新任务标题与置顶状态")
def update_job_metadata(
    job_id: str, payload: JobMetadataUpdateRequest, user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    job_or_404(app.state.store, job_id, user)
    try:
        job = app.state.store.update_metadata(
            job_id,
            title=payload.title,
            pinned=payload.pinned,
            update_title="title" in payload.model_fields_set,
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail="任务不存在") from error
    return public_job(job)


@app.delete("/api/jobs/{job_id}", tags=["任务"], summary="删除任务记录与未被引用的云端产物")
def delete_job(job_id: str, user: Annotated[dict, Depends(mutating_user)]) -> dict:
    job_or_404(app.state.store, job_id, user)

    def cleanup(job, connection) -> None:
        items = [item for round_data in job["rounds"] for item in round_data["generation_items"]]
        if any(entry["status"] in {JobStatus.QUEUED.value, JobStatus.RUNNING.value} for entry in [job, *items]):
            raise HTTPException(status_code=409, detail="任务生成中，完成后才能删除")
        outputs = list(job["outputs"])
        for item in items:
            outputs.extend(item["outputs"])
            outputs.extend((item.get("refine_state") or {}).get("preview_outputs") or [])
        cloud_outputs = [output for output in outputs if output.get("cloud_url") or output.get("delivery_status") == "cloud"]
        if not cloud_outputs:
            return
        storage = app.state.resource_storage
        if storage.provider_id != "qiniu":
            raise HTTPException(status_code=409, detail="请先恢复任务产物对应的七牛云配置，再删除任务")
        keys: set[str] = set()
        for output in cloud_outputs:
            key = str(output.get("path") or "")
            saved_url = str(output.get("cloud_url") or "")
            expected_url = resource_object_url(storage, key)
            if not key or not saved_url or not expected_url or (
                urlsplit(saved_url)._replace(query="", fragment="")
                != urlsplit(expected_url)._replace(query="", fragment="")
            ):
                raise HTTPException(status_code=409, detail="无法确认云端产物所属存储，请检查原七牛云配置后重试")
            keys.add(key)
        if app.state.store.job_media_in_use(job_id, sorted(keys), connection):
            raise HTTPException(status_code=409, detail="任务产物仍被其他任务、资产或画布引用，请先解除引用后再删除")
        try:
            for key in sorted(keys):
                if not storage.delete(key):
                    raise RuntimeError("云端对象未删除")
        except Exception as error:
            raise HTTPException(status_code=502, detail="云端产物清理未完成，任务记录已保留；部分文件可能已清理，请重试删除") from error

    if not app.state.store.delete(job_id, before_commit=cleanup):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"id": job_id}


@app.post(
    "/api/jobs/{job_id}/retry",
    status_code=202,
    response_model=JobResponse,
    tags=["任务"],
    summary="重新提交已中断任务",
)
async def retry_job(job_id: str, user: Annotated[dict, Depends(mutating_user)]) -> dict:
    existing = job_or_404(app.state.store, job_id, user, include_references=True)
    if not is_local_comfy_job(existing["mode"]):
        raise HTTPException(status_code=409, detail="当前工作流不支持重新提交")
    job = app.state.store.retry_terminal(job_id)
    if job is None:
        raise HTTPException(status_code=409, detail="仅已中断、已停止或失败且未在视频服务执行的任务可以重新提交")
    await app.state.worker.enqueue(job_id)
    return public_job(job)


def awaiting_refine_item(job: dict) -> dict:
    items = job["rounds"][-1]["generation_items"] if job.get("rounds") else []
    item = items[0] if items else None
    if item is None or item["status"] != JobStatus.AWAITING_REFINE.value:
        raise HTTPException(status_code=409, detail="当前任务没有待确认的一采预览")
    return item


@app.post(
    "/api/jobs/{job_id}/refine/confirm",
    status_code=202,
    response_model=JobResponse,
    tags=["任务"],
    summary="确认一采预览并只跑二采精修",
    description="复用一采已保存的 seed 与工作流，ComfyUI 命中一采缓存后只执行二采精修。二采完成后返回精修成片，一采预览保留在结果中。",
)
async def confirm_refine(job_id: str, user: Annotated[dict, Depends(mutating_user)]) -> dict:
    job = job_or_404(app.state.store, job_id, user)
    item = awaiting_refine_item(job)
    refine_state = item.get("refine_state") or {}
    if not refine_state.get("workflow"):
        raise HTTPException(status_code=409, detail="未找到已保存的二采工作流，请重新生成")
    await asyncio.to_thread(
        app.state.store.update_generation,
        item["id"],
        status=JobStatus.QUEUED,
        stage="等待二采精修",
        progress=90,
        error="",
        cancel_requested=False,
        refine_state={**refine_state, "status": "confirmed"},
        clear_execution=True,
    )
    await app.state.worker.enqueue(job_id)
    return public_job(await asyncio.to_thread(app.state.store.get, job_id))


@app.post(
    "/api/jobs/{job_id}/refine/skip",
    status_code=202,
    response_model=JobResponse,
    tags=["任务"],
    summary="保留一采预览，放弃二采",
    description="把一采预览直接作为最终结果，清理二采续跑状态。ComfyUI 输出目录中的二采缓存不影响本任务。",
)
async def skip_refine(job_id: str, user: Annotated[dict, Depends(mutating_user)]) -> dict:
    job = job_or_404(app.state.store, job_id, user)
    item = awaiting_refine_item(job)
    await asyncio.to_thread(
        app.state.store.update_generation,
        item["id"],
        status=JobStatus.SUCCEEDED,
        stage="已保留一采预览",
        progress=100,
        outputs=item.get("outputs") or [],
        clear_refine_state=True,
        clear_execution=True,
    )
    return public_job(await asyncio.to_thread(app.state.store.get, job_id))


@app.post(
    "/api/jobs/{job_id}/upscale",
    status_code=202,
    response_model=JobResponse,
    tags=["任务"],
    summary="对已成功的成片提交 2x 超分（可选 RTX / SeedVR2 引擎）",
    description="根据已成功视频输出新建独立超分任务：engine=rtx 用 RTXVideoSuperResolution（秒级），engine=seedvr2 用 SeedVR2 生成式高清增强（分钟级）。接跑前 worker 会强制 POST /free 卸载 H3。同一原片已有进行中的超分时返回 409。超分失败不影响原片。",
)
async def upscale_job(
    job_id: str,
    user: Annotated[dict, Depends(mutating_user)],
    payload: UpscaleJobRequest | None = None,
) -> dict:
    source = job_or_404(app.state.store, job_id, user)
    if is_upscale_workflow(source["mode"]):
        raise HTTPException(status_code=422, detail="该任务已经是超分结果")
    engine = normalize_upscale_engine(payload.engine if payload else None)
    seedvr2 = engine == UPSCALE_ENGINE_SEEDVR2
    relay = engine == UPSCALE_ENGINE_RELAYVSR
    if source.get("status") != JobStatus.SUCCEEDED.value:
        raise HTTPException(status_code=409, detail="仅已成功出片的视频可以超分")
    located = original_video_locator(source)
    if located is None:
        raise HTTPException(status_code=422, detail="没有可超分的原片视频")
    original, generation_item_id, output_index = located
    owner_id = source.get("owner_user_id") or user["id"]
    active = active_upscale_job_for(app.state.store, owner_id, job_id)
    if active is not None:
        raise HTTPException(status_code=409, detail="该成片已有进行中的超分")
    vsr_options = vsr_job_options_from_source(source)
    comfy = getattr(app.state.worker, "comfy", None)
    if vsr_options and not seedvr2:
        if relay:
            if comfy is not None and hasattr(comfy, "reject_relay_vsr_memory"):
                reason = comfy.reject_relay_vsr_memory(source["mode"], source.get("options") or vsr_options)
            else:
                stats = comfy.system_stats() if comfy is not None and hasattr(comfy, "system_stats") else None
                reason = relay_vsr_memory_rejection(
                    vsr_options["width"],
                    vsr_options["height"],
                    vsr_options["frames"],
                    vram_total=comfy_vram_total_bytes(stats),
                    device_name=comfy_vram_device_name(stats),
                )
        elif comfy is not None and hasattr(comfy, "reject_vsr_memory"):
            reason = comfy.reject_vsr_memory(source["mode"], source.get("options") or vsr_options)
        else:
            reason = vsr_memory_rejection(
                vsr_options["width"],
                vsr_options["height"],
                vsr_options["frames"],
            )
        if reason:
            raise HTTPException(status_code=422, detail=reason)
    upscale_mode = (
        JobMode.SEEDVR2_UPSCALE if seedvr2
        else JobMode.RELAYVSR_UPSCALE if relay
        else JobMode.NVIDIA_RTX_VSR
    )
    try:
        generation_options = normalize_options(upscale_mode, vsr_options)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    if comfy is not None:
        check = (
            getattr(comfy, "require_seedvr2", None) if seedvr2
            else getattr(comfy, "require_relay_vsr", None) if relay
            else getattr(comfy, "require_rtx_vsr_node", None)
        )
        if callable(check):
            try:
                check()
            except Exception as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
    try:
        if comfy is not None:
            local = Path(comfy.local_path_for_output(original))
        else:
            extra = original.get("_local_path")
            local = Path(str(extra)) if extra else Path()
        if not local.is_file():
            raise FileNotFoundError(local)
    except Exception as error:
        raise HTTPException(status_code=422, detail=f"找不到可用于超分的原片文件: {error}") from error

    new_job_id = secrets.token_urlsafe(9).replace("-", "").replace("_", "")
    upload_dir = settings.uploads_dir / user["id"] / new_job_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    destination = upload_dir / f"1_{safe_name(local.name or 'source.mp4')}"
    try:
        shutil.copy2(local, destination)
    except OSError as error:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail=f"复制原片失败: {error}") from error

    source_title = str(source.get("title") or source.get("prompt") or "成片").strip()
    engine_label = "高清增强" if seedvr2 else "细节超分" if relay else "2x超分"
    title = f"{source_title[:80]} · {engine_label}"
    default_prompt = "SeedVR2 高清增强" if seedvr2 else "RelayVSR 2x 细节超分" if relay else "2x 超分"
    prompt = str(source.get("prompt") or "").strip() or default_prompt
    store: JobStore = app.state.store
    try:
        job = await asyncio.to_thread(
            store.create,
            new_job_id,
            upscale_mode,
            prompt,
            "",
            None,
            [str(destination)],
            generation_options,
            submitted_options=generation_options,
            owner_user_id=user["id"],
            title=title,
            source={
                "job_id": job_id,
                "generation_item_id": generation_item_id,
                "output_index": output_index,
            },
        )
    except Exception:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
    await app.state.worker.enqueue(new_job_id)
    return public_job(job)


@app.get("/api/face-restore/capabilities", tags=["任务"], summary="查询当前渲染机的人脸高清修复能力")
def face_restore_capabilities(user: Annotated[dict, Depends(current_user)]) -> dict:
    comfy = getattr(app.state.worker, "comfy", None)
    try:
        if comfy is None:
            raise ValueError("当前渲染服务尚未就绪")
        comfy.require_keep_face_restore()
        return {"available": True, "name": "人脸高清修复", "engine": "KEEP", "reason": ""}
    except Exception as error:
        return {"available": False, "name": "人脸高清修复", "engine": "KEEP", "reason": str(error)}


@app.get(
    "/api/upscale/capabilities",
    tags=["任务"],
    summary="查询当前 ComfyUI 可用的超分引擎",
    description="探测当前连接的 ComfyUI 是否装了 RTX VSR 节点，以及 SeedVR2 节点与模型是否齐全。结果缓存 30 秒。",
)
def upscale_capabilities(user: Annotated[dict, Depends(current_user)]) -> dict:
    def build() -> dict:
        comfy = getattr(app.state.worker, "comfy", None)
        if comfy is None:
            return {
                "engines": [
                    {"id": engine_id, "label": label, "available": False, "reason": "视频服务未配置"}
                    for engine_id, label in UPSCALE_ENGINES.items()
                ],
                "default": UPSCALE_ENGINE_RTX,
            }
        health = comfy.health()
        if not health.get("reachable"):
            reason = f"视频服务连接失败：{health.get('error') or health.get('url')}"
            return {
                "engines": [
                    {"id": engine_id, "label": label, "available": False, "reason": reason}
                    for engine_id, label in UPSCALE_ENGINES.items()
                ],
                "default": UPSCALE_ENGINE_RTX,
            }
        engines = []
        for engine_id, label in UPSCALE_ENGINES.items():
            try:
                if engine_id == UPSCALE_ENGINE_SEEDVR2:
                    comfy.require_seedvr2()
                elif engine_id == UPSCALE_ENGINE_RELAYVSR:
                    comfy.require_relay_vsr()
                else:
                    comfy.require_rtx_vsr_node()
            except Exception as error:
                engines.append({"id": engine_id, "label": label, "available": False, "reason": str(error)})
            else:
                engines.append({"id": engine_id, "label": label, "available": True, "reason": None})
        return {"engines": engines, "default": UPSCALE_ENGINE_RTX}

    return upscale_capabilities_cache.get_or_create("caps", build)


@app.post(
    "/api/jobs/{job_id}/cancel",
    response_model=JobResponse,
    tags=["任务"],
    summary="停止生成任务",
)
async def cancel_job(job_id: str, user: Annotated[dict, Depends(mutating_user)]) -> dict:
    job_or_404(app.state.store, job_id, user)
    job, prompt_ids = app.state.store.mark_cancelled(job_id)
    if job is None:
        raise HTTPException(status_code=409, detail="仅排队中、生成中或已中断的任务可以停止")
    for prompt_id in prompt_ids:
        await asyncio.to_thread(app.state.worker.comfy.stop_prompt, prompt_id)
    return public_job(app.state.store.get(job_id, include_references=True))


@app.get(
    "/api/jobs/{job_id}/references/{reference_index}",
    tags=["任务"],
    summary="预览任务参考素材",
    responses={200: {"content": {"image/*": {}, "video/*": {}, "audio/*": {}}}},
)
def job_reference(job_id: str, reference_index: int, user: Annotated[dict, Depends(current_user)]) -> FileResponse:
    if reference_index < 1:
        raise HTTPException(status_code=404, detail="Reference image not found")
    job = job_or_404(app.state.store, job_id, user, include_references=True)
    references = job.get("references", [])
    if reference_index > len(references):
        raise HTTPException(status_code=404, detail="Reference image not found")
    uploads_root = settings.uploads_dir.resolve()
    path = Path(references[reference_index - 1]).resolve()
    if uploads_root not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="Reference image not found")
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or _image_media_type(path))


@app.get(
    "/api/jobs/{job_id}/rounds/{round_id}/references/{reference_index}", tags=["任务"],
    summary="预览指定轮次参考素材", responses={200: {"content": {"image/*": {}, "video/*": {}, "audio/*": {}}}},
)
def round_reference(
    job_id: str, round_id: str, reference_index: int,
    user: Annotated[dict, Depends(current_user)],
) -> FileResponse:
    if reference_index < 1:
        raise HTTPException(status_code=404, detail="参考图不存在")
    job = job_or_404(app.state.store, job_id, user, include_references=True)
    round_data = next((item for item in job["rounds"] if item["id"] == round_id), None)
    references = round_data.get("references", []) if round_data else []
    if reference_index > len(references):
        raise HTTPException(status_code=404, detail="参考图不存在")
    uploads_root = settings.uploads_dir.resolve()
    path = Path(references[reference_index - 1]).resolve()
    if uploads_root not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="参考图不存在")
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or _image_media_type(path))


def _library_target_user_id(user: dict, user_id: str | None) -> str | None:
    if user["role"] in {"admin", "super_admin"} and user_id is not None:
        return None if user_id == "all" else user_id
    return user["id"]


def _library_entries(target_user_id: str | None) -> list[dict]:
    store = app.state.store
    return app.state.library_cache.get_or_build(
        (target_user_id, settings.public_api_prefix),
        store.content_epoch(),
        lambda: build_library_entries(
            store.list_library_sources(target_user_id, 500),
            api_prefix=settings.public_api_prefix,
        ),
    )


@app.get("/api/library", response_model=list[LibraryItemResponse], tags=["作品库"], summary="列出作品库媒体")
def library(user: Annotated[dict, Depends(current_user)], user_id: str | None = None) -> list[dict]:
    return _library_entries(_library_target_user_id(user, user_id))


@app.get(
    "/api/library/query",
    response_model=LibraryQueryResponse,
    tags=["作品库"],
    summary="分页检索作品库媒体",
)
def library_query(
    user: Annotated[dict, Depends(current_user)],
    q: Annotated[str | None, Query(max_length=100, description="搜索任务标题、提示词、素材名称、路径或任务号")] = None,
    kind: Annotated[str | None, Query(pattern=r"^(image|video)$", description="只返回图片或视频")] = None,
    limit: Annotated[int, Query(ge=1, le=LIBRARY_MAX_LIMIT, description="每页数量")] = LIBRARY_DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0, le=LIBRARY_MAX_OFFSET, description="分页偏移")] = 0,
    job_id: Annotated[str | None, Query(max_length=120, description="精确匹配来源任务号")] = None,
    generation_item_id: Annotated[str | None, Query(max_length=120, description="精确匹配生成项")] = None,
    output_index: Annotated[int | None, Query(ge=0, le=999, description="精确匹配生成项输出序号")] = None,
    user_id: str | None = None,
) -> dict:
    target_user_id = _library_target_user_id(user, user_id)
    return query_library_entries(
        _library_entries(target_user_id),
        q=q,
        kind=kind,
        limit=limit,
        offset=offset,
        job_id=job_id,
        generation_item_id=generation_item_id,
        output_index=output_index,
    )


@app.get(
    # 输出路径带目录（如 zly-ai-video-studio/minimax_h3_image/20261119/x.png），客户端按
    # encodeURIComponent 编码成一个路径段，解码后仍含斜杠，必须用 :path 才能匹配；
    # 否则请求会掉进前端 SPA 兜底返回 200 HTML，画布参考图因无法解码而显示空白。
    "/api/media/{filename:path}",
    tags=["作品库"],
    summary="下载或预览生成媒体",
    responses={200: {"content": {"image/*": {}, "video/*": {}, "application/octet-stream": {}}}},
)
def media(filename: str, request: Request, user: Annotated[dict, Depends(current_user)]) -> Response:
    filename = filename.strip()
    if not filename:
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    target_user_id = None if user["role"] in {"admin", "super_admin"} else user["id"]
    output = app.state.media_index.lookup(target_user_id, filename)
    if output is None:
        raise HTTPException(status_code=404, detail="媒体文件不存在")
    if output.get("delivery_status") == "local":
        raise HTTPException(status_code=410, detail="资源已经保存到员工电脑，请从本地资源目录查看")
    return output_response(output, request)


@app.get(
    "/api/jobs/{job_id}/outputs/{output_index}/download",
    tags=["资源"], summary="下载待交付资源",
)
def download_output(
    job_id: str,
    output_index: int,
    request: Request,
    desktop_ticket: str | None = None,
    user: Annotated[dict | None, Depends(optional_current_user)] = None,
) -> Response:
    if desktop_ticket:
        ticket = app.state.desktop_delivery_tickets.resolve(desktop_ticket, job_id, output_index)
        if ticket is None:
            raise HTTPException(status_code=401, detail="桌面客户端下载凭证无效或已过期")
        try:
            user = app.state.auth_store.get_user(ticket.user_id)
        except KeyError as error:
            raise HTTPException(status_code=401, detail="桌面客户端下载凭证所属账号不存在") from error
        if not user["is_active"]:
            raise HTTPException(status_code=401, detail="桌面客户端下载凭证所属账号已停用")
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    job = job_or_404(app.state.store, job_id, user)
    if output_index < 0 or output_index >= len(job["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = job["outputs"][output_index]
    if output.get("delivery_status") == "local":
        raise HTTPException(status_code=410, detail="资源已经保存到员工电脑并清理服务器暂存")
    return output_response(output, request)


@app.get(
    "/api/jobs/{job_id}/outputs/{output_index}/browser-direct",
    response_model=BrowserDirectOutputResponse,
    tags=["资源"], summary="获取任务输出的同机 ComfyUI 直连地址",
)
def browser_direct_output(
    job_id: str,
    output_index: int,
    user: Annotated[dict, Depends(current_user)],
    request: Request,
) -> dict:
    if request.client and request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(status_code=409, detail="Only local clients support browser direct delivery")
    job = job_or_404(app.state.store, job_id, user)
    if output_index < 0 or output_index >= len(job["outputs"]):
        raise HTTPException(status_code=404, detail="Resource not found")
    output = job["outputs"][output_index]
    if output.get("delivery_status") == "local":
        raise HTTPException(status_code=410, detail="Resource has already been delivered locally")
    if not output_available(output):
        raise HTTPException(status_code=410, detail="Resource is no longer available")
    if not app.state.worker.comfy.can_stream_output(output.get("_comfy_source")):
        raise HTTPException(status_code=409, detail="Resource does not support browser direct delivery")
    return {"view_url": browser_direct_view_url(output["_comfy_source"])}


@app.post(
    "/api/jobs/{job_id}/outputs/{output_index}/desktop-ticket",
    response_model=DesktopDeliveryTicketResponse,
    tags=["资源"], summary="签发 ZLYUN AI 客户端临时下载凭证",
)
def issue_desktop_delivery_ticket(
    job_id: str, output_index: int, request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    job = job_or_404(app.state.store, job_id, user)
    if output_index < 0 or output_index >= len(job["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = job["outputs"][output_index]
    if output.get("delivery_status") == "local":
        raise HTTPException(status_code=410, detail="资源已经保存到员工电脑并清理服务器暂存")
    if not output_available(output):
        raise HTTPException(status_code=410, detail="资源暂存已过期")
    ticket = app.state.desktop_delivery_tickets.issue(user["id"], job_id, output_index)
    app.state.auth_store.audit(
        "issue_desktop_delivery_ticket", "job", actor_user_id=user["id"], target_id=job_id,
        detail=f"output_index={output_index}", ip_address=client_ip(request),
    )
    return {
        "download_url": f"{public_api_path(f'jobs/{job_id}/outputs/{output_index}/download')}?desktop_ticket={ticket}",
        "expires_in_seconds": DESKTOP_DELIVERY_TICKET_SECONDS,
    }


@app.post(
    "/api/jobs/{job_id}/outputs/{output_index}/delivered",
    tags=["资源"], summary="确认资源已写入员工电脑并清理暂存",
)
def confirm_output_delivered(
    job_id: str, output_index: int, request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    job = job_or_404(app.state.store, job_id, user)
    if output_index < 0 or output_index >= len(job["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = job["outputs"][output_index]
    if output.get("delivery_status") == "local":
        return public_job(job)
    if not app.state.worker.comfy.finalize_output_source(output.get("_comfy_source")):
        raise HTTPException(status_code=500, detail="视频服务原始输出清理失败，服务器暂存已保留，请重试")
    persistent = app.state.resource_storage.persistent_outputs
    if not persistent:
        deleted = app.state.resource_storage.delete(output["path"])
        if not deleted:
            legacy_path = settings.results_dir / Path(output["path"]).name
            if legacy_path.is_file():
                legacy_path.unlink()
                deleted = True
        if not deleted:
            raise HTTPException(status_code=410, detail="资源暂存已过期")
    delivered_at = datetime.now(timezone.utc).isoformat()
    updated = app.state.store.mark_output_delivered(
        job_id, output_index, delivered_at, "cloud" if persistent else "local",
    )
    app.state.auth_store.audit(
        "deliver_local_resource", "job", actor_user_id=user["id"], target_id=job_id,
        detail=f"output_index={output_index}", ip_address=client_ip(request),
    )
    return public_job(updated)


@app.get(
    "/api/jobs/{job_id}/generations/{generation_item_id}/outputs/{output_index}/download",
    tags=["资源"], summary="下载指定生成项的待交付资源",
)
def download_generation_output(
    job_id: str, generation_item_id: str, output_index: int, request: Request,
    desktop_ticket: str | None = None,
    user: Annotated[dict | None, Depends(optional_current_user)] = None,
) -> Response:
    if desktop_ticket:
        ticket = app.state.desktop_delivery_tickets.resolve(
            desktop_ticket, job_id, output_index, generation_item_id,
        )
        if ticket is None:
            raise HTTPException(status_code=401, detail="桌面客户端下载凭证无效或已过期")
        try:
            user = app.state.auth_store.get_user(ticket.user_id)
        except KeyError as error:
            raise HTTPException(status_code=401, detail="桌面客户端下载凭证所属账号不存在") from error
        if not user["is_active"]:
            raise HTTPException(status_code=401, detail="桌面客户端下载凭证所属账号已停用")
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    _, item = generation_item_or_404(app.state.store, job_id, generation_item_id, user)
    if output_index < 0 or output_index >= len(item["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = item["outputs"][output_index]
    if output.get("delivery_status") == "local":
        raise HTTPException(status_code=410, detail="资源已经保存到员工电脑并清理服务器暂存")
    return output_response(output, request)


@app.get(
    "/api/jobs/{job_id}/generations/{generation_item_id}/outputs/{output_index}/browser-direct",
    response_model=BrowserDirectOutputResponse, tags=["资源"], summary="获取生成项的同机 ComfyUI 输出地址",
)
def browser_direct_generation_output(
    job_id: str, generation_item_id: str, output_index: int,
    user: Annotated[dict, Depends(current_user)],
    request: Request,
) -> dict:
    if request.client and request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(status_code=409, detail="Only local clients support browser direct delivery")
    _, item = generation_item_or_404(app.state.store, job_id, generation_item_id, user)
    if output_index < 0 or output_index >= len(item["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = item["outputs"][output_index]
    if not app.state.worker.comfy.can_stream_output(output.get("_comfy_source")):
        raise HTTPException(status_code=409, detail="该资源不支持浏览器直连交付")
    return {"view_url": browser_direct_view_url(output["_comfy_source"])}


@app.post(
    "/api/jobs/{job_id}/generations/{generation_item_id}/outputs/{output_index}/desktop-ticket",
    response_model=DesktopDeliveryTicketResponse, tags=["资源"], summary="签发生成项桌面下载凭证",
)
def issue_generation_desktop_ticket(
    job_id: str, generation_item_id: str, output_index: int, request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    _, item = generation_item_or_404(app.state.store, job_id, generation_item_id, user)
    if output_index < 0 or output_index >= len(item["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = item["outputs"][output_index]
    if output.get("delivery_status") == "local" or not output_available(output):
        raise HTTPException(status_code=410, detail="资源暂存已过期或已交付")
    ticket = app.state.desktop_delivery_tickets.issue(user["id"], job_id, output_index, generation_item_id)
    app.state.auth_store.audit(
        "issue_generation_delivery_ticket", "generation_item", actor_user_id=user["id"],
        target_id=generation_item_id, detail=f"output_index={output_index}", ip_address=client_ip(request),
    )
    path = public_api_path(
        f"jobs/{job_id}/generations/{generation_item_id}/outputs/{output_index}/download"
    )
    return {"download_url": f"{path}?desktop_ticket={ticket}", "expires_in_seconds": DESKTOP_DELIVERY_TICKET_SECONDS}


@app.post(
    "/api/jobs/{job_id}/generations/{generation_item_id}/outputs/{output_index}/delivered",
    tags=["资源"], summary="确认指定生成项资源已写入员工电脑",
)
def confirm_generation_output_delivered(
    job_id: str, generation_item_id: str, output_index: int, request: Request,
    user: Annotated[dict, Depends(mutating_user)],
) -> dict:
    job, item = generation_item_or_404(app.state.store, job_id, generation_item_id, user)
    if output_index < 0 or output_index >= len(item["outputs"]):
        raise HTTPException(status_code=404, detail="资源不存在")
    output = item["outputs"][output_index]
    if output.get("delivery_status") == "local":
        return public_job(job)
    if not app.state.worker.comfy.finalize_output_source(output.get("_comfy_source")):
        raise HTTPException(status_code=500, detail="视频服务原始输出清理失败，服务器暂存已保留")
    persistent = app.state.resource_storage.persistent_outputs
    if not persistent:
        deleted = app.state.resource_storage.delete(output["path"])
        if not deleted:
            legacy_path = settings.results_dir / Path(output["path"]).name
            if legacy_path.is_file():
                legacy_path.unlink()
                deleted = True
        if not deleted:
            raise HTTPException(status_code=410, detail="资源暂存已过期")
    delivered_at = datetime.now(timezone.utc).isoformat()
    app.state.store.mark_generation_output_delivered(
        generation_item_id, output_index, delivered_at, "cloud" if persistent else "local",
    )
    app.state.auth_store.audit(
        "deliver_generation_resource", "generation_item", actor_user_id=user["id"],
        target_id=generation_item_id, detail=f"output_index={output_index}", ip_address=client_ip(request),
    )
    return public_job(app.state.store.get(job_id))


register_mcp_routes(
    app, current_user=current_user, mutating_user=mutating_user, settings=settings,
    submit_generation=submit_generation, public_job=public_job, listed_workflows=listed_workflows,
    mode_payload=mode_payload, cancel_job=cancel_job, confirm_refine=confirm_refine, skip_refine=skip_refine,
    output_response=output_response, output_available=output_available,
)


ASSET_MEDIA_TYPES = {
    ".js": "application/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def dist_static_file(relative: str) -> Path | None:
    """Resolve a build-output file below the frontend dist root, rejecting escapes."""
    if not relative or "\x00" in relative:
        return None
    dist_dir = settings.frontend_dist_dir.resolve()
    candidate = (dist_dir / relative).resolve()
    if dist_dir not in candidate.parents or not candidate.is_file():
        return None
    return candidate


@app.get("/assets/{asset_path:path}", include_in_schema=False)
def frontend_asset(asset_path: str) -> FileResponse:
    asset = dist_static_file(f"assets/{asset_path}")
    if asset is None:
        raise HTTPException(status_code=404, detail="前端资源不存在")
    return FileResponse(asset, media_type=ASSET_MEDIA_TYPES.get(asset.suffix.lower()))


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str) -> FileResponse:
    # 未匹配到的接口路径必须显式 404：交给 SPA 会返回 200 HTML，调用方无法区分
    # 「接口不存在」和「拿到了图片」，会把 HTML 当媒体导致静默失败。
    if path == "api" or path.startswith("api/"):
        raise HTTPException(status_code=404, detail="接口不存在")
    # Public assets copied by the bundler sit at the dist root (images, icons, fonts);
    # only paths that are not real files fall through to the SPA shell.
    if path != "index.html" and (static_file := dist_static_file(path)) is not None:
        return FileResponse(static_file, media_type=ASSET_MEDIA_TYPES.get(static_file.suffix.lower()))
    index = settings.frontend_dist_dir / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=404, detail="前端未构建")
    return FileResponse(index, headers={"Cache-Control": "no-store, max-age=0, must-revalidate"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=7865, reload=False)
