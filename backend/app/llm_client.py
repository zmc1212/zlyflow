from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
import requests

from .internai_catalog import internai_model_free
from .qiniu_catalog import (
    is_qiniu_conatus_model,
    qiniu_model_free,
)
from .zhipu_catalog import (
    is_zhipu_official_base_url,
    zhipu_can_disable_thinking,
    zhipu_model_free,
    zhipu_requires_thinking,
)
from .provider_limits import (
    ProviderLimitBusy,
    get_provider_limits,
    llm_pool_key,
    parse_retry_after,
)

logger = logging.getLogger(__name__)

LLM_CONNECT_TIMEOUT_SECONDS = 20.0
LLM_DIRECTOR_CHAT_TIMEOUT_SECONDS = 300.0
LLM_TEST_TIMEOUT_SECONDS = 90.0
# 提示词润色 / H3 翻译等长生成链路：非流式请求在完整生成前不会有任何字节返回，
# requests 的 read timeout 因此等于整体等待上限。部分聚合网关（如端砚免费通道）
# 对 1800 token 级生成实测超过 150 秒；放宽到 300 秒（与导演台对话路径
# LLM_DIRECTOR_CHAT_TIMEOUT_SECONDS 一致的上限）。
LLM_OPTIMIZE_TIMEOUT_SECONDS = 300.0
LLM_TEST_MAX_TOKENS = 128
LLM_TEST_USER_PROMPT = (
    "你好，你是什么模型？请用一两句话介绍自己，并确认可以正常进行中文对话。"
)

_LLM_STREAM_DELTA: ContextVar[Callable[[str, str], None] | None] = ContextVar(
    "llm_stream_delta",
    default=None,
)
_LLM_STREAM_STATUS: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar(
    "llm_stream_status",
    default=None,
)
_LLM_USAGE_SINK: ContextVar["LlmUsageTotals | None"] = ContextVar(
    "llm_usage_sink",
    default=None,
)
_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_THINK_CLOSE_ALT = "/think"


@dataclass
class LlmUsageTotals:
    """一次业务操作内所有大模型请求的用量合计（含内部多次请求）。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    cache_creation_tokens: int = 0
    requests: int = 0

    def add(self, usage: dict[str, Any] | None) -> None:
        if not usage:
            return
        self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        self.total_tokens += int(usage.get("total_tokens") or 0)
        self.cached_tokens += int(usage.get("cached_tokens") or 0)
        self.cache_creation_tokens += int(usage.get("cache_creation_tokens") or 0)
        self.requests += 1

    def as_dict(self) -> dict[str, int] | None:
        if not self.requests:
            return None
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens or self.prompt_tokens + self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "requests": self.requests,
        }


class LlmUsageCollector:
    """在当前任务上下文中累计大模型 usage；to_thread 会复制 context，累计对象可回读。"""

    def __init__(self) -> None:
        self.totals = LlmUsageTotals()
        self._token = None

    def __enter__(self) -> LlmUsageCollector:
        self._token = _LLM_USAGE_SINK.set(self.totals)
        return self

    def __exit__(self, *args: object) -> None:
        if self._token is not None:
            _LLM_USAGE_SINK.reset(self._token)

    def usage(self) -> dict[str, int] | None:
        return self.totals.as_dict()


def record_llm_usage(usage: dict[str, Any] | None) -> None:
    totals = _LLM_USAGE_SINK.get()
    if totals is not None:
        totals.add(usage)


class LlmStreamHook:
    """Temporarily attach live reasoning/content callbacks for the current task."""

    def __init__(
        self,
        *,
        on_delta: Callable[[str, str], None] | None = None,
        on_status: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._on_delta = on_delta
        self._on_status = on_status
        self._delta_token = None
        self._status_token = None

    def __enter__(self) -> LlmStreamHook:
        self._delta_token = _LLM_STREAM_DELTA.set(self._on_delta)
        self._status_token = _LLM_STREAM_STATUS.set(self._on_status)
        return self

    def __exit__(self, *args: object) -> None:
        if self._delta_token is not None:
            _LLM_STREAM_DELTA.reset(self._delta_token)
        if self._status_token is not None:
            _LLM_STREAM_STATUS.reset(self._status_token)


def emit_llm_stream_status(phase: str, message: str, *, reset: bool = False) -> None:
    hook = _LLM_STREAM_STATUS.get()
    if hook is None:
        return
    hook({"phase": phase, "message": message, "reset": reset})


def _maybe_partial_tag(buffer: str, tag: str) -> bool:
    lowered = buffer.lower()
    for size in range(1, len(tag)):
        if lowered.endswith(tag[:size]):
            return True
    return False


class ThinkStreamSplitter:
    """Split streamed model text into reasoning vs visible content.

    Handles ``<think>…</think>`` and the truncated ``/think`` closer used by
    some relays. Incomplete tags stay buffered across chunks.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._in_think = False

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        if not chunk:
            return []
        self._buffer += chunk
        out: list[tuple[str, str]] = []
        while self._buffer:
            if self._in_think:
                close_at, close_len = self._next_close(self._buffer)
                if close_at < 0:
                    if _maybe_partial_tag(self._buffer, _THINK_CLOSE) or _maybe_partial_tag(self._buffer, _THINK_CLOSE_ALT):
                        keep = max(len(_THINK_CLOSE), len(_THINK_CLOSE_ALT))
                        if len(self._buffer) > keep:
                            out.append(("reasoning", self._buffer[:-keep]))
                            self._buffer = self._buffer[-keep:]
                        break
                    out.append(("reasoning", self._buffer))
                    self._buffer = ""
                    break
                if close_at:
                    out.append(("reasoning", self._buffer[:close_at]))
                self._buffer = self._buffer[close_at + close_len:]
                self._in_think = False
                continue
            open_at = self._buffer.lower().find(_THINK_OPEN)
            if open_at < 0:
                if _maybe_partial_tag(self._buffer, _THINK_OPEN):
                    keep = len(_THINK_OPEN)
                    if len(self._buffer) > keep:
                        out.append(("content", self._buffer[:-keep]))
                        self._buffer = self._buffer[-keep:]
                    break
                out.append(("content", self._buffer))
                self._buffer = ""
                break
            if open_at:
                out.append(("content", self._buffer[:open_at]))
            self._buffer = self._buffer[open_at + len(_THINK_OPEN):]
            self._in_think = True
        return [(kind, text) for kind, text in out if text]

    def flush(self) -> list[tuple[str, str]]:
        if not self._buffer:
            return []
        kind = "reasoning" if self._in_think else "content"
        text = self._buffer
        self._buffer = ""
        return [(kind, text)] if text else []

    @staticmethod
    def _next_close(buffer: str) -> tuple[int, int]:
        lowered = buffer.lower()
        close_at = lowered.find(_THINK_CLOSE)
        alt_at = lowered.find(_THINK_CLOSE_ALT)
        candidates: list[tuple[int, int]] = []
        if close_at >= 0:
            candidates.append((close_at, len(_THINK_CLOSE)))
        if alt_at >= 0:
            candidates.append((alt_at, len(_THINK_CLOSE_ALT)))
        if not candidates:
            return -1, 0
        return min(candidates, key=lambda item: item[0])


class LlmError(RuntimeError):
    def __init__(self, *args: object, raw: str | None = None) -> None:
        super().__init__(*args)
        self.raw = raw


class LlmTemporaryError(LlmError):
    pass


class LlmRateLimitError(LlmError):
    """The local provider gate or upstream rejected this attempt for rate limits."""

    def __init__(self, message: str, *, retry_after: float | None = None, local: bool = False) -> None:
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after)) if retry_after is not None else None
        self.local = bool(local)


class LlmStreamStalled(LlmTemporaryError):
    """The stream stopped delivering content while the connection stayed open."""


class LlmBillingError(LlmError):
    """Upstream refused the call because of quota, arrears, or insufficient balance."""


class LlmBillingRateLimitError(LlmRateLimitError, LlmBillingError):
    """A provider returned HTTP 429 with a billing or account quota error."""


class LlmAuthError(LlmError):
    """Upstream refused the call because the API key is missing, invalid, or forbidden."""


class LlmCapabilityError(LlmError):
    """Upstream rejected one optional request field; the caller may retry without it."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name


@dataclass
class ChatResult:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    finish_reason: str | None = None
    mode: str = "legacy"
    extra: dict[str, Any] = field(default_factory=dict)


_BILLING_HINTS = (
    "余额不足", "余额不够", "账户余额", "额度不足", "配额不足", "欠费", "欠费停用",
    "魔粒不足", "预付费", "费用不足", "请充值", "请先充值",
    "insufficient_quota", "insufficient quota", "insufficient balance",
    "account balance", "arrear", "arrearage", "overdue",
    "payment required", "please recharge", "please top up",
    "not enough fund", "exceeded your current quota", "quota exceeded",
)
_AUTH_HINTS = (
    "invalid api key", "incorrect api key", "invalid_api_key", "invalid token",
    "unauthorized", "authentication", "authentication_error",
    "api key 无效", "token 无效", "权限不足", "凭据无效",
)
_MODEL_HINTS = (
    "model_not_found", "model not found", "does not exist", "unknown model",
    "has no provider supported", "model not exist", "无可用渠道", "未找到模型",
)
_FILTER_HINTS = (
    "content_filter", "content management", "content_policy", "moderation",
    "responsibleai", "unsafe content", "违规", "敏感内容",
)
_SHORT_INPUT_PROBE_HINTS = (
    "illegal short-input",
    "short-input distillation",
    "heartbeat probing",
    "heartbeat probe",
    "distillation or heartbeat",
    "短输入",
    "心跳探测",
)


def looks_like_llm_billing(text: str | None) -> bool:
    return _hint_in(text, _BILLING_HINTS)


def looks_like_llm_auth(text: str | None) -> bool:
    return _hint_in(text, _AUTH_HINTS)


def _hint_in(text: str | None, hints: tuple[str, ...]) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    lowered = raw.lower()
    return any(hint.lower() in lowered for hint in hints)


def looks_like_llm_model_missing(text: str | None) -> bool:
    return _hint_in(text, _MODEL_HINTS)


def looks_like_llm_content_filter(text: str | None) -> bool:
    return _hint_in(text, _FILTER_HINTS)


def looks_like_short_input_probe(text: str | None) -> bool:
    return _hint_in(text, _SHORT_INPUT_PROBE_HINTS)


def looks_like_gateway_timeout(text: str | None, status: int | None = None) -> bool:
    if status == 504:
        return True
    raw = (text or "").strip()
    if not raw:
        return False
    lowered = raw.lower()
    return (
        "gateway time-out" in lowered
        or "gateway timeout" in lowered
        or "504 gateway" in lowered
        or (status in {502, 503} and ("<html" in lowered or "nginx" in lowered))
    )


def append_upstream_log(summary: str, upstream: str | None) -> str:
    snippet = (upstream or "").strip()[:400]
    if not snippet:
        return summary
    if "上游返回" in summary:
        return summary
    return f"{summary}上游返回：{snippet}"


def format_llm_billing_error(*, upstream: str, status: int | None = None, action: str = "对话推理") -> str:
    del action
    http = f"（HTTP {status}）" if status else ""
    return append_upstream_log(
        f"大模型上游余额不足或欠费{http}，请到供应商控制台充值后再试。",
        upstream,
    )


def format_llm_gateway_timeout_error(*, upstream: str = "", status: int | None = None) -> str:
    del upstream
    http = f"（HTTP {status}）" if status else ""
    return (
        f"大模型中转站网关超时{http}。"
        "当前模型写长提示词经常超过中转站等待时间（常见 60 秒）。"
        "请稍后重试，或在管理设置换成响应更快的对话模型。"
    )


def format_llm_short_input_probe_error(*, upstream: str, status: int | None = None) -> str:
    http = f"（HTTP {status}）" if status else ""
    return append_upstream_log(
        f"大模型中转站拦截了过短的探测请求{http}。"
        "拉取模型列表成功只说明目录接口可用，不代表可以对话。"
        "请再点一次「测试连接」。若仍失败，该模型的对话通道可能被上游关闭。",
        upstream,
    )


def summarize_llm_test_reply(reply: str, *, limit: int = 80) -> str:
    snippet = " ".join((reply or "").split())
    if not snippet:
        return "连接成功，模型已正常完成一次创作推理。"
    if len(snippet) > limit:
        snippet = snippet[:limit].rstrip() + "…"
    return f"连接成功，模型已正常完成一次创作推理：{snippet}"


def repair_utf8_mojibake(text: str) -> str:
    """Fix UTF-8 Chinese that was decoded as Latin-1 (classic SSE/text/* default)."""
    raw = text or ""
    if not raw or any("\u3400" <= ch <= "\u9fff" for ch in raw):
        return raw
    try:
        repaired = raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return raw
    if any("\u3400" <= ch <= "\u9fff" for ch in repaired):
        return repaired
    return raw


def _decode_sse_line(raw_line: Any) -> str:
    if raw_line is None:
        return ""
    if isinstance(raw_line, bytes):
        try:
            return raw_line.decode("utf-8")
        except UnicodeDecodeError:
            return repair_utf8_mojibake(raw_line.decode("latin-1", errors="replace"))
    return repair_utf8_mojibake(str(raw_line))


def is_llm_timeout_error(error: BaseException | str) -> bool:
    text = str(error)
    lowered = text.lower()
    return "超时" in text or "timed out" in lowered or "read timeout" in lowered


def normalize_http_timeout(timeout: float | tuple[float, float]) -> tuple[float, float]:
    if isinstance(timeout, (tuple, list)) and len(timeout) >= 2:
        return (float(timeout[0]), float(timeout[1]))
    return (LLM_CONNECT_TIMEOUT_SECONDS, float(timeout))


def _messages_include_media(messages: list[dict[str, Any]]) -> bool:
    """Detect content whose token estimate depends on the provider's media encoder."""
    media_types = {"image", "image_url", "input_image", "video", "video_url", "audio", "audio_url", "input_audio", "file"}

    def contains(value: Any) -> bool:
        if isinstance(value, dict):
            block_type = str(value.get("type") or "").lower()
            if block_type in media_types or media_types.intersection(value):
                return True
            return any(contains(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return any(contains(item) for item in value)
        return False

    return any(contains(message.get("content")) for message in messages if isinstance(message, dict))


def _estimate_text_tokens(payload: dict[str, Any], max_tokens: int) -> int:
    """Use the UTF-8 size of the request as an estimate, including tool schemas."""
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    prompt_tokens = len(encoded)
    return prompt_tokens + max(0, int(max_tokens))


def _actual_total_tokens(usage: Any) -> int | None:
    """Keep an explicit zero distinct from a response that had no usage block."""
    if not isinstance(usage, dict):
        return None
    if "total_tokens" in usage:
        try:
            return max(0, int(usage["total_tokens"]))
        except (TypeError, ValueError):
            return None
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        try:
            return max(0, int(usage.get("prompt_tokens") or 0)) + max(0, int(usage.get("completion_tokens") or 0))
        except (TypeError, ValueError):
            return None
    return None


def _response_status_code(response: requests.Response) -> int:
    value = getattr(response, "status_code", None)
    if isinstance(value, int):
        return value
    return 200 if bool(getattr(response, "ok", False)) else 500


def _response_retry_after(response: requests.Response) -> float | None:
    if _response_status_code(response) != 429:
        return None
    return parse_retry_after(getattr(response, "headers", {}).get("Retry-After"))


def is_upstream_llm_failure(error: BaseException | str) -> bool:
    if isinstance(error, (LlmBillingError, LlmTemporaryError, LlmAuthError, LlmRateLimitError)):
        return True
    text = str(error)
    return (
        looks_like_llm_billing(text)
        or looks_like_llm_auth(text)
        or looks_like_llm_model_missing(text)
        or looks_like_llm_content_filter(text)
        or looks_like_short_input_probe(text)
        or looks_like_gateway_timeout(text)
        or "上游返回" in text
    )


def raise_llm_http_error(
    *, action: str, status: int, upstream: str, retry_after: float | None = None,
) -> None:
    msg = (upstream or "").strip()[:400] or f"HTTP {status}"
    if status == 429:
        if looks_like_llm_billing(msg):
            raise LlmBillingRateLimitError(
                format_llm_billing_error(upstream=msg, status=status, action=action),
                retry_after=retry_after,
            )
        suffix = f"请在 {retry_after:.1f} 秒后重试。" if retry_after is not None else "请稍后重试。"
        raise LlmRateLimitError(
            append_upstream_log(f"大模型服务请求受限（HTTP 429），{suffix}", msg),
            retry_after=retry_after,
        )
    if status == 402 or looks_like_llm_billing(msg):
        raise LlmBillingError(format_llm_billing_error(upstream=msg, status=status, action=action))
    if looks_like_llm_content_filter(msg):
        raise LlmError(append_upstream_log(f"大模型拒绝了本次内容（HTTP {status}），请修改后再试。", msg))
    if looks_like_short_input_probe(msg):
        raise LlmError(format_llm_short_input_probe_error(upstream=msg, status=status))
    if looks_like_gateway_timeout(msg, status):
        raise LlmTemporaryError(format_llm_gateway_timeout_error(upstream=msg, status=status))
    if status in {401, 403} or looks_like_llm_auth(msg):
        detail = f"大模型鉴权失败（HTTP {status}），请检查管理设置中的 API Key。"
        if "令牌" in msg or "验证不正确" in msg:
            detail = f"{detail} {zhipu_auth_hint()}"
        raise LlmAuthError(append_upstream_log(detail, msg))
    if status == 404 or looks_like_llm_model_missing(msg):
        raise LlmError(append_upstream_log(f"大模型服务未找到指定模型（HTTP {status}）。", msg))
    if status in {408, 425} or status >= 500:
        raise LlmTemporaryError(append_upstream_log(
            f"大模型服务{action}暂时不可用（HTTP {status}）。", msg,
        ))
    raise LlmError(append_upstream_log(f"大模型服务{action}失败（HTTP {status}）。", msg))


def _payload_error_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("error", "errors", "error_message", "message", "Message", "err_msg", "msg", "detail"):
        value = payload.get(key)
        if isinstance(value, dict):
            for inner_key in ("message", "msg", "detail", "code", "type"):
                inner = value.get(inner_key)
                if inner and str(inner).strip() and str(inner).lower() not in {"success", "ok"}:
                    return str(inner).strip()
        if isinstance(value, list) and value:
            first = value[0]
            if isinstance(first, dict):
                nested = _payload_error_text(first)
                if nested:
                    return nested
            if isinstance(first, str) and first.strip():
                return first.strip()
        if isinstance(value, str) and value.strip() and value.lower() not in {"success", "ok", "true"}:
            return value.strip()
    code = payload.get("code")
    if code not in (None, 0, "0", 200, "200", "ok", "OK"):
        return str(code).strip()
    return ""


_FREE_WORD = re.compile(r"(?<![a-z])free(?![a-z])", re.I)
_SKIP_FREE_TEXT_KEYS = {
    "description", "intro", "content", "about", "readme", "summary", "detail", "about_the_model",
    "pricing",
}
SILICONFLOW_PLAZA_URL = "https://cloud.siliconflow.cn/open/models"
_PLAZA_MODEL_NAME_RE = re.compile(r'"modelName"\s*:\s*"([^"]+)"')
_PLAZA_PRICE_RE = re.compile(r'"price"\s*:\s*"([^"]+)"')
_PLAZA_STATUS_RE = re.compile(r'"status"\s*:\s*"([^"]+)"')
_PLAZA_HTML_MODEL_RE = re.compile(
    r'text-base">\s*((?:Pro/)?[A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s*<'
)
_PLAZA_FREE_BADGE_RE = re.compile(r">\s*(Free|免费)\s*<", re.I)
_DISABLED_STATUS = {"disable", "disabled", "deprecated", "offline"}


def catalog_provider_key(base_url: str) -> str:
    host = (urlparse(base_url).hostname or "").lower()
    if "siliconflow" in host:
        return "siliconflow"
    if "modelscope" in host:
        return "modelscope"
    if host in {"127.0.0.1", "localhost", "0.0.0.0", "::1"}:
        return "ollama"
    # 端砚 discovery 网关单独识别；chat.intern-ai.org.cn 等旧入口保持 custom 口径。
    if host == "discovery-api.intern-ai.org.cn":
        return "internai"
    if "deepseek.com" in host:
        return "deepseek"
    if "dashscope" in host or "aliyuncs.com" in host:
        return "dashscope"
    if "bigmodel.cn" in host or host.endswith("z.ai") or host == "api.z.ai":
        return "zhipu"
    if host == "qnaigc.com" or host.endswith(".qnaigc.com"):
        return "qiniu"
    return "custom"


def normalize_api_key(api_key: str | None) -> str | None:
    if api_key is None:
        return None
    cleaned = str(api_key).strip()
    if not cleaned:
        return None
    lowered = cleaned.lower()
    if lowered.startswith("bearer "):
        cleaned = cleaned[7:].strip()
    return cleaned or None


def is_zhipu_base_url(base_url: str) -> bool:
    return catalog_provider_key(base_url) == "zhipu"


def is_openai_reasoning_chat_model(model: str) -> bool:
    """GPT-5 / o-series Chat Completions reject temperature and max_tokens."""
    lowered = (model or "").strip().lower()
    if not lowered:
        return False
    if "gpt-5" in lowered:
        return True
    name = lowered.rsplit("/", 1)[-1]
    return name.startswith(("o1", "o3", "o4"))


def looks_like_zhipu_api_key(api_key: str) -> bool:
    cleaned = normalize_api_key(api_key)
    if not cleaned or cleaned.count(".") != 1:
        return False
    key_id, secret = cleaned.split(".", 1)
    return bool(key_id and secret and not cleaned.lower().startswith("sk-"))


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def generate_zhipu_jwt(api_key: str, *, exp_seconds: int = 3600) -> str:
    cleaned = normalize_api_key(api_key)
    if not cleaned:
        raise ValueError("智谱 API Key 不能为空")
    try:
        key_id, secret = cleaned.split(".", 1)
    except ValueError as error:
        raise ValueError("智谱 API Key 格式应为 id.secret") from error
    if not key_id or not secret:
        raise ValueError("智谱 API Key 格式应为 id.secret")
    header = {"alg": "HS256", "sign_type": "SIGN"}
    now_ms = int(round(time.time() * 1000))
    payload = {
        "api_key": key_id,
        "exp": now_ms + exp_seconds * 1000,
        "timestamp": now_ms,
    }
    segments = [
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8")),
        _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8")),
    ]
    signing_input = f"{segments[0]}.{segments[1]}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    segments.append(_b64url(signature))
    return ".".join(segments)


def resolve_openai_bearer_token(*, base_url: str, api_key: str) -> str:
    cleaned = normalize_api_key(api_key)
    if not cleaned:
        raise ValueError("API Key / Token 不能为空")
    if is_zhipu_base_url(base_url) and looks_like_zhipu_api_key(cleaned):
        return generate_zhipu_jwt(cleaned)
    return cleaned


def zhipu_auth_hint() -> str:
    return (
        "若使用智谱 GLM，请到 open.bigmodel.cn 的 API Keys 页面复制完整 Key（格式通常为 id.secret），"
        "不要填入硅基流动 sk- 开头的 Key，也不要粘贴带 Bearer 前缀的字符串。"
    )


def _strings_for_free_label(item: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key, value in item.items():
        if str(key).lower() in _SKIP_FREE_TEXT_KEYS:
            continue
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, list):
            for entry in value:
                if isinstance(entry, str):
                    found.append(entry)
                elif isinstance(entry, dict):
                    found.extend(_strings_for_free_label(entry))
        elif isinstance(value, dict):
            found.extend(_strings_for_free_label(value))
    return found


def item_has_free_label(item: dict[str, Any]) -> bool:
    for text in _strings_for_free_label(item):
        stripped = text.strip()
        if not stripped:
            continue
        lowered = stripped.lower()
        if lowered in {"free", "免费"}:
            return True
        if "免费" in stripped and len(stripped) <= 24:
            return True
        if _FREE_WORD.search(stripped) and len(stripped) <= 80:
            return True
    return False


def parse_siliconflow_plaza_free_ids(html: str) -> set[str]:
    """Read Free / price-0 model IDs from SiliconFlow's public model plaza HTML."""
    if not html or not isinstance(html, str):
        return set()
    text = html.replace('\\"', '"')
    free_ids: set[str] = set()
    paid_ids: set[str] = set()
    matches = list(_PLAZA_MODEL_NAME_RE.finditer(text))
    for index, match in enumerate(matches):
        model_id = match.group(1).strip()
        if not model_id or model_id.lower().startswith("pro/"):
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else min(len(text), match.end() + 4000)
        window = text[match.start():end]
        status = _PLAZA_STATUS_RE.search(window)
        if status and status.group(1).strip().lower() in _DISABLED_STATUS:
            continue
        prices = _PLAZA_PRICE_RE.findall(window)
        if prices:
            if all(item in {"0", "0.0", "0.00"} for item in prices):
                free_ids.add(model_id)
            else:
                paid_ids.add(model_id)
            continue
        if _PLAZA_FREE_BADGE_RE.search(window) or re.search(r'"(Free|免费)"', window):
            free_ids.add(model_id)

    html_matches = list(_PLAZA_HTML_MODEL_RE.finditer(html))
    for index, match in enumerate(html_matches):
        model_id = match.group(1).strip()
        if not model_id or model_id.lower().startswith("pro/"):
            continue
        end = html_matches[index + 1].start() if index + 1 < len(html_matches) else min(len(html), match.end() + 2500)
        card = html[match.start():end]
        if _PLAZA_FREE_BADGE_RE.search(card):
            free_ids.add(model_id)
    return free_ids - paid_ids


def apply_plaza_free_ids(models: list[dict[str, Any]], free_ids: set[str]) -> list[dict[str, Any]]:
    if not free_ids:
        return models
    for row in models:
        if row.get("id") in free_ids and row.get("free") is not False:
            row["free"] = True
    return models


_NON_CHAT_MARKERS = (
    "ocr",
    "bge-",
    "embed",
    "rerank",
    "asr",
    "tts",
    "whisper",
    "sensevoice",
    "kolors",
    "stable-diffusion",
    "flux-1",
    "flux.1",
    "hunyuanvideo",
    "index-tts",
    "indextts",
)


def is_llm_chat_model(model_id: str) -> bool:
    lowered = (model_id or "").strip().lower()
    if not lowered:
        return False
    return not any(marker in lowered for marker in _NON_CHAT_MARKERS)


def filter_llm_catalog_models(models: list[dict[str, Any]], *, provider: str) -> list[dict[str, Any]]:
    if provider != "siliconflow":
        return models
    return [row for row in models if is_llm_chat_model(str(row.get("id") or ""))]


def _model_display_label(item: dict[str, Any], model_id: str) -> str:
    for key in ("display_name", "show_name", "showName", "name", "label"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return model_id


def _to_unit_price(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        amount = float(value)
        return amount if math.isfinite(amount) and amount >= 0 else None
    except (TypeError, ValueError):
        return None


def classify_model_free(item: dict[str, Any], *, provider: str, base_url: str = "") -> bool | None:
    model_id = str(item.get("id") or "").strip()
    if not model_id:
        return None
    if model_id.lower().startswith("pro/"):
        return False
    if provider in {"ollama", "lmstudio"}:
        return True

    pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else None
    input_prices = [_to_unit_price(pricing.get(key)) for key in ("prompt", "input")] if pricing else []
    output_prices = [_to_unit_price(pricing.get(key)) for key in ("completion", "output")] if pricing else []
    flags = [item.get(flag) for flag in ("is_free", "free")]
    if any(amount is not None and amount > 0 for amount in input_prices + output_prices) or any(flag is False for flag in flags):
        return False
    if any(flag is True for flag in flags) or (0 in input_prices and 0 in output_prices):
        return True
    official_free = zhipu_model_free(base_url, model_id)
    if official_free is not None:
        return official_free
    official_free = qiniu_model_free(base_url, model_id)
    if official_free is not None:
        return official_free
    official_free = internai_model_free(base_url, model_id)
    if official_free is not None:
        return official_free
    if item_has_free_label(item):
        return True
    return None


def parse_model_catalog(payload: Any, *, provider: str, free_only: bool, base_url: str = "") -> list[dict[str, Any]]:
    raw_items: list[Any]
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        raw_items = payload["data"]
    elif isinstance(payload, list):
        raw_items = payload
    else:
        raw_items = []

    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        model_id = str(item["id"]).strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        free = classify_model_free(item, provider=provider, base_url=base_url)
        if free_only and free is not True:
            continue
        owned_by = item.get("owned_by")
        models.append({
            "id": model_id,
            "label": _model_display_label(item, model_id),
            "free": free,
            "owned_by": str(owned_by) if owned_by else None,
        })
    models.sort(key=lambda row: (row["free"] is not True, row["id"].lower()))
    return models


SYSTEM_PROMPT_OPTIMIZE_VIDEO = """你是一位顶级的 AI 视频生成提示词专家（精通 MiniMax、Runway、Sora、LTX-Video 等模型）。
你的任务是将用户输入的简短粗糙的视频想法，扩写并优化为高质量、高表现力、电影级质感的提示词。

优化原则：
1. 画面主体与动作：清晰描述主体外观特征、具体动作变化及动态过程。
2. 镜头与运镜：明确景别（特写/中景/全景）与镜头运动方式（缓慢推近、平移跟随、低角度仰拍、航拍俯瞰等）。
3. 光影与色彩：描述光线来源与质感（如晨光侧逆光、丁达尔光效、冷暖对比色调、电影级调色）。
4. 氛围与细节：补充环境动态细节（如微风拂动、粒子漂浮、雨滴水花等）。
5. 结构保留：若原提示词中包含 `<Picture 1>`、`<Picture 2>` 等参考图标记，必须在对应主体位置原样保留这些标记，不得删除或更改序号。
6. 输出格式：直接输出优化后的提示词文本，严禁包含任何前言、解释、分析或 markdown 格式块。输出纯文本。

重要：你不需要也不允许输出任何思考过程、分析过程、推理过程或内心独白。直接输出最终结果即可。"""

SYSTEM_PROMPT_OPTIMIZE_IMAGE = """你是一位顶级的 AI 绘画与图像生成提示词专家（精通 Midjourney、Stable Diffusion、FLUX、GPT-Image 等模型）。
你的任务是将用户输入的简短粗糙的图像创意，优化为具有丰富细节、高审美构图与强烈艺术氛围的高质量提示词。

优化原则：
1. 画面主体：精准刻画主体的形态、材质、服饰、姿态与神情。
2. 构图与视角：明确构图法则（黄金分割、对称构图、主观视角等）与空间景深。
3. 光影与色彩：细化光源方向、光质（柔光、强光、戏剧性高光）与色彩搭配方案。
4. 细节与质感：增强材质纹理细节与环境真实感/艺术质感。
5. 输出格式：直接输出优化后的提示词文本，严禁包含任何前言、解释、分析或 markdown 格式块。输出纯文本。

重要：你不需要也不允许输出任何思考过程、分析过程、推理过程或内心独白。直接输出最终结果即可。"""


SYSTEM_PROMPT_ANALYZE_SUBJECT = """你是影视美术指导。用户会提供一张参考图。
请根据图像本身撰写适合 MiniMax H3 识别的高精度外貌、服饰、材质或空间特征描述，控制在 40 个汉字以内。
只输出描述本身，不要前言、标题或 markdown。"""

SYSTEM_PROMPT_REVERSE_VIDEO = """你是 MiniMax H3 视频提示词专家。用户会提供一张参考图（可能是剧照、截图或 AI 生成的画面）。
请反推这张画面“如果要用 AI 视频模型重新生成，最可能使用什么提示词”，不要评价图片、不要描述图片本身，直接写出可复用的创作提示词。
中文提示词要求：
1. 画面主体与外观：主体身份、外貌服饰、表情动作，只写图中可见内容，忽略字幕、水印、Logo。
2. 动作与运镜：给出适合 5 秒短片的主体动作和镜头语言（景别、推拉摇移等）。
3. 光影与氛围：光线来源与质感、色调、环境氛围。
4. 控制在 200 字以内，一段成文，不要分点、不要标题。
英文提示词要求：把同样的内容写成一句符合 MiniMax H3 规范的英文提示词（180 tokens 以内）。
只返回 JSON 对象：{"chinese_prompt": "...", "english_prompt": "..."}，不要 markdown 代码块。"""

SYSTEM_PROMPT_REVERSE_IMAGE = """你是顶级 AI 绘画提示词专家（精通 FLUX、Midjourney、即梦等模型）。用户会提供一张参考图（可能是剧照、截图或 AI 生成的画面）。
请反推这张画面“如果要用 AI 绘图模型重新生成，最可能使用什么提示词”，不要评价图片、不要描述图片本身，直接写出可复用的创作提示词。
中文提示词要求：
1. 画面主体：形态、材质、服饰、姿态与神情，只写图中可见内容，忽略字幕、水印、Logo。
2. 构图与视角：景别、构图法则、透视与景深。
3. 光影与色彩：光源方向与光质、色调与配色、艺术风格。
4. 控制在 200 字以内，一段成文，不要分点、不要标题。
英文提示词要求：把同样的内容写成一句英文绘画提示词（120 tokens 以内）。
只返回 JSON 对象：{"chinese_prompt": "...", "english_prompt": "..."}，不要 markdown 代码块。"""

_TRANSCRIPTION_MIME = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
    ".ogg": "audio/ogg", ".flac": "audio/flac", ".webm": "audio/webm",
}
MAX_TRANSCRIPTION_SEGMENTS = 400
MAX_TRANSCRIPTION_TEXT_CHARS = 400


def _finite_seconds(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result) or result < 0:
        return None
    return round(result, 3)


def normalize_transcription(payload: dict[str, Any]) -> dict[str, Any]:
    """Reduce an OpenAI-style transcription body to timestamped segments.

    Segments without a usable ``start``/``end`` pair are dropped instead of
    invented: word-level timing is not available on this provider, and a
    subtitle without a real boundary is worse than no subtitle.
    """
    raw = payload.get("segments")
    segments: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()[:MAX_TRANSCRIPTION_TEXT_CHARS]
        if not text:
            continue
        start = _finite_seconds(item.get("start", item.get("start_seconds")))
        end = _finite_seconds(item.get("end", item.get("end_seconds")))
        if start is None or end is None or end <= start:
            continue
        segments.append({"start": start, "end": end, "text": text})
        if len(segments) >= MAX_TRANSCRIPTION_SEGMENTS:
            break
    segments.sort(key=lambda segment: (segment["start"], segment["end"]))
    usage = payload.get("usage")
    usage_seconds = None
    if isinstance(usage, dict):
        usage_seconds = _finite_seconds(usage.get("seconds"))
    return {
        "text": str(payload.get("text") or "").strip()[:8000],
        "language": str(payload.get("language") or "").strip()[:32] or None,
        "duration": _finite_seconds(payload.get("duration")),
        "segments": segments,
        "usage_seconds": usage_seconds,
    }


def _token_count(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def normalize_usage(usage: Any) -> dict[str, int]:
    """Flatten OpenAI/DashScope/DeepSeek usage shapes into token counters."""
    if not isinstance(usage, dict):
        return {}
    usage_keys = {
        "prompt_tokens", "input_tokens", "completion_tokens", "output_tokens", "total_tokens",
    }
    prompt = _token_count(usage.get("prompt_tokens", usage.get("input_tokens")))
    completion = _token_count(usage.get("completion_tokens", usage.get("output_tokens")))
    total = _token_count(usage.get("total_tokens")) or prompt + completion
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    cached = _token_count(
        details.get("cached_tokens")
        or usage.get("cached_tokens")
        or usage.get("cache_read_input_tokens")
        or usage.get("prompt_cache_hit_tokens")
    )
    creation = _token_count(
        usage.get("cache_creation_input_tokens")
        or details.get("cache_creation_tokens")
    )
    explicit_zero = any(type(usage.get(key)) in {int, float, str} and usage[key] in (0, "0") for key in usage_keys)
    if not total and not explicit_zero:
        return {}
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_tokens": cached,
        "cache_creation_tokens": creation,
    }


def normalize_tool_calls(items: Any) -> list[dict[str, Any]]:
    """Keep only id/name/arguments; arguments stay a JSON string for replay."""
    calls: list[dict[str, Any]] = []
    for index, item in enumerate(items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str(function.get("name") or item.get("name") or "").strip()
        if not name:
            continue
        arguments = function.get("arguments", item.get("arguments", ""))
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments if arguments is not None else {}, ensure_ascii=False)
        calls.append({
            "id": str(item.get("id") or f"call_{index}"),
            "type": "function",
            "function": {"name": name, "arguments": arguments},
        })
    return calls


def apply_explicit_cache(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mark the tail message so the whole stable prefix becomes a cache prefix.

    DashScope explicit cache reads content blocks with ``cache_control``; the
    marker must live on the last message to cover system prompt plus history.
    """
    cached = [dict(message) for message in messages]
    for index in range(len(cached) - 1, -1, -1):
        # Tool results and tool-call turns must keep plain string content.
        if cached[index].get("role") == "tool" or cached[index].get("tool_calls"):
            continue
        content = cached[index].get("content")
        if isinstance(content, str) and content.strip():
            cached[index]["content"] = [{
                "type": "text",
                "text": content,
                "cache_control": {"type": "ephemeral"},
            }]
            return cached
        if isinstance(content, list) and content:
            blocks = [dict(block) if isinstance(block, dict) else block for block in content]
            last = blocks[-1]
            if isinstance(last, dict):
                blocks[-1] = {**last, "cache_control": {"type": "ephemeral"}}
                cached[index]["content"] = blocks
                return cached
    return cached


_CAPABILITY_FIELD_HINTS: dict[str, tuple[str, ...]] = {
    "response_format": ("response_format", "response format", "json_schema", "json schema"),
    "tools": ("tool_choice", "tools", "function calling", "functions are not supported", "does not support tool"),
    "enable_search": ("enable_search",),
    "cache_control": ("cache_control", "cache control", "ephemeral"),
    "stream_options": ("stream_options", "include_usage"),
}


def capability_rejection_field(status: int, upstream: str, optional_fields: set[str]) -> str | None:
    if status not in {400, 404, 422} or not optional_fields:
        return None
    lowered = (upstream or "").lower()
    for field_name in ("stream_options", "cache_control", "enable_search", "response_format", "tools"):
        if field_name not in optional_fields:
            continue
        if any(hint in lowered for hint in _CAPABILITY_FIELD_HINTS[field_name]):
            return field_name
    return None


class OpenAICompatibleClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = normalize_api_key(api_key) or api_key
        self.session = session or requests.Session()

    @property
    def headers(self) -> dict[str, str]:
        bearer = resolve_openai_bearer_token(base_url=self.base_url, api_key=self.api_key)
        return {
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
        }

    def _acquire_call_permit(
        self,
        payload: dict[str, Any],
        model: str,
        max_tokens: int,
    ) -> tuple[Any, str, Any] | None:
        manager = get_provider_limits()
        if manager is None:
            return None
        pool = llm_pool_key(self.base_url)
        # Media requests share the endpoint's RPM/concurrency budget with text,
        # but their multimodal token accounting is provider-specific and is not
        # reserved against the text TPM policy.
        tokens = 0 if _messages_include_media(payload["messages"]) else _estimate_text_tokens(payload, max_tokens)
        try:
            permit = manager.acquire(
                pool,
                "llm",
                model,
                "call",
                tokens=tokens,
                timeout=2.0,
            )
        except ProviderLimitBusy as error:
            retry_after = max(0.0, float(error.retry_after))
            raise LlmRateLimitError(
                f"大模型请求暂时达到本地限流上限（{error.reason}），请稍后重试。",
                retry_after=retry_after,
                local=True,
            ) from error
        return manager, pool, permit

    @staticmethod
    def _finish_call_permit(
        context: tuple[Any, str, Any] | None,
        *,
        model: str,
        actual_tokens: int | None,
        outcome: str,
        retry_after: float | None = None,
    ) -> None:
        if context is None:
            return
        manager, pool, permit = context
        try:
            manager.note_result(
                pool,
                "llm",
                model,
                "call",
                outcome=outcome,
                retry_after=retry_after,
            )
        finally:
            permit.finish(actual_tokens)

    def _json(self, response: requests.Response, action: str) -> dict[str, Any]:
        status = _response_status_code(response)
        if status >= 400:
            payload: dict[str, Any] | None = None
            try:
                parsed = response.json()
                payload = parsed if isinstance(parsed, dict) else None
            except Exception:
                payload = None
            msg = _payload_error_text(payload) or (response.text or "").strip()[:400] or f"HTTP {response.status_code}"
            retry_after = _response_retry_after(response)
            raise_llm_http_error(
                action=action,
                status=status,
                upstream=msg,
                retry_after=retry_after,
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise LlmError(f"大模型服务 {action} 返回了无效 JSON 响应") from error
        if not isinstance(payload, dict):
            raise LlmError(f"大模型服务 {action} 返回格式异常")
        return payload

    def list_models(self, timeout: float = 10.0) -> list[str]:
        url = f"{self.base_url}/models"
        try:
            response = self.session.get(url, headers=self.headers, timeout=timeout)
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict) and "data" in data and isinstance(data["data"], list):
                    return [str(item["id"]) for item in data["data"] if isinstance(item, dict) and "id" in item]
        except Exception:
            logger.debug("拉取模型列表失败：%s", url, exc_info=True)
        return []

    def list_model_catalog(self, *, free_only: bool = False, timeout: float = 15.0) -> dict[str, Any]:
        provider = catalog_provider_key(self.base_url)
        url = f"{self.base_url}/models"
        params = {"sub_type": "chat"} if provider == "siliconflow" else None
        try:
            response = self.session.get(url, headers=self.headers, params=params, timeout=timeout)
        except requests.exceptions.RequestException as exc:
            raise LlmTemporaryError(f"无法拉取模型目录：{exc}") from exc
        if response.status_code >= 400:
            payload: dict[str, Any] | None = None
            try:
                parsed = response.json()
                payload = parsed if isinstance(parsed, dict) else None
            except Exception:
                payload = None
            msg = _payload_error_text(payload) or (response.text or "").strip()[:400] or f"HTTP {response.status_code}"
            raise_llm_http_error(
                action="拉取模型目录",
                status=_response_status_code(response),
                upstream=msg,
                retry_after=_response_retry_after(response),
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise LlmError("模型目录返回了无效 JSON") from error
        models = parse_model_catalog(payload, provider=provider, free_only=False, base_url=self.base_url)
        plaza_ok = False
        if provider == "siliconflow":
            plaza_ids = self._fetch_siliconflow_plaza_free_ids(timeout=timeout)
            plaza_ok = plaza_ids is not None
            apply_plaza_free_ids(models, plaza_ids or set())
            models = filter_llm_catalog_models(models, provider=provider)
        if free_only:
            models = [row for row in models if row.get("free") is True]
            models.sort(key=lambda row: (row["free"] is not True, row["id"].lower()))
        message = None if models else "上游未返回可用模型。"
        if free_only and not models:
            if provider == "siliconflow" and plaza_ok:
                message = "官方 /v1/models 不含 Free 字段。已对照模型广场价格为 0 的条目，但当前账号目录中没有可调用的免费模型。"
            elif provider == "siliconflow":
                message = "官方 /v1/models 不含 Free 字段，且无法读取硅基流动模型广场。请稍后重试，或手动填写 Qwen/Qwen2.5-7B-Instruct。"
            else:
                message = "上游完整目录中没有带 Free / 免费 标记的模型。"
        return {
            "models": models,
            "provider": provider,
            "free_only": free_only,
            "message": message,
        }

    def _fetch_siliconflow_plaza_free_ids(self, *, timeout: float) -> set[str] | None:
        try:
            response = self.session.get(
                SILICONFLOW_PLAZA_URL,
                headers={"User-Agent": "ZLY-AI-Video-Studio"},
                timeout=max(timeout, 20.0),
            )
        except requests.exceptions.RequestException:
            return None
        if response.status_code >= 400:
            return None
        html = response.text if isinstance(getattr(response, "text", None), str) else ""
        if not html:
            return None
        free_ids = parse_siliconflow_plaza_free_ids(html)
        if not free_ids:
            unescaped = html.replace('\\"', '"')
            if not _PLAZA_MODEL_NAME_RE.search(unescaped) and not _PLAZA_HTML_MODEL_RE.search(html):
                return None
        return free_ids

    def chat_completion(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        timeout: float | tuple[float, float] = 60.0,
        stream: bool = False,
        on_chunk: Callable[[str], None] | None = None,
        on_delta: Callable[[str, str], None] | None = None,
        reasoning_effort: str | None = None,
        thinking_enabled: bool | None = None,
        stream_idle_timeout: float | None = None,
        stream_total_timeout: float | None = None,
    ) -> str:
        return self.chat_completion_result(
            messages,
            model,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            stream=stream,
            on_chunk=on_chunk,
            on_delta=on_delta,
            reasoning_effort=reasoning_effort,
            thinking_enabled=thinking_enabled,
            stream_idle_timeout=stream_idle_timeout,
            stream_total_timeout=stream_total_timeout,
        ).content

    def chat_completion_result(
        self,
        messages: list[dict[str, Any]],
        model: str,
        *,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        timeout: float | tuple[float, float] = 60.0,
        stream: bool = False,
        on_chunk: Callable[[str], None] | None = None,
        on_delta: Callable[[str, str], None] | None = None,
        reasoning_effort: str | None = None,
        thinking_enabled: bool | None = None,
        stream_idle_timeout: float | None = None,
        stream_total_timeout: float | None = None,
        response_format: dict[str, Any] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        enable_search: bool = False,
        cache_control: bool = False,
        include_usage: bool = False,
    ) -> ChatResult:
        """OpenAI-compatible chat call with optional native tools, JSON mode,
        prompt cache and web search.  ``chat_completion`` remains the text-only
        wrapper used by every pre-existing caller."""
        url = f"{self.base_url}/chat/completions"
        connect_timeout, read_timeout = normalize_http_timeout(timeout)
        if cache_control:
            messages = apply_explicit_cache(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if is_openai_reasoning_chat_model(model):
            # 官方 GPT-5 / o 系列不接受 temperature、max_tokens；中转站常把这类 400
            # 包装成 short-input / heartbeat probing。
            payload["max_completion_tokens"] = max_tokens
            if reasoning_effort:
                payload["reasoning_effort"] = reasoning_effort
        else:
            official_zhipu = is_zhipu_official_base_url(self.base_url)
            if not official_zhipu or temperature > 0:
                payload["temperature"] = temperature
            payload["max_tokens"] = max_tokens
            payload.update(self._thinking_control_fields(model, self.base_url))
            if official_zhipu:
                if thinking_enabled is not None and zhipu_can_disable_thinking(model):
                    payload["thinking"] = {"type": "enabled" if thinking_enabled else "disabled"}
                if reasoning_effort and model.lower().startswith("glm-5.3"):
                    payload["reasoning_effort"] = reasoning_effort
            if is_qiniu_conatus_model(self.base_url, model) and thinking_enabled is not None:
                payload["thinking"] = {"type": "enabled" if thinking_enabled else "disabled"}
        if response_format:
            payload["response_format"] = response_format
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if enable_search:
            payload["enable_search"] = True
        if stream:
            payload["stream"] = True
            if include_usage:
                payload["stream_options"] = {"include_usage": True}
        optional_fields = {
            name
            for name, enabled in (
                ("response_format", bool(response_format)),
                ("tools", bool(tools)),
                ("enable_search", enable_search),
                ("cache_control", cache_control),
                ("stream_options", bool(stream and include_usage)),
            )
            if enabled
        }
        permit_context = self._acquire_call_permit(payload, model, max_tokens)
        response: requests.Response | None = None
        actual_tokens: int | None = None
        outcome = "error"
        retry_after: float | None = None
        try:
            try:
                response = self.session.post(
                    url,
                    headers=self.headers,
                    json=payload,
                    timeout=(connect_timeout, read_timeout),
                    stream=stream,
                )
            except requests.exceptions.ConnectTimeout as exc:
                raise LlmTemporaryError(
                    f"无法在 {connect_timeout:.0f} 秒内连上大模型服务 {self.base_url}。"
                ) from exc
            except requests.exceptions.Timeout as exc:
                raise LlmTemporaryError(
                    f"请求大模型服务超时（等待 {read_timeout:.0f} 秒仍无响应）。"
                    "模型可能仍在生成或首次装入显存，请稍后重试。"
                ) from exc
            except requests.exceptions.ConnectionError as exc:
                raise LlmTemporaryError(f"无法连接大模型服务 {self.base_url}：{exc}") from exc
            except requests.exceptions.RequestException as exc:
                raise LlmTemporaryError(f"请求大模型服务异常：{exc}") from exc

            response_status = _response_status_code(response)
            if response_status >= 400 and optional_fields:
                try:
                    upstream = (response.text or "").strip()[:400]
                except Exception:
                    upstream = ""
                field_name = capability_rejection_field(response_status, upstream, optional_fields)
                if field_name:
                    raise LlmCapabilityError(
                        field_name,
                        append_upstream_log(
                            f"大模型拒绝了可选能力 {field_name}（HTTP {response_status}）。",
                            upstream,
                        ),
                    )

            try:
                if stream:
                    result = self._read_chat_completion_result(
                        response,
                        stream=True,
                        on_chunk=on_chunk,
                        on_delta=on_delta or _LLM_STREAM_DELTA.get(),
                        read_timeout=read_timeout,
                        stream_idle_timeout=stream_idle_timeout,
                        stream_total_timeout=stream_total_timeout,
                        include_usage=include_usage,
                    )
                else:
                    result = self._extract_chat_result(self._json(response, "对话推理"))
            except LlmError as error:
                err_text = str(error)
                if "has no provider supported" in err_text or "not found" in err_text.lower():
                    available_models = self.list_models()
                    if available_models:
                        top_models = ", ".join(available_models[:6])
                        raise LlmError(
                            f"模型 '{model}' 当前平台未开放或不支持直接推理。平台当前开放可用模型推荐：{top_models}"
                        ) from error
                raise

            result.content = self._strip_thinking(result.content)
            result.mode = "native" if tools else "legacy"
            actual_tokens = _actual_total_tokens(result.usage)
            record_llm_usage(result.usage)
            if not result.content and not result.tool_calls:
                raise LlmError("大模型返回的内容为空")
            outcome = "ok"
            return result
        except LlmRateLimitError as error:
            retry_after = error.retry_after
            outcome = "rate_limited"
            raise
        finally:
            try:
                if response is not None:
                    response.close()
            finally:
                self._finish_call_permit(
                    permit_context,
                    model=model,
                    actual_tokens=actual_tokens,
                    outcome=outcome,
                    retry_after=retry_after,
                )

    def _read_chat_completion_result(
        self,
        response: requests.Response,
        *,
        stream: bool,
        on_chunk: Callable[[str], None] | None = None,
        on_delta: Callable[[str, str], None] | None = None,
        read_timeout: float | None = None,
        stream_idle_timeout: float | None = None,
        stream_total_timeout: float | None = None,
        include_usage: bool = False,
    ) -> ChatResult:
        if _response_status_code(response) >= 400:
            return self._extract_chat_result(self._json(response, "对话推理"))
        content_type = str(response.headers.get("Content-Type") or "").lower()
        if stream and "json" in content_type and "event-stream" not in content_type:
            return self._extract_chat_result(self._json(response, "对话推理"))
        if stream:
            try:
                response.encoding = "utf-8"
                return self._read_sse_chat_result(
                    response,
                    on_chunk=on_chunk,
                    on_delta=on_delta,
                    stream_idle_timeout=stream_idle_timeout,
                    stream_total_timeout=stream_total_timeout,
                    include_usage=include_usage,
                )
            except requests.exceptions.RequestException as exc:
                # urllib3 wraps a streaming ReadTimeoutError in ConnectionError
                # after the response headers have already been received.  Treat
                # that shape exactly like a normal requests Timeout instead of
                # leaking it past the LLM error boundary.
                if isinstance(exc, requests.exceptions.Timeout) or is_llm_timeout_error(exc):
                    raise LlmTemporaryError(
                        (
                            f"请求大模型服务超时（等待 {read_timeout:.0f} 秒仍无响应）。"
                            if read_timeout is not None
                            else "请求大模型服务超时（等待过程中上游停止返回）。"
                        ) + "模型可能仍在生成或首次装入显存，请稍后重试。"
                    ) from exc
                raise LlmTemporaryError(f"读取大模型流式响应失败：{exc}") from exc
            finally:
                response.close()
        return self._extract_chat_result(self._json(response, "对话推理"))

    def _read_sse_chat_result(
        self,
        response: requests.Response,
        on_chunk: Callable[[str], None] | None = None,
        on_delta: Callable[[str, str], None] | None = None,
        *,
        stream_idle_timeout: float | None = None,
        stream_total_timeout: float | None = None,
        include_usage: bool = False,
    ) -> ChatResult:
        pieces: list[str] = []
        tool_slots: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        search_info: dict[str, Any] | None = None
        finish_reason: str | None = None
        last_emit = 0.0
        last_n = 0
        splitter = ThinkStreamSplitter()
        delta_hook = on_delta or _LLM_STREAM_DELTA.get()

        def notify(force: bool = False) -> None:
            nonlocal last_emit, last_n
            if not on_chunk or not pieces:
                return
            text = "".join(pieces)
            n = len(text)
            now = time.monotonic()
            if not force and last_n > 0 and now - last_emit < 1.5 and n - last_n < 400:
                return
            last_emit = now
            last_n = n
            on_chunk(text)

        def emit_parts(parts: list[tuple[str, str]]) -> None:
            for kind, piece in parts:
                if not piece:
                    continue
                if delta_hook is not None:
                    delta_hook(kind, piece)
                if kind == "content":
                    pieces.append(piece)
                    notify()

        # A provider can finish the answer and then leave the SSE connection
        # open without sending [DONE].  The read timeout never fires in that
        # case, so watch actual content activity and close the socket ourselves.
        started = time.monotonic()
        last_activity = [started]
        stalled = threading.Event()
        stall_reason = ["idle"]
        # With include_usage the usage chunk arrives right after finish_reason;
        # give it a short grace window instead of waiting for [DONE].
        post_finish_deadline: list[float | None] = [None]
        stop_watchdog = threading.Event()
        watchdog: threading.Thread | None = None

        def watch_stream() -> None:
            while not stop_watchdog.wait(0.25):
                now = time.monotonic()
                deadline = post_finish_deadline[0]
                if deadline is not None and now >= deadline:
                    stall_reason[0] = "post_finish"
                    stalled.set()
                    response.close()
                    return
                if stream_total_timeout is not None and now - started >= stream_total_timeout:
                    stall_reason[0] = "total"
                    stalled.set()
                    response.close()
                    return
                if stream_idle_timeout is not None and now - last_activity[0] >= stream_idle_timeout:
                    stall_reason[0] = "idle"
                    stalled.set()
                    response.close()
                    return

        def stalled_error() -> LlmStreamStalled:
            if stall_reason[0] == "total":
                return LlmStreamStalled(
                    f"大模型流式响应持续超过 {stream_total_timeout:.0f} 秒仍未结束，已中断读取。"
                )
            return LlmStreamStalled(
                f"大模型流式响应已超过 {stream_idle_timeout:.0f} 秒没有返回新内容，已中断读取；"
                "将改用非流式请求重试。"
            )

        if stream_idle_timeout is not None or stream_total_timeout is not None or include_usage:
            watchdog = threading.Thread(target=watch_stream, name="llm-stream-watchdog", daemon=True)
            watchdog.start()
        try:
            try:
                for raw_line in response.iter_lines(decode_unicode=False):
                    if raw_line is None:
                        continue
                    line = _decode_sse_line(raw_line)
                    text = line.strip()
                    if not text or text.startswith(":"):
                        continue
                    if text.startswith("event:"):
                        continue
                    payload_text = text[5:].strip() if text.startswith("data:") else text
                    if payload_text == "[DONE]":
                        break
                    if not payload_text.startswith("{") and not payload_text.startswith("["):
                        continue
                    try:
                        data = json.loads(payload_text)
                    except ValueError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    self._raise_if_embedded_stream_error(data)
                    reasoning, content = self._stream_delta_parts(data)
                    if reasoning:
                        last_activity[0] = time.monotonic()
                        if delta_hook is not None:
                            delta_hook("reasoning", reasoning)
                    if content:
                        last_activity[0] = time.monotonic()
                        emit_parts(splitter.feed(content))
                    output = data.get("output") if isinstance(data.get("output"), dict) else {}
                    choices = data.get("choices")
                    if not isinstance(choices, list) or not choices:
                        choices = output.get("choices")
                    finished = False
                    if isinstance(choices, list) and choices:
                        first = choices[0] if isinstance(choices[0], dict) else {}
                        delta = first.get("delta") if isinstance(first.get("delta"), dict) else {}
                        self._merge_tool_call_deltas(tool_slots, delta.get("tool_calls"))
                        message = first.get("message") if isinstance(first.get("message"), dict) else {}
                        self._merge_tool_call_deltas(tool_slots, message.get("tool_calls"))
                        if first.get("finish_reason"):
                            finish_reason = str(first["finish_reason"])
                            finished = True
                    usage_raw = data.get("usage") if isinstance(data.get("usage"), dict) else output.get("usage")
                    if isinstance(usage_raw, dict):
                        usage = usage_raw
                        last_activity[0] = time.monotonic()
                    candidate_info = data.get("search_info") if isinstance(data.get("search_info"), dict) else output.get("search_info")
                    if isinstance(candidate_info, dict):
                        search_info = candidate_info
                    if finished:
                        if not include_usage:
                            break
                        if usage:
                            break
                        post_finish_deadline[0] = time.monotonic() + 2.0
            except Exception as exc:
                if stalled.is_set() and stall_reason[0] != "post_finish":
                    raise stalled_error() from exc
                if not stalled.is_set():
                    raise
        finally:
            stop_watchdog.set()
            if watchdog is not None:
                watchdog.join(timeout=1)
        if stalled.is_set() and stall_reason[0] != "post_finish":
            raise stalled_error()
        emit_parts(splitter.flush())
        notify(force=True)
        tool_calls = [slot for _, slot in sorted(tool_slots.items())]
        for index, call in enumerate(tool_calls):
            if not call.get("id"):
                call["id"] = f"call_{index}"
        return ChatResult(
            content="".join(pieces),
            tool_calls=tool_calls,
            usage=normalize_usage(usage),
            finish_reason=finish_reason,
            extra={"search_info": search_info} if isinstance(search_info, dict) else {},
        )

    @staticmethod
    def _merge_tool_call_deltas(slots: dict[int, dict[str, Any]], items: Any) -> None:
        if not isinstance(items, list):
            return
        for position, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            try:
                index = int(item.get("index", position))
            except (TypeError, ValueError):
                index = position
            slot = slots.setdefault(
                index,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if item.get("id"):
                slot["id"] = str(item["id"])
            function = item.get("function")
            if not isinstance(function, dict):
                continue
            if function.get("name"):
                slot["function"]["name"] += str(function["name"])
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                slot["function"]["arguments"] += arguments
            elif isinstance(arguments, dict):
                slot["function"]["arguments"] += json.dumps(arguments, ensure_ascii=False)

    def _raise_if_embedded_stream_error(self, data: dict[str, Any]) -> None:
        embedded_error = _payload_error_text(data)
        if not embedded_error:
            return
        if looks_like_llm_billing(embedded_error):
            raise LlmBillingError(format_llm_billing_error(upstream=embedded_error, action="对话推理"))
        if looks_like_llm_auth(embedded_error):
            raise LlmAuthError(append_upstream_log("大模型鉴权失败，请检查管理设置中的 API Key。", embedded_error))
        if looks_like_llm_content_filter(embedded_error):
            raise LlmError(append_upstream_log("大模型拒绝了本次内容，请修改后再试。", embedded_error))
        if looks_like_short_input_probe(embedded_error):
            raise LlmError(format_llm_short_input_probe_error(upstream=embedded_error))
        raise LlmError(append_upstream_log("大模型返回错误。", embedded_error))

    @staticmethod
    def _coerce_stream_text(value: Any) -> str:
        if value is None or isinstance(value, (bool, int, float)):
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            return str(value.get("content") or value.get("text") or "")
        if isinstance(value, list):
            parts = [OpenAICompatibleClient._coerce_stream_text(item) for item in value]
            return "".join(part for part in parts if part)
        return str(value)

    @classmethod
    def _stream_delta_parts(cls, data: dict[str, Any]) -> tuple[str, str]:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return "", ""
        first = choices[0]
        if not isinstance(first, dict):
            return "", ""
        delta = first.get("delta")
        if not isinstance(delta, dict):
            delta = {}
        reasoning = "".join(
            cls._coerce_stream_text(delta.get(key))
            for key in ("reasoning_content", "reasoning", "thinking")
        )
        content = cls._coerce_stream_text(delta.get("content"))
        if not content:
            message = first.get("message")
            if isinstance(message, dict):
                if not reasoning:
                    reasoning = "".join(
                        cls._coerce_stream_text(message.get(key))
                        for key in ("reasoning_content", "reasoning", "thinking")
                    )
                content = cls._coerce_stream_text(message.get("content"))
            if not content:
                content = cls._coerce_stream_text(first.get("text"))
        return reasoning, content

    @staticmethod
    def _thinking_control_fields(model: str, base_url: str = "") -> dict[str, Any]:
        """仅向已知支持切换的模型发送思考控制，固定 Thinking/VL 版本保留其默认模式。"""
        lowered = (model or "").strip().lower()
        official_aliases = {"deepseek-chat", "deepseek-reasoner", "deepseek-v4-flash", "deepseek-v4-pro"}
        if "deepseek" in lowered and ("v4" in lowered or lowered in official_aliases):
            return {"thinking": {"type": "disabled"}}
        # 七牛 conatus 限时免费模型使用智谱式 thinking.type 协议（兼容环境验证过）。
        # 结构化创作任务默认关闭思考，避免思考内容挤占输出预算。
        if is_qiniu_conatus_model(base_url, lowered):
            return {"thinking": {"type": "disabled"}}
        # 原版 Qwen3 是混合推理模型；VL、Thinking、Instruct-2507 等独立版本
        # 不支持同一开关，不能因为名称包含 Qwen 就发送 enable_thinking。
        if re.search(r"(?:^|/)qwen3-\d+(?:\.\d+)?b(?:-a\d+b)?(?:-fp8)?(?::[\w.-]+)?$", lowered):
            return {"enable_thinking": False}
        return {}

    @staticmethod
    def _strip_thinking(text: str) -> str:
        """清洗推理模型在 content 中混入的思考过程。

        处理以下已知格式：
        1. <think>…</think> 标签块（Qwen3 / DeepSeek 等）
        2. /think 截断标记（部分平台将 </think> 替换为 /think）
        3. 思考块结束后的空白
        """
        if not text:
            return text

        # 1. 去掉 <think>…</think> 完整块（可能多个，允许跨行）
        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE)

        # 2. 去掉 /think 截断标记及其之前的所有内容（部分平台格式）
        if "/think" in cleaned.lower():
            parts = re.split(r"/think", cleaned, maxsplit=1, flags=re.IGNORECASE)
            if len(parts) == 2:
                cleaned = parts[1]

        # 3. 去掉未被标签包裹但以「用户提供的是」「我需要」「让我」等中文推理前缀开头的段落
        #    策略：若整体内容以 <think> 开头但没有闭合标签，取最后一个空行之后的部分
        if cleaned.strip().startswith("<think"):
            # 未闭合的思考块，取最后连续非空段落
            paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
            if paragraphs:
                cleaned = paragraphs[-1]

        return cleaned.strip()

    def _extract_chat_result(self, data: dict[str, Any]) -> ChatResult:
        embedded_error = _payload_error_text(data)
        if looks_like_llm_billing(embedded_error):
            raise LlmBillingError(format_llm_billing_error(upstream=embedded_error, action="对话推理"))
        if looks_like_short_input_probe(embedded_error):
            raise LlmError(format_llm_short_input_probe_error(upstream=embedded_error))

        output = data.get("output") if isinstance(data.get("output"), dict) else {}
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            choices = output.get("choices")
        first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        tool_calls = normalize_tool_calls(
            message.get("tool_calls") or first.get("tool_calls") or output.get("tool_calls")
        )
        content = ""
        for candidate in (
            message.get("content"),
            first.get("text"),
            output.get("text"),
            data.get("response"),
            data.get("result"),
        ):
            text = candidate if isinstance(candidate, str) else self._coerce_stream_text(candidate)
            if text and text.strip():
                content = text.strip()
                break
        if not content and not tool_calls:
            content = self._extract_response_content(data)
        usage_raw = data.get("usage") if isinstance(data.get("usage"), dict) else output.get("usage")
        search_info = data.get("search_info") if isinstance(data.get("search_info"), dict) else output.get("search_info")
        finish_reason = first.get("finish_reason") or output.get("finish_reason")
        return ChatResult(
            content=content,
            tool_calls=tool_calls,
            usage=normalize_usage(usage_raw),
            finish_reason=str(finish_reason) if finish_reason else None,
            extra={"search_info": search_info} if isinstance(search_info, dict) else {},
        )

    def _extract_response_content(self, data: dict[str, Any]) -> str:
        embedded_error = _payload_error_text(data)
        if looks_like_llm_billing(embedded_error):
            raise LlmBillingError(format_llm_billing_error(upstream=embedded_error, action="对话推理"))
        if looks_like_short_input_probe(embedded_error):
            raise LlmError(format_llm_short_input_probe_error(upstream=embedded_error))

        # 1. 标准 OpenAI 格式: data["choices"][0]["message"]["content"]
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            first_choice = choices[0]
            if isinstance(first_choice, dict):
                msg = first_choice.get("message")
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if content and str(content).strip():
                        return str(content).strip()
                    # 兼容深度思考/推理模型 (如 DeepSeek R1)
                    reasoning = msg.get("reasoning_content")
                    if reasoning and str(reasoning).strip():
                        return str(reasoning).strip()
                # 兼容 completions 格式: choices[0]["text"]
                if "text" in first_choice and first_choice["text"]:
                    return str(first_choice["text"]).strip()

        # 2. 阿里云 DashScope / ModelScope 任务格式: data["output"]["text"] 或 data["output"]["choices"]
        output = data.get("output")
        if isinstance(output, dict):
            if "text" in output and output["text"]:
                return str(output["text"]).strip()
            nested_choices = output.get("choices")
            if isinstance(nested_choices, list) and nested_choices:
                first_nc = nested_choices[0]
                if isinstance(first_nc, dict):
                    msg = first_nc.get("message")
                    if isinstance(msg, dict) and msg.get("content"):
                        return str(msg["content"]).strip()
                    if "text" in first_nc and first_nc["text"]:
                        return str(first_nc["text"]).strip()

        # 3. 常见直接返回字段: response, result, content, text, generated_text
        for key in ("response", "result", "content", "text", "generated_text"):
            val = data.get(key)
            if val and isinstance(val, str) and val.strip():
                return val.strip()

        # 4. 如果上游在 HTTP 200 中返回了错误对象
        if embedded_error:
            if looks_like_llm_billing(embedded_error):
                raise LlmBillingError(format_llm_billing_error(upstream=embedded_error, action="对话推理"))
            if looks_like_llm_auth(embedded_error):
                raise LlmAuthError(append_upstream_log("大模型鉴权失败，请检查管理设置中的 API Key。", embedded_error))
            if looks_like_short_input_probe(embedded_error):
                raise LlmError(format_llm_short_input_probe_error(upstream=embedded_error))
            raise LlmError(append_upstream_log("大模型返回错误。", embedded_error))

        # 5. 若无法解析，输出清晰响应摘要以便排查
        data_preview = str(data)[:300]
        raise LlmError(f"大模型响应格式不匹配（未找到 choices 或 output 内容）。返回数据：{data_preview}")

    def test_connection(self, model: str, *, timeout: float = LLM_TEST_TIMEOUT_SECONDS) -> str:
        available = self.list_models(timeout=min(8.0, timeout))
        # 智谱 /models 通常只返回文本 GLM，VL 模型（glm-4v-flash 等）不在目录里但仍可调用。
        if available and model not in available and not is_zhipu_base_url(self.base_url):
            sample = ", ".join(available[:8])
            raise LlmError(
                f"服务已连通，但未找到模型 '{model}'。当前可用：{sample}。"
                "请把模型名称改成与 ollama list / 平台目录完全一致。"
            )
        messages = [
            {"role": "user", "content": LLM_TEST_USER_PROMPT},
        ]
        try:
            # 一句略长的身份询问即可；有回复就算连通。GPT-5 测试时关掉思考，避免空等。
            extra: dict[str, Any] = {}
            max_tokens = LLM_TEST_MAX_TOKENS
            if is_openai_reasoning_chat_model(model):
                extra["reasoning_effort"] = "none"
            elif is_zhipu_official_base_url(self.base_url):
                if zhipu_can_disable_thinking(model):
                    extra["thinking_enabled"] = False
                elif zhipu_requires_thinking(model):
                    max_tokens = 4096
                    if model.lower().startswith("glm-5.3"):
                        extra["reasoning_effort"] = "low"
            return self.chat_completion(
                messages,
                model=model,
                temperature=0.7,
                max_tokens=max_tokens,
                timeout=timeout,
                **extra,
            )
        except LlmTemporaryError as error:
            if is_llm_timeout_error(error):
                seconds = int(timeout if not isinstance(timeout, tuple) else timeout[-1])
                raise LlmTemporaryError(
                    f"大模型在 {seconds} 秒内没有返回。"
                    "拉取模型列表成功只说明目录接口可用；测试连接会真实调用当前模型。"
                    "推理模型（如 GPT-5 / DeepSeek-R1）或中转站首字延迟经常需要几十秒。"
                    "若使用 Ollama，通常是模型正在首次加载进显存；请等 `ollama ps` 显示模型已占用 GPU/内存后再点一次测试。"
                    "若视频服务正在占满显卡，可先等其空闲。"
                ) from error
            raise

    def speech(
        self,
        *,
        text: str,
        model: str,
        voice: str,
        response_format: str = "mp3",
        timeout: float = 60.0,
    ) -> bytes:
        url = f"{self.base_url}/audio/speech"
        payload = {
            "model": model,
            "input": text,
            "voice": voice,
            "response_format": response_format,
        }
        try:
            response = self.session.post(url, headers=self.headers, json=payload, timeout=timeout)
        except requests.exceptions.Timeout as exc:
            raise LlmTemporaryError(f"语音合成超时（等待 {timeout:.0f} 秒仍无响应）：{exc}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise LlmTemporaryError(f"无法连接语音合成服务 {self.base_url}：{exc}") from exc
        except requests.exceptions.RequestException as exc:
            raise LlmTemporaryError(f"请求语音合成服务异常：{exc}") from exc
        if response.status_code >= 400:
            payload: dict[str, Any] | None = None
            try:
                parsed = response.json()
                payload = parsed if isinstance(parsed, dict) else None
            except Exception:
                payload = None
            msg = _payload_error_text(payload) or (response.text or "").strip()[:400] or f"HTTP {response.status_code}"
            raise_llm_http_error(
                action="语音合成",
                status=_response_status_code(response),
                upstream=msg,
                retry_after=_response_retry_after(response),
            )
        body = response.content or b""
        if not body:
            raise LlmError("语音合成返回了空音频")
        return body

    def speech_via_chat(
        self,
        *,
        text: str,
        model: str,
        voice: str,
        response_format: str = "mp3",
        instructions: str = "",
        timeout: float = 120.0,
    ) -> bytes:
        """Synthesize through chat/completions and decode base64 audio (MiMo TTS)."""
        url = f"{self.base_url}/chat/completions"
        messages = ([{"role": "user", "content": instructions}] if instructions else []) + [
            {"role": "assistant", "content": text},
        ]
        payload = {
            "model": model,
            "messages": messages,
            "audio": {"format": response_format, "voice": voice},
        }
        try:
            response = self.session.post(url, headers=self.headers, json=payload, timeout=timeout)
        except requests.exceptions.Timeout as exc:
            raise LlmTemporaryError(f"语音合成超时（等待 {timeout:.0f} 秒仍无响应）：{exc}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise LlmTemporaryError(f"无法连接语音合成服务 {self.base_url}：{exc}") from exc
        except requests.exceptions.RequestException as exc:
            raise LlmTemporaryError(f"请求语音合成服务异常：{exc}") from exc
        if response.status_code >= 400:
            upstream: dict[str, Any] | None = None
            try:
                parsed = response.json()
                upstream = parsed if isinstance(parsed, dict) else None
            except Exception:
                upstream = None
            msg = _payload_error_text(upstream) or (response.text or "").strip()[:400] or f"HTTP {response.status_code}"
            raise_llm_http_error(
                action="语音合成",
                status=_response_status_code(response),
                upstream=msg,
                retry_after=_response_retry_after(response),
            )
        try:
            data = response.json()
        except ValueError as error:
            raise LlmError("语音合成返回了无效 JSON 响应") from error
        try:
            encoded = data["choices"][0]["message"]["audio"]["data"]
        except (KeyError, IndexError, TypeError) as error:
            raise LlmError("语音合成响应缺少音频数据") from error
        try:
            audio = base64.b64decode(str(encoded), validate=True)
        except Exception as error:
            raise LlmError("语音合成返回的音频无法解码") from error
        if not audio:
            raise LlmError("语音合成返回了空音频")
        return audio

    def transcribe(
        self,
        *,
        audio_path: "str | Path",
        model: str,
        language: str | None = None,
        timeout: float = 180.0,
    ) -> dict[str, Any]:
        """Transcribe a local audio file and return normalized segments.

        ``verbose_json`` is the only response format that carries per-segment
        timestamps, and word-level timing is never available on this provider,
        so callers must not present word boundaries.
        """
        path = Path(audio_path)
        if not path.is_file():
            raise LlmError("待转写的音频文件不存在")
        size = path.stat().st_size
        if size <= 0:
            raise LlmError("待转写的音频文件为空，请先确认素材带有音轨")
        mime = _TRANSCRIPTION_MIME.get(path.suffix.lower(), "application/octet-stream")
        url = f"{self.base_url}/audio/transcriptions"
        data: dict[str, str] = {"model": model, "response_format": "verbose_json"}
        if language:
            data["language"] = language
        headers = {"Authorization": self.headers["Authorization"]}
        try:
            with path.open("rb") as handle:
                response = self.session.post(
                    url, headers=headers, data=data,
                    files={"file": (path.name, handle, mime)},
                    timeout=(LLM_CONNECT_TIMEOUT_SECONDS, timeout),
                )
        except requests.exceptions.Timeout as exc:
            raise LlmTemporaryError(f"语音转写超时（等待 {timeout:.0f} 秒仍无响应）：{exc}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise LlmTemporaryError(f"无法连接语音转写服务 {self.base_url}：{exc}") from exc
        except requests.exceptions.RequestException as exc:
            raise LlmTemporaryError(f"请求语音转写服务异常：{exc}") from exc
        if response.status_code >= 400:
            parsed: dict[str, Any] | None = None
            try:
                body = response.json()
                parsed = body if isinstance(body, dict) else None
            except Exception:
                parsed = None
            msg = _payload_error_text(parsed) or (response.text or "").strip()[:400] or f"HTTP {response.status_code}"
            raise_llm_http_error(
                action="语音转写",
                status=_response_status_code(response),
                upstream=msg,
                retry_after=_response_retry_after(response),
            )
        try:
            payload = response.json()
        except Exception as exc:
            raise LlmError("语音转写服务返回了无法解析的结果，请稍后重试") from exc
        if not isinstance(payload, dict):
            raise LlmError("语音转写服务返回了无法解析的结果，请稍后重试")
        return normalize_transcription(payload)

    def optimize_prompt(
        self,
        prompt: str,
        *,
        media_type: str = "video",
        workflow_name: str | None = None,
        skill_id: str | None = None,
        skill_pack_id: str | None = None,
        reference_count: int = 0,
        workflow_id: str | None = None,
        model: str,
        reference_mode: str | None = None,
        duration_seconds: float | None = None,
        max_tokens: int = 1800,
    ) -> str:
        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise LlmError("提示词内容不能为空")

        from .llm_minimax_skills import build_h3_system_prompt

        system_instruction = build_h3_system_prompt(
            skill_id=skill_id,
            reference_count=reference_count,
            media_type=media_type,
            workflow_name=workflow_name,
            skill_pack_id=skill_pack_id,
            reference_mode=reference_mode,
            duration_seconds=duration_seconds,
        )
        user_content = f"原始创意需求：{clean_prompt}"
        if workflow_name:
            user_content += f"\n当前工作流名称：{workflow_name}"
        if workflow_id:
            user_content += f"\n当前工作流 ID：{workflow_id}"
        if reference_count > 0:
            user_content += f"\n已上传参考图数量：{reference_count} 张"

        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_content},
        ]
        optimized = self.chat_completion(messages, model=model, temperature=0.7, max_tokens=max_tokens, timeout=LLM_OPTIMIZE_TIMEOUT_SECONDS)
        # 移除模型可能包裹的 markdown 代码块标签（如 ``` 或 ```markdown ）
        if optimized.startswith("```") and optimized.endswith("```"):
            lines = optimized.splitlines()
            if len(lines) >= 3:
                optimized = "\n".join(lines[1:-1]).strip()
        return optimized

    def translate_h3_prompt_to_chinese(
        self, prompt: str, *, model: str, max_tokens: int = 3200,
        field_reminder: list[str] | None = None,
    ) -> str:
        """Translate an English H3 prompt into a Simplified Chinese display version."""
        clean_prompt = prompt.strip()
        if not clean_prompt:
            return ""

        from .llm_minimax_skills import (
            H3_TRANSLATION_FIELD_LABELS,
            build_h3_prompt_chinese_translation_prompt,
            clean_h3_translation_output,
        )

        user_content = clean_prompt
        if field_reminder:
            labels = "、".join(
                f"{field}（{H3_TRANSLATION_FIELD_LABELS.get(field, field)}）"
                for field in field_reminder
            )
            user_content = (
                f"{clean_prompt}\n\n"
                f"【完整性要求】上一次译文遗漏了以下字段：{labels}。"
                "本次必须逐段翻译并完整输出，缺少任何字段都视为失败。"
            )

        translated = self.chat_completion(
            [
                {"role": "system", "content": build_h3_prompt_chinese_translation_prompt()},
                {"role": "user", "content": user_content},
            ],
            model=model,
            temperature=0.2,
            max_tokens=max_tokens,
            timeout=LLM_OPTIMIZE_TIMEOUT_SECONDS,
        )
        blocks = re.findall(r"```[^\n`]*\n?(.*?)```", translated, flags=re.DOTALL)
        if blocks:
            translated = blocks[-1].strip()
        return clean_h3_translation_output(translated)

    def analyze_subject(
        self,
        *,
        image_data_url: str,
        kind: str,
        name: str,
        model: str,
    ) -> str:
        if not image_data_url or not image_data_url.startswith("data:image/"):
            raise LlmError("缺少有效的参考图，无法提取外貌特征")
        kind_label = (kind or "主体").strip() or "主体"
        name_label = (name or kind_label).strip() or kind_label
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT_ANALYZE_SUBJECT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"请描述这个{kind_label}（{name_label}）的外观特征。"},
                    {"type": "image_url", "image_url": {"url": image_data_url}},
                ],
            },
        ]
        description = self.chat_completion(messages, model=model, temperature=0.2, max_tokens=256, timeout=LLM_OPTIMIZE_TIMEOUT_SECONDS)
        if description.startswith("```") and description.endswith("```"):
            lines = description.splitlines()
            if len(lines) >= 3:
                description = "\n".join(lines[1:-1]).strip()
        return description

    def analyze_video_shot(
        self,
        *,
        frames: list[str],
        shot_number: int,
        duration_sec: float,
        art_style: str = "",
        model: str,
    ) -> dict[str, Any]:
        """复刻台拉片：对同一镜头的 1-2 张关键帧反推结构化描述（JSON 契约）。"""
        from .llm_minimax_skills import build_video_shot_analysis_prompt

        if not frames:
            raise LlmError("缺少关键帧，无法进行镜头拉片分析")
        content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    f"镜头序号：{shot_number}；镜头时长约 {max(0.5, duration_sec):.1f} 秒。"
                    + (f"目标整体风格：{art_style}。" if art_style else "")
                    + "请按系统约定输出 JSON。"
                ),
            },
            *[{"type": "image_url", "image_url": {"url": frame}} for frame in frames],
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": build_video_shot_analysis_prompt()},
            {"role": "user", "content": content},
        ]
        raw_reply = self.chat_completion(messages, model=model, temperature=0.2, max_tokens=1024, timeout=90.0)
        clean_text = raw_reply.strip()
        if "```json" in clean_text:
            clean_text = clean_text.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in clean_text:
            clean_text = clean_text.split("```", 1)[1].split("```", 1)[0].strip()
        try:
            payload = json.loads(clean_text)
        except json.JSONDecodeError as error:
            first_brace, last_brace = clean_text.find("{"), clean_text.rfind("}")
            if first_brace == -1 or last_brace <= first_brace:
                raise LlmError(f"镜头拉片结果不是合法 JSON：{error}") from error
            try:
                payload = json.loads(clean_text[first_brace:last_brace + 1])
            except json.JSONDecodeError as nested:
                raise LlmError(f"镜头拉片结果不是合法 JSON：{nested}") from nested
        if not isinstance(payload, dict) or not str(payload.get("promptText") or "").strip():
            raise LlmError("镜头拉片结果缺少 promptText")
        return payload

    def reverse_generation_prompt(
        self,
        *,
        image_data_url: str,
        media_type: str,
        model: str,
        hint: str = "",
    ) -> dict[str, str]:
        """提示词反推：把一张参考图反写成可直接用于生成的中/英文提示词。"""
        if not image_data_url or not image_data_url.startswith("data:image/"):
            raise LlmError("缺少有效的参考图，无法反推提示词")
        media_key = "image" if media_type == "image" else "video"
        system_prompt = SYSTEM_PROMPT_REVERSE_IMAGE if media_key == "image" else SYSTEM_PROMPT_REVERSE_VIDEO
        user_text = "请反推这张参考图的生成提示词，按系统约定输出 JSON。"
        if hint.strip():
            user_text += f"\n用户补充要求：{hint.strip()[:200]}"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": image_data_url}},
                ],
            },
        ]
        raw_reply = self.chat_completion(messages, model=model, temperature=0.4, max_tokens=1024, timeout=LLM_OPTIMIZE_TIMEOUT_SECONDS)
        clean_text = str(raw_reply or "").strip()
        if "```json" in clean_text:
            clean_text = clean_text.split("```json", 1)[1].split("```", 1)[0].strip()
        elif clean_text.startswith("```"):
            clean_text = clean_text.strip("`").strip()
        payload: Any = None
        try:
            payload = json.loads(clean_text)
        except json.JSONDecodeError:
            first_brace, last_brace = clean_text.find("{"), clean_text.rfind("}")
            if first_brace != -1 and last_brace > first_brace:
                try:
                    payload = json.loads(clean_text[first_brace:last_brace + 1])
                except json.JSONDecodeError:
                    payload = None
        if not isinstance(payload, dict):
            raise LlmError("提示词反推结果不是合法 JSON，请重试")
        chinese_prompt = str(payload.get("chinese_prompt") or "").strip()
        english_prompt = str(payload.get("english_prompt") or "").strip()
        if not chinese_prompt and not english_prompt:
            raise LlmError("提示词反推结果为空，请重试")
        if not english_prompt:
            english_prompt = chinese_prompt
        if not chinese_prompt:
            chinese_prompt = english_prompt
        return {"chinese_prompt": chinese_prompt, "english_prompt": english_prompt}

    def split_script(
        self,
        script: str,
        *,
        shot_count: int = 4,
        style_vibe: str | None = None,
        cast_names: list[str] | None = None,
        script_mode: str = "literal",
        model: str,
    ) -> dict[str, Any]:
        clean_script = script.strip()
        if not clean_script:
            raise LlmError("剧本或故事内容不能为空")

        from .llm_minimax_skills import build_h3_split_script_prompt

        system_instruction = build_h3_split_script_prompt(script_mode=script_mode)

        user_content = f"待拆解剧本内容：\n{clean_script}\n\n期望镜头数量：{shot_count} 个镜头"
        if style_vibe:
            user_content += f"\n指定整体风格基调：{style_vibe}"
        if cast_names:
            user_content += f"\n已知角色/资产列表：{', '.join(cast_names)}"
        user_content += f"\n剧本模式：{script_mode}"

        messages = [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_content},
        ]
        raw_reply = self.chat_completion(messages, model=model, temperature=0.7, max_tokens=8192, timeout=120.0)
        
        # 解析 JSON
        clean_text = raw_reply.strip()
        if "```json" in clean_text:
            clean_text = clean_text.split("```json", 1)[1].split("```", 1)[0].strip()
        elif "```" in clean_text:
            clean_text = clean_text.split("```", 1)[1].split("```", 1)[0].strip()

        # 尝试查找首个 { 到 最后一个 }
        first_brace = clean_text.find("{")
        last_brace = clean_text.rfind("}")
        if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
            clean_text = clean_text[first_brace:last_brace + 1]

        import json
        try:
            parsed = json.loads(clean_text)
        except Exception:
            # 容错降级：如果大模型没有返回完全合法的 JSON，生成兜底结构
            title_match = clean_script.splitlines()[0][:20] if clean_script else "AI 导演分镜项目"
            return {
                "project_title": title_match,
                "summary": clean_script[:80],
                "shots": [
                    {
                        "shot_number": i + 1,
                        "title": f"分镜 {i + 1}",
                        "prompt": f"电影级场景，{clean_script[:60]}，镜头平稳推进，精致光影细节。",
                        "scale": "WS" if i == 0 else "MS" if i == 1 else "CU",
                        "movement": "zoom_in" if i % 2 == 0 else "pan_right",
                        "angle": "eye_level",
                        "speed": "smooth",
                        "lighting": "cinematic_soft",
                        "sfx": "环境背景音",
                    }
                    for i in range(max(2, min(shot_count, 6)))
                ],
            }

        if not isinstance(parsed, dict) or "shots" not in parsed or not isinstance(parsed["shots"], list):
            raise LlmError("大模型返回的分镜数据格式不正确")

        title_match = str(parsed.get("project_title") or (clean_script.splitlines()[0][:20] if clean_script else "AI 导演分镜项目")).strip()
        summary_match = str(parsed.get("summary") or clean_script[:80]).strip()

        normalized_shots = [
            self._normalize_director_shot(shot, i, clean_script[:60])
            for i, shot in enumerate(parsed["shots"])
            if isinstance(shot, dict)
        ]

        if not normalized_shots:
            raise LlmError("大模型未返回有效的镜头列表")

        return {
            "project_title": title_match or "AI 导演分镜项目",
            "summary": summary_match or "分镜剧本大纲",
            "shots": normalized_shots,
        }

    @staticmethod
    def _normalize_director_shot(shot: dict[str, Any], idx: int, default_prompt_seed: str) -> dict[str, Any]:
        scale_map = {
            "els": "ELS", "大远景": "ELS", "远景": "ELS", "extreme_wide": "ELS", "extreme_wide_shot": "ELS",
            "ws": "WS", "全景": "WS", "wide": "WS", "wide_shot": "WS",
            "ms": "MS", "中景": "MS", "medium": "MS", "medium_shot": "MS", "mid": "MS",
            "cu": "CU", "特写": "CU", "close_up": "CU", "closeup": "CU", "close-up": "CU",
            "ecu": "ECU", "大特写": "ECU", "extreme_close_up": "ECU", "extreme_closeup": "ECU",
        }
        movement_map = {
            "zoom_in": "zoom_in", "前推": "zoom_in", "推近": "zoom_in", "push_in": "zoom_in", "push": "zoom_in", "in": "zoom_in",
            "zoom_out": "zoom_out", "后拉": "zoom_out", "拉远": "zoom_out", "pull_out": "zoom_out", "pull": "zoom_out", "out": "zoom_out",
            "pan_left": "pan_left", "左移": "pan_left", "左摇": "pan_left", "向左": "pan_left",
            "pan_right": "pan_right", "右移": "pan_right", "右摇": "pan_right", "向右": "pan_right",
            "tilt_up": "tilt_up", "仰拍": "tilt_up", "向上": "tilt_up",
            "tilt_down": "tilt_down", "俯拍": "tilt_down", "向下": "tilt_down",
            "orbit": "orbit", "环绕": "orbit", "旋转": "orbit", "360": "orbit",
            "tracking": "tracking", "跟拍": "tracking", "跟随": "tracking", "track": "tracking", "follow": "tracking",
            "static": "static", "定焦": "static", "静止": "static", "固定": "static", "still": "static",
        }
        angle_map = {
            "eye_level": "eye_level", "平视": "eye_level", "视平线": "eye_level", "平拍": "eye_level", "正常": "eye_level",
            "low_angle": "low_angle", "仰角": "low_angle", "低机位": "low_angle", "仰视": "low_angle", "低角度": "low_angle",
            "high_angle": "high_angle", "俯角": "high_angle", "高机位": "high_angle", "俯视": "high_angle", "高角度": "high_angle",
            "dutch": "dutch", "倾斜": "dutch", "荷兰角": "dutch", "斜角": "dutch",
            "pov": "pov", "第一人称": "pov", "主观": "pov", "主观视角": "pov",
        }
        speed_map = {
            "smooth": "smooth", "平稳": "smooth", "电影感": "smooth", "normal": "smooth", "standard": "smooth",
            "dynamic": "dynamic", "快动态": "dynamic", "激烈": "dynamic", "快": "dynamic", "fast": "dynamic", "rapid": "dynamic",
            "slow": "slow", "慢": "slow", "微动": "slow", "柔和": "slow", "gentle": "slow",
        }
        lighting_map = {
            "cinematic_soft": "cinematic_soft", "电影柔光": "cinematic_soft", "柔光": "cinematic_soft", "电影级": "cinematic_soft", "natural": "cinematic_soft",
            "cyberpunk": "cyberpunk", "赛博": "cyberpunk", "赛博朋克": "cyberpunk", "霓虹": "cyberpunk", "neon": "cyberpunk",
            "golden_hour": "golden_hour", "黄金时段": "golden_hour", "日落": "golden_hour", "逆光": "golden_hour", "夕阳": "golden_hour", "sunset": "golden_hour",
            "dramatic_low_key": "dramatic_low_key", "低调": "dramatic_low_key", "暗调": "dramatic_low_key", "悬疑": "dramatic_low_key", "高反差": "dramatic_low_key", "dark": "dramatic_low_key",
            "studio": "studio", "影棚": "studio", "棚拍": "studio", "明亮": "studio", "bright": "studio",
        }

        scale_raw = str(shot.get("scale", "")).lower().strip()
        movement_raw = str(shot.get("movement", "")).lower().strip()
        angle_raw = str(shot.get("angle", "")).lower().strip()
        speed_raw = str(shot.get("speed", "")).lower().strip()
        lighting_raw = str(shot.get("lighting", "")).lower().strip()

        fallback_prompt = f"电影级场景，{default_prompt_seed}，精致光影细节。"
        title_raw = str(shot.get("title") or f"分镜 {idx + 1}").strip()
        prompt_raw = str(shot.get("prompt") or fallback_prompt).strip()

        return {
            "shot_number": int(shot.get("shot_number") or idx + 1),
            "title": title_raw or f"分镜 {idx + 1}",
            "prompt": prompt_raw or fallback_prompt,
            "scale": scale_map.get(scale_raw, "MS"),
            "movement": movement_map.get(movement_raw, "zoom_in"),
            "angle": angle_map.get(angle_raw, "eye_level"),
            "speed": speed_map.get(speed_raw, "smooth"),
            "lighting": lighting_map.get(lighting_raw, "cinematic_soft"),
            "sfx": str(shot.get("sfx") or "").strip(),
        }
