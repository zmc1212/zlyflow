from __future__ import annotations

import base64

import hashlib

import hmac

import json

import math

import re

import time

from pathlib import Path

from typing import Any

from urllib.parse import urlparse

import requests

from .zhipu_catalog import zhipu_model_free

LLM_CONNECT_TIMEOUT_SECONDS = 20.0

class LlmError(RuntimeError):
    def __init__(self, *args: object, raw: str | None = None) -> None:
        super().__init__(*args)
        self.raw = raw

class LlmTemporaryError(LlmError):
    pass

class LlmBillingError(LlmError):
    """Upstream refused the call because of quota, arrears, or insufficient balance."""

class LlmAuthError(LlmError):
    """Upstream refused the call because the API key is missing, invalid, or forbidden."""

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

def raise_llm_http_error(*, action: str, status: int, upstream: str) -> None:
    msg = (upstream or "").strip()[:400] or f"HTTP {status}"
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
    if status in {408, 425, 429} or status >= 500:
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
    if "deepseek.com" in host:
        return "deepseek"
    if "dashscope" in host or "aliyuncs.com" in host:
        return "dashscope"
    if "bigmodel.cn" in host or host.endswith("z.ai") or host == "api.z.ai":
        return "zhipu"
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

    def _json(self, response: requests.Response, action: str) -> dict[str, Any]:
        if response.status_code >= 400:
            payload: dict[str, Any] | None = None
            try:
                parsed = response.json()
                payload = parsed if isinstance(parsed, dict) else None
            except Exception:
                payload = None
            msg = _payload_error_text(payload) or (response.text or "").strip()[:400] or f"HTTP {response.status_code}"
            raise_llm_http_error(action=action, status=response.status_code, upstream=msg)
        try:
            payload = response.json()
        except ValueError as error:
            raise LlmError(f"大模型服务 {action} 返回了无效 JSON 响应") from error
        if not isinstance(payload, dict):
            raise LlmError(f"大模型服务 {action} 返回格式异常")
        return payload

    def list_models(self, *, timeout: float = 15.0) -> list[dict[str, Any]]:
        """Return every model advertised by an OpenAI-compatible ``/models`` route."""
        url = f"{self.base_url}/models"
        try:
            response = self.session.get(url, headers=self.headers, timeout=timeout)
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
            raise_llm_http_error(action="拉取模型目录", status=response.status_code, upstream=msg)
        try:
            payload = response.json()
        except ValueError as error:
            raise LlmError("模型目录返回了无效 JSON") from error
        if not isinstance(payload, (dict, list)):
            raise LlmError("模型目录返回格式异常")
        return parse_model_catalog(payload, provider="custom", free_only=False, base_url=self.base_url)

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
            raise_llm_http_error(action="拉取模型目录", status=response.status_code, upstream=msg)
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
            raise_llm_http_error(action="语音转写", status=response.status_code, upstream=msg)
        try:
            payload = response.json()
        except Exception as exc:
            raise LlmError("语音转写服务返回了无法解析的结果，请稍后重试") from exc
        if not isinstance(payload, dict):
            raise LlmError("语音转写服务返回了无法解析的结果，请稍后重试")
        return normalize_transcription(payload)

    def generate_image(
        self,
        *,
        prompt: str,
        model: str,
        size: str = "1024x1024",
        timeout: float = 180.0,
        reference_image: bytes | None = None,
    ) -> bytes:
        """Generate one image, optionally using a PNG reference.

        ``gpt-image-1`` always answers with inline ``b64_json`` and rejects
        ``response_format``; older ``dall-e`` routes need the explicit flag and
        may hand back a hosted ``url`` instead, so both shapes are accepted.
        """
        url = f"{self.base_url}/images/generations"
        payload: dict[str, Any] = {"model": model, "prompt": prompt, "size": size, "n": 1}
        if not str(model).lower().startswith("gpt-image"):
            payload["response_format"] = "b64_json"
        headers = self.headers
        request: dict[str, Any] = {"json": payload}
        if reference_image is not None:
            url = f"{self.base_url}/images/edits"
            headers.pop("Content-Type")
            request = {"data": payload, "files": {"image[]": ("reference.png", reference_image, "image/png")}}
        try:
            response = self.session.post(
                url, headers=headers, timeout=(LLM_CONNECT_TIMEOUT_SECONDS, timeout), **request,
            )
        except requests.exceptions.Timeout as exc:
            raise LlmTemporaryError(f"生图超时（等待 {timeout:.0f} 秒仍无响应）：{exc}") from exc
        except requests.exceptions.ConnectionError as exc:
            raise LlmTemporaryError(f"无法连接生图服务 {self.base_url}：{exc}") from exc
        except requests.exceptions.RequestException as exc:
            raise LlmTemporaryError(f"请求生图服务异常：{exc}") from exc
        body = self._json(response, "生图")
        items = body.get("data")
        item = items[0] if isinstance(items, list) and items else None
        if not isinstance(item, dict):
            raise LlmError("生图服务没有返回可用图片，请稍后重试")
        encoded = item.get("b64_json")
        if encoded:
            try:
                return base64.b64decode(encoded)
            except (ValueError, TypeError) as error:
                raise LlmError("生图服务返回的图片无法解码") from error
        image_url = str(item.get("url") or "")
        if image_url:
            try:
                fetched = self.session.get(image_url, timeout=(LLM_CONNECT_TIMEOUT_SECONDS, timeout))
                fetched.raise_for_status()
            except requests.exceptions.RequestException as exc:
                raise LlmTemporaryError(f"下载生图结果失败：{exc}") from exc
            return fetched.content
        raise LlmError("生图服务返回结果缺少图片数据")
