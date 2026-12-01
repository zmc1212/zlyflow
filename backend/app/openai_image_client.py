"""OpenAI 官方生图客户端：无参考图走 `POST /images/generations`，
带参考图走 `POST /images/edits`（multipart）。

与 GRS 客户端的关键差异：官方接口一次请求同步返回结果，没有远端任务 ID、
余额接口与价格接口；提交成功后若响应读取超时，可能已经扣费，因此由 worker
标记为「结果不确定」并禁止自动重提。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from requests import exceptions as request_exceptions

MAX_IMAGE_BYTES = 50 * 1024 * 1024
OPENAI_MAX_REFERENCE_IMAGES = 16
OPENAI_CONNECT_TIMEOUT_SECONDS = 12.0
OPENAI_GENERATE_TIMEOUT_SECONDS = 300.0
OPENAI_LIST_TIMEOUT_SECONDS = 20.0
OPENAI_DOWNLOAD_TIMEOUT = (10.0, 120.0)

IMAGE_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class OpenAIImageError(RuntimeError):
    pass


class OpenAIImageTemporaryError(OpenAIImageError):
    pass


class OpenAIImageConnectionError(OpenAIImageTemporaryError):
    """TCP/TLS 未建立，请求体没有发出。"""


class OpenAIImageUncertainError(OpenAIImageError):
    """提交后等待响应超时：上游可能已经生成并计费。"""


class OpenAIImageClient:
    def __init__(
        self, base_url: str, api_key: str, *, session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.session = session or requests.Session()

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _error_message(self, response: requests.Response, action: str) -> str:
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict) and error.get("message"):
                return str(error["message"])
            for key in ("message", "msg"):
                if payload.get(key):
                    return str(payload[key])
        return f"OpenAI 生图{action}失败（HTTP {response.status_code}）"

    def _request(self, method: str, url: str, *, action: str, timeout, **kwargs: Any):
        try:
            return getattr(self.session, method)(url, timeout=timeout, **kwargs)
        except (
            request_exceptions.ConnectTimeout,
            request_exceptions.SSLError,
            request_exceptions.ProxyError,
            request_exceptions.ConnectionError,
        ) as error:
            host = urlparse(url).hostname or self.base_url
            raise OpenAIImageConnectionError(
                f"无法连接 OpenAI 生图服务（{host}）：请求尚未发出，不会扣费。"
            ) from error
        except request_exceptions.ReadTimeout as error:
            raise OpenAIImageUncertainError(
                "OpenAI 生图请求已发出但等待响应超时，上游可能已经生成并计费；为避免重复扣费不会自动重试。"
            ) from error
        except request_exceptions.RequestException as error:
            raise OpenAIImageError(f"OpenAI 生图{action}网络请求失败") from error

    def list_models(self) -> list[str]:
        response = self._request(
            "get", f"{self.base_url}/models", action="模型目录",
            timeout=OPENAI_LIST_TIMEOUT_SECONDS,
            headers={**self.headers, "Accept": "application/json"},
        )
        if response.status_code >= 400:
            raise OpenAIImageError(self._error_message(response, "模型目录"))
        try:
            payload = response.json()
        except ValueError as error:
            raise OpenAIImageError("OpenAI 模型目录返回了无效 JSON") from error
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise OpenAIImageError("OpenAI 模型目录缺少 data 列表")
        return [
            str(item["id"]).strip()
            for item in rows
            if isinstance(item, dict) and item.get("id") and str(item["id"]).strip()
        ]

    def generate(
        self, *, model: str, prompt: str, size: str, quality: str | None,
        count: int, response_format: str | None = None,
        references: list[tuple[str, bytes]] | None = None,
    ) -> list[tuple[str, bytes]]:
        """生成图片；references 为空走 generations，非空走 edits（multipart）。"""
        fields: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "n": max(1, int(count)),
            "size": size,
        }
        if quality:
            fields["quality"] = quality
        if response_format:
            fields["response_format"] = response_format
        if references:
            response = self._post_edit(fields, references)
            action = "改图"
        else:
            response = self._request(
                "post", f"{self.base_url}/images/generations", action="生成",
                timeout=(OPENAI_CONNECT_TIMEOUT_SECONDS, OPENAI_GENERATE_TIMEOUT_SECONDS),
                headers=self.headers, json=fields,
            )
            action = "生成"
        if response.status_code >= 500 or response.status_code in {408, 425, 429}:
            raise OpenAIImageTemporaryError(self._error_message(response, action))
        if response.status_code >= 400:
            raise OpenAIImageError(self._error_message(response, action))
        try:
            payload = response.json()
        except ValueError as error:
            raise OpenAIImageError("OpenAI 生图返回了无效 JSON") from error
        return self._parse_images(payload)

    def _post_edit(
        self, fields: dict[str, Any], references: list[tuple[str, bytes]],
    ) -> requests.Response:
        if len(references) > OPENAI_MAX_REFERENCE_IMAGES:
            raise OpenAIImageError(
                f"OpenAI 改图最多支持 {OPENAI_MAX_REFERENCE_IMAGES} 张参考图，当前 {len(references)} 张。"
            )
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        field_name = "image" if len(references) == 1 else "image[]"
        for filename, content in references:
            suffix = Path(filename).suffix.lower()
            content_type = IMAGE_CONTENT_TYPES.get(suffix)
            if content_type is None:
                raise OpenAIImageError(f"OpenAI 改图只接受 PNG/JPG/WEBP 参考图：{filename}")
            if not content:
                raise OpenAIImageError(f"参考图内容为空：{filename}")
            if len(content) > MAX_IMAGE_BYTES:
                raise OpenAIImageError(f"参考图超过 50 MB：{filename}")
            files.append((field_name, (filename, content, content_type)))
        return self._request(
            "post", f"{self.base_url}/images/edits", action="改图",
            timeout=(OPENAI_CONNECT_TIMEOUT_SECONDS, OPENAI_GENERATE_TIMEOUT_SECONDS),
            headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
            data={key: str(value) for key, value in fields.items()},
            files=files,
        )

    def _parse_images(self, payload: Any) -> list[tuple[str, bytes]]:
        rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(rows, list) or not rows:
            raise OpenAIImageError("OpenAI 生图没有返回图片")
        results: list[tuple[str, bytes]] = []
        for index, item in enumerate(rows, start=1):
            if not isinstance(item, dict):
                continue
            encoded = item.get("b64_json")
            if encoded:
                try:
                    content = base64.b64decode(str(encoded))
                except (ValueError, TypeError) as error:
                    raise OpenAIImageError("OpenAI 生图返回的 base64 图片无效") from error
                results.append((f"openai-result-{index}.png", content))
                continue
            url = str(item.get("url") or "").strip()
            if url:
                results.append((f"openai-result-{index}{self._suffix(url)}", self.download_image(url)))
        if not results:
            raise OpenAIImageError("OpenAI 生图没有返回可保存的图片")
        return results

    def download_image(self, url: str) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise OpenAIImageError("OpenAI 生图结果必须使用 HTTPS 地址")
        response = self._request(
            "get", url, action="下载", timeout=OPENAI_DOWNLOAD_TIMEOUT, stream=True,
        )
        if response.status_code >= 500 or response.status_code in {408, 425, 429}:
            response.close()
            raise OpenAIImageTemporaryError(f"OpenAI 图片下载暂时失败（HTTP {response.status_code}）")
        if response.status_code >= 400:
            response.close()
            raise OpenAIImageError(f"OpenAI 图片下载失败（HTTP {response.status_code}）")
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
        if content_type and not content_type.startswith("image/"):
            response.close()
            raise OpenAIImageError("OpenAI 生图结果的 MIME 不是图片")
        declared = response.headers.get("Content-Length")
        if declared and int(declared) > MAX_IMAGE_BYTES:
            response.close()
            raise OpenAIImageError("OpenAI 生图结果超过 50 MB")
        content = bytearray()
        for chunk in response.iter_content(1024 * 1024):
            content.extend(chunk)
            if len(content) > MAX_IMAGE_BYTES:
                response.close()
                raise OpenAIImageError("OpenAI 生图结果超过 50 MB")
        response.close()
        self._validate_signature(bytes(content))
        return bytes(content)

    @staticmethod
    def _suffix(url: str) -> str:
        path = urlparse(url).path.lower()
        for suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
            if path.endswith(suffix):
                return ".jpg" if suffix == ".jpeg" else suffix
        return ".png"

    @staticmethod
    def _validate_signature(content: bytes) -> None:
        signatures = (
            content.startswith(b"\xff\xd8\xff"),
            content.startswith(b"\x89PNG\r\n\x1a\n"),
            content.startswith((b"GIF87a", b"GIF89a")),
            len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP",
        )
        if not any(signatures):
            raise OpenAIImageError("OpenAI 生图结果文件签名无效")
