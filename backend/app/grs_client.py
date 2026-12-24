from __future__ import annotations

import base64
import io
import ipaddress
import socket
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlparse

import requests
from PIL import Image
from requests import exceptions as request_exceptions


MAX_IMAGE_BYTES = 50 * 1024 * 1024
SUCCESS_STATUSES = {"success", "succeeded", "completed", "done"}
FAILED_STATUSES = {"failed", "failure", "error", "violation", "cancelled", "canceled"}
IMAGE_URL_KEYS = {
    "url", "image", "image_url", "imageurl", "output", "result", "results",
    "urls", "images", "file", "src", "href",
}
GRS_CONNECT_TIMEOUT_SECONDS = 12.0
GRS_READ_TIMEOUT_SECONDS = 60.0
GRS_SUBMIT_TIMEOUT = (GRS_CONNECT_TIMEOUT_SECONDS, GRS_READ_TIMEOUT_SECONDS)
GRS_RESULT_TIMEOUT = (GRS_CONNECT_TIMEOUT_SECONDS, GRS_READ_TIMEOUT_SECONDS)
GRS_BALANCE_TIMEOUT = (10.0, 30.0)
GRS_MODELS_TIMEOUT = (10.0, 20.0)
GRS_MODEL_LIST_TIMEOUT = (10.0, 20.0)
GRS_DOWNLOAD_TIMEOUT = (10.0, 120.0)
GRS_CONNECT_RETRIES = 1
GRS_CONNECT_RETRY_DELAY_SECONDS = 0.5
GRS_BILLING_CAUTION = "为避免重复扣费，请确认后显式重试。"
GRS_INTERNATIONAL_BASE_URL = "https://grsaiapi.com"
# 图片服务 serves generated files on *.aitohumanize.com, which may resolve to
# RFC 2544's benchmark range. Keep this exception scoped to that domain so
# other result URLs cannot be used to reach non-public addresses.
GRS_BENCHMARK_RESULT_DOMAIN = "aitohumanize.com"
RFC2544_BENCHMARK_NETWORK = ipaddress.ip_network("198.18.0.0/15")
# The local proxy resolves 图片服务 file hosts to these reserved ranges.
GRS_RESULT_PROXY_IPV6_NETWORK = ipaddress.ip_network("fdfe:dcba:9876::/48")
GRS_RESULT_TRANSLATED_IPV6_NETWORK = ipaddress.ip_network("2001:2::/48")
GRS_BENCHMARK_RESULT_NETWORKS = (
    RFC2544_BENCHMARK_NETWORK, GRS_RESULT_PROXY_IPV6_NETWORK, GRS_RESULT_TRANSLATED_IPV6_NETWORK,
)


def is_grs_benchmark_result_host(hostname: str) -> bool:
    host = (hostname or "").lower().rstrip(".")
    return host == GRS_BENCHMARK_RESULT_DOMAIN or host.endswith("." + GRS_BENCHMARK_RESULT_DOMAIN)


class GrsError(RuntimeError):
    pass


class GrsTemporaryError(GrsError):
    pass


class GrsConnectionError(GrsTemporaryError):
    """TCP/TLS never completed, so the HTTP body was not sent."""


class GrsUncertainSubmitError(GrsError):
    """The generate request may have reached 图片服务; callers must not auto-retry."""


def with_grs_billing_caution(message: str) -> str:
    text = (message or "").strip() or "图片服务提交失败"
    if GRS_BILLING_CAUTION in text:
        return text
    return f"{text}；{GRS_BILLING_CAUTION}"


class GrsClient:
    def __init__(
        self, base_url: str, api_key: str, *, session: requests.Session | None = None,
        resolver: Callable[[str], list[str]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.session = session or requests.Session()
        self.resolver = resolver or self._resolve_host
        self._connect_retry_delay = GRS_CONNECT_RETRY_DELAY_SECONDS

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    @staticmethod
    def _resolve_host(host: str) -> list[str]:
        return list({item[4][0] for item in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)})

    def _json(
        self, response: requests.Response, action: str, *, allow_client_error: bool = False,
    ) -> dict[str, Any]:
        if response.status_code >= 500 or response.status_code in {408, 425, 429}:
            raise GrsTemporaryError(f"图片服务{action} 暂时不可用（HTTP {response.status_code}）")
        try:
            payload = response.json()
        except ValueError as error:
            if response.status_code >= 400:
                raise GrsError(f"图片服务{action} 失败（HTTP {response.status_code}）") from error
            raise GrsError(f"图片服务{action} 返回了无效 JSON") from error
        if not isinstance(payload, dict):
            raise GrsError(f"图片服务{action} 返回格式无效")
        if response.status_code >= 400 and not allow_client_error:
            detail = self._error_detail(payload)
            suffix = f"：{detail}" if detail else ""
            raise GrsError(f"图片服务{action} 失败（HTTP {response.status_code}）{suffix}")
        return payload

    @staticmethod
    def _error_detail(payload: dict[str, Any]) -> str:
        raw = payload.get("error") or payload.get("msg") or payload.get("message")
        if isinstance(raw, dict):
            raw = raw.get("message") or raw.get("msg") or raw.get("error")
        text = str(raw or "").strip()
        if not text:
            return ""
        lowered = text.casefold()
        if "credits not enough" in lowered or ("insufficient" in lowered and "credit" in lowered):
            return "图片服务账户余额不足，请先在管理设置中充值"
        return text[:200]

    def _host_hint(self, url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        if host == "grsai.dakka.com.cn" or host.endswith(".dakka.com.cn"):
            return f"可在管理设置将 Base URL 改为国际节点 {GRS_INTERNATIONAL_BASE_URL} 后先「测试连接」。"
        return ""

    def _connect_error(self, url: str, reason: str) -> GrsConnectionError:
        host = urlparse(url).hostname or self.base_url
        message = f"无法连接图片服务（{host}）：{reason}。请求尚未发出，不会扣费。"
        hint = self._host_hint(url)
        if hint:
            message = f"{message} {hint}"
        return GrsConnectionError(message)

    def _request(
        self, method: str, url: str, *, action: str, timeout: float | tuple[float, float],
        uncertain_on_read: bool = False, **kwargs: Any,
    ) -> requests.Response:
        last_connect: BaseException | None = None
        attempts = GRS_CONNECT_RETRIES + 1
        for attempt in range(attempts):
            try:
                return getattr(self.session, method)(url, timeout=timeout, **kwargs)
            except request_exceptions.ReadTimeout as error:
                if uncertain_on_read:
                    raise GrsUncertainSubmitError(
                        with_grs_billing_caution(f"图片服务{action} 已发出但等待响应超时")
                    ) from error
                raise GrsTemporaryError(f"图片服务{action} 读取超时") from error
            except (
                request_exceptions.ConnectTimeout,
                request_exceptions.SSLError,
                request_exceptions.ProxyError,
                request_exceptions.ConnectionError,
            ) as error:
                last_connect = error
                if attempt + 1 < attempts:
                    time.sleep(self._connect_retry_delay)
                    continue
                if isinstance(error, request_exceptions.SSLError):
                    reason = "TLS 握手失败"
                elif isinstance(error, request_exceptions.ConnectTimeout):
                    reason = "连接超时"
                else:
                    reason = "网络连接失败"
                raise self._connect_error(url, reason) from error
            except request_exceptions.RequestException as error:
                raise GrsError(f"图片服务{action} 网络请求失败") from error
        raise self._connect_error(url, "网络连接失败") from last_connect

    def submit(
        self, *, model: str, prompt: str, images: list[str], aspect_ratio: str,
        image_size: str | None = None, quality: str | None = None,
    ) -> str:
        body: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "images": images,
            "aspectRatio": aspect_ratio,
            "replyType": "async",
        }
        if image_size:
            body["imageSize"] = image_size
        if quality:
            body["quality"] = quality
        response = self._request(
            "post", f"{self.base_url}/v1/api/generate", action="提交", timeout=GRS_SUBMIT_TIMEOUT,
            uncertain_on_read=True, headers=self.headers, json=body,
        )
        payload = self._json(response, "提交")
        remote_id = self._first(payload, "id", "task_id", "taskId")
        if remote_id is None and isinstance(payload.get("data"), dict):
            remote_id = self._first(payload["data"], "id", "task_id", "taskId")
        if not remote_id:
            raise GrsError("图片服务提交成功但未返回远端任务 ID")
        return str(remote_id)

    def result(self, remote_task_id: str) -> tuple[str, list[str], str | None]:
        response = self._request(
            "get", f"{self.base_url}/v1/api/result", action="查询", timeout=GRS_RESULT_TIMEOUT,
            headers=self.headers, params={"id": remote_task_id},
        )
        payload = self._json(response, "查询", allow_client_error=True)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        default_status = "failed" if response.status_code >= 400 else "processing"
        status = str(
            self._first(data, "status", "state") or self._first(payload, "status", "state") or default_status
        ).lower()
        urls = self._image_urls(data) or self._image_urls(payload)
        message = self._first(data, "error", "message", "msg") or self._first(payload, "error", "message", "msg")
        return status, urls, str(message) if message else None

    @staticmethod
    def format_failure(status: str, message: str | None = None) -> str:
        detail = (message or "").strip()
        if status == "violation":
            base = "内容未通过审核（可能含真人等受限内容）"
            return f"{base}：{detail}" if detail else base
        if detail.casefold() in {"generate image failed", "generate image fail", "generate failed"}:
            return "上游生图失败，请重新生成"
        return detail or f"图片服务任务失败：{status}"

    def balance(self) -> float:
        response = self._request(
            "post", f"{self.base_url}/client/openapi/getAPIKeyCredits", action="余额查询",
            timeout=GRS_BALANCE_TIMEOUT,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json={"apiKey": self.api_key},
        )
        payload = self._json(response, "余额查询")
        if payload.get("code") not in {None, 0, "0"}:
            raise GrsError(str(payload.get("msg") or payload.get("message") or "图片服务余额查询失败"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        try:
            return float(data["credits"])
        except (KeyError, TypeError, ValueError) as error:
            raise GrsError("图片服务余额响应缺少 credits") from error

    def list_models(self) -> list[str]:
        """OpenAI 兼容的 GET /v1/models：返回平台在售的全部模型 ID（含对话模型）。"""
        response = self._request(
            "get", f"{self.base_url}/v1/models", action="模型目录", timeout=GRS_MODELS_TIMEOUT,
            headers={**self.headers, "Accept": "application/json"},
        )
        payload = self._json(response, "模型目录")
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise GrsError("图片服务模型目录缺少 data 列表")
        return [
            str(item["id"]).strip()
            for item in rows
            if isinstance(item, dict) and item.get("id") and str(item["id"]).strip()
        ]

    def model_costs(self) -> dict[str, int]:
        """POST /client/openapi/getModelList：平台每个模型的标价积分（生图按张计费）。

        与余额查询同族接口；上游只保证 `cost` 对生图模型有意义，视频按分辨率另存
        在 `video` 价格表，这里只取 `type == "image"` 的单次消耗积分。
        """
        response = self._request(
            "post", f"{self.base_url}/client/openapi/getModelList", action="模型价格",
            timeout=GRS_MODEL_LIST_TIMEOUT,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            json={"apiKey": self.api_key},
        )
        payload = self._json(response, "模型价格")
        if payload.get("code") not in {None, 0, "0"}:
            raise GrsError(str(payload.get("msg") or payload.get("message") or "图片服务模型价格查询失败"))
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        rows = data.get("list")
        if not isinstance(rows, list):
            raise GrsError("图片服务模型价格响应缺少 list")
        costs: dict[str, int] = {}
        for row in rows:
            if not isinstance(row, dict) or str(row.get("type") or "").lower() != "image":
                continue
            name = str(row.get("name") or "").strip()
            try:
                cost = int(float(row.get("cost")))
            except (TypeError, ValueError):
                continue
            if name and cost > 0:
                costs[name] = cost
        return costs

    @staticmethod
    def _first(payload: dict[str, Any], *names: str) -> Any:
        return next((payload.get(name) for name in names if payload.get(name) is not None), None)

    @classmethod
    def _image_urls(cls, payload: Any) -> list[str]:
        found: list[str] = []

        def visit(value: Any, key: str = "") -> None:
            if isinstance(value, str) and value.startswith(("https://", "http://")):
                if key.lower() in IMAGE_URL_KEYS or not key:
                    found.append(value)
            elif isinstance(value, list):
                for item in value:
                    visit(item, key)
            elif isinstance(value, dict):
                for child_key, child in value.items():
                    visit(child, child_key)

        visit(payload)
        return list(dict.fromkeys(found))

    @staticmethod
    def data_uri(path: Path) -> str:
        content = path.read_bytes()
        if len(content) > MAX_IMAGE_BYTES:
            raise GrsError(f"参考图片超过 50 MB: {path.name}")
        
        try:
            with Image.open(io.BytesIO(content)) as img:
                # 检查并修正色彩模式 (如 CMYK 转 RGB)
                if img.mode not in ("RGB", "RGBA"):
                    img = img.convert("RGBA" if "transparency" in img.info else "RGB")
                
                # 统一转成标准格式输出
                format_name = "PNG" if img.mode == "RGBA" else "JPEG"
                buffer = io.BytesIO()
                img.save(buffer, format=format_name, quality=95)
                sanitized_content = buffer.getvalue()
                
                mime = f"image/{format_name.lower()}"
                return f"data:{mime};base64,{base64.b64encode(sanitized_content).decode('ascii')}"
        except Exception as error:
            raise GrsError(f"无法读取参考图片 (可能格式不受支持或已损坏): {path.name}") from error

    def _validate_public_https(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise GrsError("图片服务结果必须使用无凭证的 HTTPS 公共地址")
        hostname = parsed.hostname.lower().rstrip(".")
        try:
            addresses = self.resolver(hostname)
        except OSError as error:
            raise GrsTemporaryError("无法解析图片服务地址") from error
        if not addresses:
            raise GrsError("图片服务地址没有可用 IP")
        for address in addresses:
            resolved = ipaddress.ip_address(address)
            if not resolved.is_global and not (
                is_grs_benchmark_result_host(hostname)
                and any(resolved in network for network in GRS_BENCHMARK_RESULT_NETWORKS)
            ):
                raise GrsError(f"图片服务地址指向非公共网络，已拒绝下载（{hostname}）")

    def download_image(self, url: str) -> tuple[str, bytes]:
        current = url
        for _ in range(6):
            self._validate_public_https(current)
            response = self._request(
                "get", current, action="图片下载", timeout=GRS_DOWNLOAD_TIMEOUT,
                stream=True, allow_redirects=False,
            )
            if response.status_code in {301, 302, 303, 307, 308}:
                target = response.headers.get("Location")
                response.close()
                if not target:
                    raise GrsError("图片服务重定向缺少目标地址")
                current = urljoin(current, target)
                continue
            if response.status_code >= 500 or response.status_code in {408, 425, 429}:
                response.close()
                raise GrsTemporaryError(f"图片服务下载暂时失败（HTTP {response.status_code}）")
            if response.status_code >= 400:
                response.close()
                raise GrsError(f"图片服务下载失败（HTTP {response.status_code}）")
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
            if not content_type.startswith("image/"):
                response.close()
                raise GrsError("图片服务结果 MIME 不是图片")
            declared = response.headers.get("Content-Length")
            if declared and int(declared) > MAX_IMAGE_BYTES:
                response.close()
                raise GrsError("图片服务超过 50 MB")
            content = bytearray()
            for chunk in response.iter_content(1024 * 1024):
                content.extend(chunk)
                if len(content) > MAX_IMAGE_BYTES:
                    response.close()
                    raise GrsError("图片服务超过 50 MB")
            response.close()
            self._validate_signature(bytes(content))
            suffix = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}.get(content_type, ".img")
            return f"grs-result{suffix}", bytes(content)
        raise GrsError("图片服务重定向次数过多")

    @staticmethod
    def _validate_signature(content: bytes) -> None:
        signatures = (
            content.startswith(b"\xff\xd8\xff"),
            content.startswith(b"\x89PNG\r\n\x1a\n"),
            content.startswith((b"GIF87a", b"GIF89a")),
            len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP",
        )
        if not any(signatures):
            raise GrsError("图片服务文件签名无效")
