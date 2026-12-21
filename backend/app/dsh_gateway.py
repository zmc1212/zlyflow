"""ZLYUN AI 客户端（DeepSeek Harness fork）专用桥接接口。

客户端不再使用 DeepSeek 官方账号 / API Key：
- ``POST /api/dsh/auth/login``：用手工工作台已有账号密码换取 Bearer 会话令牌；
- ``GET  /api/dsh/auth/me``：返回当前账号与客户端可用模型；
- ``POST /api/dsh/auth/logout``：注销会话令牌；
- ``GET  /api/dsh/v1/models``：OpenAI 兼容模型列表（客户端模型 ``zly-chat``）；
- ``POST /api/dsh/v1/chat/completions``：OpenAI 兼容对话接口，复用平台大模型
  配置、企业 BYOK 与积分计费，支持流式 SSE、推理内容与原生 tools。

工作台原有 Cookie / CSRF 会话体系不受影响；Bearer 令牌复用 ``sessions`` 表。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid
from typing import Any, Iterator

from fastapi import Body, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .caller_context import caller_scope
from .credit_service import CreditInsufficientError
from .llm_client import ChatResult, LlmError, LlmUsageCollector

logger = logging.getLogger(__name__)

# 客户端固定使用的模型 ID；服务端映射为平台当前配置的默认大模型（或企业 BYOK 模型）。
DSH_CLIENT_MODEL = "zly-chat"
DSH_CLIENT_MODEL_NAME = "ZLY 对话模型"
_CALL_KIND = "assistant_chat"


def _openai_error(message: str, *, status_code: int, error_type: str = "invalid_request_error", code: str | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"error": {"message": message, "type": error_type}}
    if code:
        payload["error"]["code"] = code
    return JSONResponse(status_code=status_code, content=payload)


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        key: user.get(key)
        for key in ("id", "username", "display_name", "role", "email", "must_change_password")
        if key in user
    }


def _model_entries() -> list[dict[str, Any]]:
    return [
        {
            "id": DSH_CLIENT_MODEL,
            "object": "model",
            "created": 0,
            "owned_by": "zly",
            "display_name": DSH_CLIENT_MODEL_NAME,
        }
    ]


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return str(request.headers.get("x-api-key") or "").strip()


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    if forwarded.strip():
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def _map_usage(usage: Any) -> dict[str, int]:
    raw = usage if isinstance(usage, dict) else {}
    prompt = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
    completion = int(raw.get("completion_tokens") or raw.get("output_tokens") or 0)
    total = int(raw.get("total_tokens") or (prompt + completion))
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def _extract_request_options(body: dict[str, Any]) -> dict[str, Any]:
    thinking = body.get("thinking")
    thinking_enabled: bool | None = None
    if isinstance(thinking, dict) and thinking.get("type") in {"enabled", "disabled"}:
        thinking_enabled = thinking.get("type") == "enabled"
    elif isinstance(body.get("enable_thinking"), bool):
        thinking_enabled = body["enable_thinking"]
    max_tokens_raw = body.get("max_tokens") or body.get("max_completion_tokens") or 8192
    try:
        max_tokens = max(256, min(int(max_tokens_raw), 32768))
    except (TypeError, ValueError):
        max_tokens = 8192
    try:
        temperature = float(body.get("temperature")) if body.get("temperature") is not None else 0.7
    except (TypeError, ValueError):
        temperature = 0.7
    temperature = max(0.0, min(temperature, 2.0))
    tools = body.get("tools") if isinstance(body.get("tools"), list) and body.get("tools") else None
    tool_choice = body.get("tool_choice")
    if tool_choice in (None, "auto", "none", "required") or isinstance(tool_choice, dict):
        pass
    else:
        tool_choice = None
    return {
        "messages": body.get("messages") if isinstance(body.get("messages"), list) else [],
        "tools": tools,
        "tool_choice": tool_choice,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "reasoning_effort": body.get("reasoning_effort") if isinstance(body.get("reasoning_effort"), str) else None,
        "thinking_enabled": thinking_enabled,
    }


def _consume_credits(app: Any, user: dict[str, Any], usage: Any, model: str) -> None:
    credits = getattr(app.state, "credits", None)
    if credits is None:
        return
    mapped = _map_usage(usage)
    if mapped["total_tokens"] <= 0 and not mapped["prompt_tokens"] and not mapped["completion_tokens"]:
        usage_payload = None
    else:
        usage_payload = mapped
    try:
        with caller_scope(user["id"]):
            credits.consume_call(
                user, "llm", _CALL_KIND,
                ref_type="dsh_chat", ref_id=uuid.uuid4().hex[:16],
                usage=usage_payload, model=model,
            )
    except Exception:  # noqa: BLE001 - 计费失败不影响已经完成的生成结果
        logger.exception("dsh chat credit consume failed user=%s model=%s", user.get("id"), model)


def register_dsh_routes(app: Any) -> None:
    """挂载 ZLYUN AI 客户端所需的账号与 OpenAI 兼容路由。"""

    @app.post("/api/dsh/auth/login")
    def dsh_login(request: Request, payload: dict[str, Any] = Body(...)) -> Any:
        username = str(payload.get("username") or payload.get("identifier") or payload.get("account") or "").strip()
        password = str(payload.get("password") or "")
        if not username or not password:
            return JSONResponse(status_code=400, content={"detail": "请输入工作台账号和密码"})
        user = app.state.auth_store.authenticate(username, password)
        if user is None:
            return JSONResponse(status_code=401, content={"detail": "账号或密码不正确"})
        if not user.get("is_active", True):
            return JSONResponse(status_code=403, content={"detail": "账号已被停用"})
        token, expires_at = app.state.auth_store.create_session(user["id"])
        try:
            app.state.auth_store.audit(
                "dsh_login", "auth", actor_user_id=user["id"], target_id="dsh",
                detail="ZLYUN AI 客户端登录", ip_address=_client_ip(request),
            )
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": True,
            "access_token": token,
            "token_type": "bearer",
            "expires_at": expires_at,
            "user": _public_user(user),
            "models": _model_entries(),
            "default_model": DSH_CLIENT_MODEL,
        }

    @app.get("/api/dsh/auth/me")
    def dsh_me(request: Request) -> Any:
        token = _bearer_token(request)
        user = app.state.auth_store.user_for_session(token) if token else None
        if not user:
            return JSONResponse(status_code=401, content={"detail": "ZLY 登录已失效，请重新登录"})
        return {
            "ok": True,
            "user": _public_user(user),
            "models": _model_entries(),
            "default_model": DSH_CLIENT_MODEL,
        }

    @app.post("/api/dsh/auth/logout")
    def dsh_logout(request: Request) -> Any:
        token = _bearer_token(request)
        if token:
            app.state.auth_store.revoke_session(token)
        return {"ok": True}

    @app.get("/api/dsh/v1/models")
    def dsh_models(request: Request) -> Any:
        token = _bearer_token(request)
        if not token or app.state.auth_store.user_for_session(token) is None:
            return _openai_error("ZLY 登录已失效，请重新登录", status_code=401, error_type="authentication_error", code="invalid_token")
        return {"object": "list", "data": _model_entries()}

    @app.post("/api/dsh/v1/chat/completions")
    def dsh_chat_completions(request: Request, payload: dict[str, Any] = Body(...)) -> Any:
        token = _bearer_token(request)
        user = app.state.auth_store.user_for_session(token) if token else None
        if not user:
            return _openai_error("ZLY 登录已失效，请重新登录", status_code=401, error_type="authentication_error", code="invalid_token")

        requested_model = str(payload.get("model") or DSH_CLIENT_MODEL).strip() or DSH_CLIENT_MODEL
        options = _extract_request_options(payload)
        if not options["messages"]:
            return _openai_error("messages 不能为空", status_code=400)
        stream = bool(payload.get("stream"))

        llm = app.state.llm_provider
        available, reason = llm.availability()
        if not available:
            return _openai_error(reason or "大模型服务不可用", status_code=503, error_type="service_unavailable", code="llm_unavailable")

        allowed_models = set(llm.assistant_models()) | {DSH_CLIENT_MODEL}
        if requested_model not in allowed_models:
            return _openai_error(f"未知模型: {requested_model}", status_code=404, error_type="invalid_request_error", code="model_not_found")

        try:
            with caller_scope(user["id"]):
                client, default_model = llm._chat_client()
        except LlmError as error:
            return _openai_error(str(error), status_code=503, error_type="service_unavailable", code="llm_unavailable")
        except Exception as error:  # noqa: BLE001
            logger.exception("dsh chat client init failed")
            return _openai_error(f"大模型配置不可用：{error}", status_code=503, error_type="service_unavailable")

        upstream_model = default_model if requested_model == DSH_CLIENT_MODEL else requested_model

        credits = getattr(app.state, "credits", None)
        if credits is not None:
            try:
                with caller_scope(user["id"]):
                    credits.require_call_balance(user, "llm", _CALL_KIND, model=upstream_model)
            except CreditInsufficientError as error:
                return _openai_error(str(error), status_code=402, error_type="insufficient_quota", code="insufficient_quota")
            except Exception as error:  # noqa: BLE001 - 企业模型策略拒绝等
                return _openai_error(str(error), status_code=403, error_type="permission_error", code="forbidden")

        call_kwargs: dict[str, Any] = {
            "messages": options["messages"],
            "temperature": options["temperature"],
            "max_tokens": options["max_tokens"],
            "reasoning_effort": options["reasoning_effort"],
            "thinking_enabled": options["thinking_enabled"],
            "tools": options["tools"],
            "tool_choice": options["tool_choice"],
            "include_usage": True,
            "timeout": (15.0, 240.0),
        }

        if stream:
            return _stream_chat_response(
                app=app,
                user=user,
                client=client,
                requested_model=requested_model,
                upstream_model=upstream_model,
                call_kwargs=call_kwargs,
            )

        try:
            with caller_scope(user["id"]), LlmUsageCollector() as collector:
                result: ChatResult = client.chat_completion_result(
                    options["messages"], upstream_model, stream=False, **{k: v for k, v in call_kwargs.items() if k != "messages"},
                )
        except Exception as error:  # noqa: BLE001
            return _llm_exception_response(error)

        usage = collector.usage() or result.usage
        _consume_credits(app, user, usage, upstream_model)
        message: dict[str, Any] = {"role": "assistant", "content": result.content or None}
        if result.tool_calls:
            message["tool_calls"] = result.tool_calls
            finish_reason = "tool_calls"
        else:
            message["content"] = result.content
            finish_reason = result.finish_reason or "stop"
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": requested_model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
            "usage": _map_usage(usage or result.usage),
        }


def _llm_exception_response(error: Exception) -> JSONResponse:
    if isinstance(error, CreditInsufficientError):
        return _openai_error(str(error), status_code=402, error_type="insufficient_quota", code="insufficient_quota")
    if isinstance(error, LlmError):
        message = str(error)
        lowered = message.lower()
        if "余额" in message or "quota" in lowered or "欠费" in message:
            return _openai_error(message, status_code=402, error_type="insufficient_quota", code="insufficient_quota")
        if "限流" in message or "rate" in lowered or "too many" in lowered:
            return _openai_error(message, status_code=429, error_type="rate_limit_error", code="rate_limit_exceeded")
        if "未配置" in message or "不可用" in message or "凭据" in message:
            return _openai_error(message, status_code=503, error_type="service_unavailable", code="llm_unavailable")
        return _openai_error(message, status_code=502, error_type="upstream_error", code="upstream_error")
    logger.exception("dsh chat completion failed", exc_info=error)
    return _openai_error(f"大模型调用失败：{error}", status_code=502, error_type="upstream_error", code="upstream_error")


def _stream_chat_response(
    *,
    app: Any,
    user: dict[str, Any],
    client: Any,
    requested_model: str,
    upstream_model: str,
    call_kwargs: dict[str, Any],
) -> StreamingResponse:
    events: "queue.Queue[tuple[str, Any]]" = queue.Queue()

    def worker() -> None:
        try:
            with caller_scope(user["id"]), LlmUsageCollector() as collector:
                result: ChatResult = client.chat_completion_result(
                    call_kwargs["messages"], upstream_model,
                    stream=True,
                    on_delta=lambda kind, text: events.put(("delta", (kind, text))),
                    **{k: v for k, v in call_kwargs.items() if k not in ("messages",)},
                )
            usage = collector.usage() or result.usage
            _consume_credits(app, user, usage, upstream_model)
            events.put(("done", (result, usage)))
        except Exception as error:  # noqa: BLE001
            events.put(("error", error))

    threading.Thread(target=worker, name=f"dsh-chat-{user.get('id', 'user')}", daemon=True).start()

    def generate() -> Iterator[str]:
        completion_id = f"chatcmpl-{uuid.uuid4().hex}"
        created = int(time.time())
        sent_role = False
        sent_content = False

        def make_chunk(delta: dict[str, Any], finish_reason: str | None = None, usage: dict[str, int] | None = None) -> str:
            nonlocal sent_role
            if delta and not sent_role:
                delta = {"role": "assistant", **delta}
                sent_role = True
            data: dict[str, Any] = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": requested_model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
            }
            if usage is not None:
                data["usage"] = usage
            return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"

        try:
            while True:
                kind, value = events.get()
                if kind == "delta":
                    delta_kind, text = value
                    if not text:
                        continue
                    if delta_kind == "reasoning":
                        yield make_chunk({"reasoning_content": text})
                    else:
                        sent_content = True
                        yield make_chunk({"content": text})
                elif kind == "done":
                    result, usage = value
                    if result.tool_calls:
                        tool_deltas = []
                        for index, call in enumerate(result.tool_calls):
                            function = call.get("function") if isinstance(call.get("function"), dict) else {}
                            tool_deltas.append({
                                "index": index,
                                "id": call.get("id") or f"call_{index}",
                                "type": "function",
                                "function": {
                                    "name": str(function.get("name") or ""),
                                    "arguments": str(function.get("arguments") or "{}"),
                                },
                            })
                        yield make_chunk({"tool_calls": tool_deltas})
                    if not sent_content and result.content:
                        yield make_chunk({"content": result.content})
                    finish_reason = "tool_calls" if result.tool_calls else (result.finish_reason or "stop")
                    mapped_usage = _map_usage(usage or result.usage)
                    yield make_chunk({}, finish_reason=finish_reason, usage=mapped_usage)
                    yield "data: [DONE]\n\n"
                    break
                else:
                    error = value
                    logger.warning("dsh chat stream failed: %s", error)
                    err = {"error": {"message": str(error), "type": _stream_error_type(error)}}
                    yield f"data: {json.dumps(err, ensure_ascii=False)}\n\n"
                    yield "data: [DONE]\n\n"
                    break
        except GeneratorExit:
            return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _stream_error_type(error: Exception) -> str:
    if isinstance(error, CreditInsufficientError):
        return "insufficient_quota"
    if isinstance(error, LlmError):
        message = str(error)
        if "余额" in message or "欠费" in message:
            return "insufficient_quota"
        if "限流" in message:
            return "rate_limit_error"
    return "upstream_error"
