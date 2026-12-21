"""对话附件：上传、解析、路径与图片数据；三处对话共用。

创作空间、导演台助手、画布助手都允许用户带附件提问。附件按助手分命名空间
（`uploads_dir/<namespace>/attachments/<owner哈希>/`），记录写进各自的
`ai_assistant_records`（导演台/画布的 repository 与创作空间同表，只是 kind 不同）。
本模块只处理与业务无关的存取与文本抽取，模型调用与提示词由各服务决定。
"""
from __future__ import annotations

import base64
import hashlib
import mimetypes
from pathlib import Path
from typing import Any

from ..director_assistant.knowledge import MAX_UPLOAD, extract_document
from ..director_assistant.repository import identifier as make_identifier

TEXT_LIMIT = 20_000
VISION_IMAGE_LIMIT = 8 * 1024 * 1024

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".json", ".csv", ".tsv", ".yaml", ".yml", ".xml",
    ".html", ".htm", ".css", ".scss", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".py", ".sh", ".ps1", ".sql", ".log", ".toml", ".ini", ".cfg", ".conf", ".env",
}

IMAGE_UNREAD_NOTE = (
    "（图片附件；当前未配置可用的视觉模型，工作台无法读取画面内容。"
    "不要假装已经看到图片，可请用户用文字描述画面，或先在管理设置中启用 VLM 视觉模型。）"
)
IMAGE_FAILED_NOTE = (
    "（图片附件；视觉模型本次未能读取画面内容。不要假装已经看到图片；"
    "可请用户用文字描述，或稍后重新上传后再试。）"
)

# 视觉模型有时不抛异常，而是把「读不到 / OCR 失败 / Access Denied」写成一段说明文字返回。
UNREADABLE_SIGNALS = (
    "access denied",
    "ocr 识别失败",
    "ocr识别失败",
    "ocr 插件",
    "图片读取失败",
    "无法读取图片",
    "图片内容不可读",
    "未能获得可正常读取",
    "没有可核实的画面",
)


def vision_text_issue(text: str) -> str:
    """视觉模型返回的是否为失败说明；是则给出原因，否则返回空串。"""
    value = str(text or "").strip()
    if not value:
        return "视觉模型未返回图片描述"
    haystack = value.lower()
    for signal in UNREADABLE_SIGNALS:
        if signal in haystack:
            return f"视觉模型未读到画面内容（{signal}）"
    return ""


class AttachmentService:
    """附件存取。`namespace` 决定磁盘目录，`url_path` 决定前端访问地址。"""

    def __init__(self, repo: Any, uploads_dir: Path | str, *, namespace: str, record_kind: str, url_path: str,
                 prefix: str = "att"):
        self.repo = repo
        self.uploads_dir = Path(uploads_dir).resolve()
        self.namespace = namespace
        self.record_kind = record_kind
        self.url_path = url_path.rstrip("/")
        self.prefix = prefix

    @staticmethod
    def view(record: dict) -> dict:
        return {
            "id": record["id"],
            "name": str(record.get("name") or "附件"),
            "size": int(record.get("size") or 0),
            "kind": str(record.get("media_kind") or ("text" if record.get("text") else "file")),
            "preview": str(record.get("preview") or "")[:400],
            "url": str(record.get("url") or ""),
        }

    def upload(self, owner: str, filename: str, data: bytes, *, identifier: str | None = None) -> dict:
        name = Path(filename or "").name.strip()
        if not name:
            raise ValueError("请选择附件")
        if not data:
            raise ValueError("附件为空")
        if len(data) > MAX_UPLOAD:
            raise ValueError("单个附件最大 20MB")
        suffix = Path(name).suffix.lower()
        kind, text = "file", ""
        if suffix in {".txt", ".md", ".docx", ".pdf"}:
            pages = extract_document(name, data)
            text = "\n".join(content for _label, content in pages).strip()
            kind = "text"
        elif suffix in TEXT_SUFFIXES:
            for encoding in ("utf-8-sig", "gb18030"):
                try:
                    text = data.decode(encoding).strip()
                    break
                except UnicodeDecodeError:
                    continue
            if not text:
                raise ValueError("文本编码无法识别，请转换为 UTF-8")
            kind = "text"
        elif suffix in IMAGE_SUFFIXES:
            kind = "image"
        else:
            raise ValueError("支持文本、Markdown、DOCX、PDF 和图片附件")
        if kind == "text":
            text = text[:TEXT_LIMIT]
            if not text:
                raise ValueError("附件没有可读取的文字")
        aid = identifier or make_identifier(self.prefix)
        directory = self.uploads_dir / self.namespace / "attachments" / hashlib.sha256(owner.encode("utf-8")).hexdigest()[:16]
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{aid}{suffix}"
        path.write_bytes(data)
        record = self.repo.insert(owner, self.record_kind, {
            "name": name[:200], "size": len(data), "media_kind": kind, "suffix": suffix,
            "path": str(path), "text": text, "preview": text[:400],
            "url": f"{self.url_path}/{aid}",
        }, record_id=aid)
        return self.view(record)

    def path(self, owner: str, aid: str) -> tuple[dict, Path]:
        record = self.repo.get(owner, aid, self.record_kind)
        path = Path(str(record.get("path") or ""))
        if not path.is_file():
            raise ValueError("附件不存在或已过期")
        return record, path

    def resolve(self, owner: str, ids: list[str]) -> list[dict]:
        records = []
        for aid in dict.fromkeys(str(item).strip() for item in ids if str(item).strip()):
            records.append(self.repo.get(owner, aid, self.record_kind))
        return records

    def image_data_url(self, record: dict) -> str:
        path = Path(str(record.get("path") or ""))
        if not path.is_file():
            raise ValueError("图片附件不存在或已过期")
        data = path.read_bytes()
        if len(data) > VISION_IMAGE_LIMIT:
            raise ValueError("图片超过 8MB，无法直接读取，请压缩后重新上传")
        mime = mimetypes.guess_type(str(record.get("name") or ""))[0] or "image/png"
        return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"

    def enrich_images(self, owner: str, message: dict, parts: list[dict], *, describe=None,
                      focus: str = "", on_trace=None) -> bool:
        """把图片附件转成可读描述写进消息，供本轮与后续历史使用；描述按附件缓存。

        `describe(data_url, name, focus)` 返回描述文本；没有视觉模型时传 None，
        图片会被标成「未配置视觉模型」而不是假装看过。失败不中断对话。
        """
        message_parts = list(message.get("parts") or [])
        image_parts = [
            part for part in message_parts
            if part.get("type") == "attachment" and isinstance(part.get("attachment"), dict)
            and str(part["attachment"].get("kind")) == "image"
        ]
        if not image_parts:
            return False
        changed = False
        for part in message_parts:
            if part.get("type") != "attachment" or not isinstance(part.get("attachment"), dict):
                continue
            view = part["attachment"]
            if str(view.get("kind")) != "image":
                continue
            try:
                record = self.repo.get(owner, str(view.get("id") or ""), self.record_kind)
            except Exception:
                continue
            name = str(record.get("name") or "图片")
            cached_text = str(record.get("vision_text") or "").strip()
            if cached_text and vision_text_issue(cached_text):
                # 旧版本可能把失败说明当成描述缓存；先清掉，避免继续扩散。
                record = self.repo.update(owner, record, {"vision_text": None})
                cached_text = ""
            text, reason = cached_text, ""
            status, detail = "succeeded", f"{name} · 已读取"
            if text:
                pass
            elif describe is None:
                reason = "未配置视觉模型"
                text, status, detail = IMAGE_UNREAD_NOTE, "failed", reason
            else:
                issue = ""
                try:
                    text = str(describe(self.image_data_url(record), name, focus) or "").strip()[:4000]
                    issue = vision_text_issue(text)
                except Exception as exc:  # 视觉失败不能中断对话，降级为文字说明
                    text, issue = "", str(exc)[:200] or "图片读取失败"
                if issue:
                    reason = issue
                    text, status, detail = IMAGE_FAILED_NOTE, "failed", f"{name} · 未能读取"
                else:
                    self.repo.update(owner, record, {"vision_text": text})
                    status, detail = "succeeded", f"{name} · {len(text)} 字"
            part["text"] = text
            changed = True
            parts.append({"type": "tool", "name": "vision_describe", "label": "读取图片",
                          "status": status, "detail": detail})
            if on_trace:
                on_trace("image_described", {
                    "attachment_id": record["id"], "name": name, "status": status,
                    "cached": bool(status == "succeeded" and cached_text), "chars": len(text),
                    "reason": reason[:200],
                })
        if changed:
            self.repo.update(owner, message, {"parts": message_parts})
            message["parts"] = message_parts
        return changed

    @staticmethod
    def history_block(parts: list[dict]) -> str:
        """把附件 part 还原成给模型看的纯文本块（不含图片二进制）。"""
        chunks: list[str] = []
        for part in parts or []:
            if part.get("type") != "attachment":
                continue
            attachment = part.get("attachment") if isinstance(part.get("attachment"), dict) else {}
            name = str(attachment.get("name") or "附件")
            text = str(part.get("text") or "").strip()
            if text:
                chunks.append(f"【附件：{name}】\n{text}")
            else:
                chunks.append(f"【附件：{name}（{attachment.get('kind') or '文件'}）】")
        return "\n\n".join(chunks)