"""历史压缩检查点。

压缩不会删除原始消息：它只向 append-only 轨迹追加一个 compaction 事件，
记录覆盖到哪条消息、摘要内容和压缩前后 token。后续上下文装配使用最新
检查点 + 其后的消息；更早的原文仍可在 Trajectory 中查看。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .tokens import clip_text, estimate_tokens
from .trace import TraceStore

logger = logging.getLogger(__name__)


@dataclass
class Checkpoint:
    summary: str
    covered_sequence: int = 0
    covered_message_ids: list[str] = field(default_factory=list)
    tokens_before: int = 0
    tokens_after: int = 0
    method: str = "model"
    created_at: str = ""
    event_seq: int = 0

    def to_payload(self) -> dict:
        return {
            "summary": self.summary,
            "covered_sequence": self.covered_sequence,
            "covered_message_ids": self.covered_message_ids,
            "tokens_before": self.tokens_before,
            "tokens_after": self.tokens_after,
            "method": self.method,
        }

    @classmethod
    def from_payload(cls, payload: dict, event_seq: int = 0) -> "Checkpoint":
        return cls(
            summary=str(payload.get("summary") or ""),
            covered_sequence=int(payload.get("covered_sequence") or 0),
            covered_message_ids=[str(item) for item in payload.get("covered_message_ids") or []],
            tokens_before=int(payload.get("tokens_before") or 0),
            tokens_after=int(payload.get("tokens_after") or 0),
            method=str(payload.get("method") or "model"),
            created_at=str(payload.get("created_at") or ""),
            event_seq=event_seq,
        )


class Compactor:
    def __init__(self, llm: Any, trace: TraceStore, *, keep_recent: int = 8):
        self.llm = llm
        self.trace = trace
        self.keep_recent = max(2, keep_recent)

    def latest(self, owner: str, session_id: str) -> Checkpoint | None:
        event = self.trace.latest(owner, session_id, "compaction")
        if not event:
            return None
        checkpoint = Checkpoint.from_payload(event["payload"], event["seq"])
        checkpoint.created_at = event["created_at"]
        return checkpoint

    def maybe_compact(
        self,
        owner: str,
        run: dict,
        history: list[dict],
        checkpoint: Checkpoint | None,
        *,
        threshold_tokens: int,
    ) -> tuple[Checkpoint | None, dict | None]:
        session_id = run["session_id"]
        cutoff = checkpoint.covered_sequence if checkpoint else 0
        messages = [
            message for message in history
            if int(message.get("sequence") or 0) > cutoff
            and message.get("id") != run.get("message_id")
            and self._content(message).strip()
        ]
        if len(messages) <= self.keep_recent:
            return checkpoint, None
        older = messages[:-self.keep_recent]
        tokens_before = sum(estimate_tokens(self._content(message)) + 8 for message in older)
        if tokens_before < threshold_tokens and len(older) < 12:
            return checkpoint, None

        summary, usage, method = self._summarize(run, older, checkpoint)
        covered_sequence = max(int(message.get("sequence") or 0) for message in older)
        covered_ids = [str(message.get("id") or "") for message in older]
        tokens_after = estimate_tokens(summary)
        event = self.trace.append(owner, session_id, run["id"], "compaction", {
            "summary": summary,
            "covered_sequence": covered_sequence,
            "covered_message_ids": covered_ids,
            "tokens_before": tokens_before,
            "tokens_after": tokens_after,
            "method": method,
            "usage": usage,
        })
        next_checkpoint = Checkpoint(
            summary=summary,
            covered_sequence=covered_sequence,
            covered_message_ids=covered_ids,
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            method=method,
            created_at=event["created_at"],
            event_seq=event["seq"],
        )
        return next_checkpoint, {"usage": usage, "method": method, "event": event, "checkpoint": next_checkpoint}

    def _summarize(self, run: dict, older: list[dict], checkpoint: Checkpoint | None) -> tuple[str, dict, str]:
        previous = checkpoint.summary if checkpoint else ""
        dialogue_parts = []
        dialogue_chars = 0
        for message in reversed(older[-40:]):
            role = "用户" if message.get("role") == "user" else "助手"
            text = clip_text(self._content(message).replace("\n", " "), 2_000)[0]
            if dialogue_chars + len(text) > 30_000:
                break
            dialogue_parts.append(f"{role}：{text}")
            dialogue_chars += len(text)
        dialogue = list(reversed(dialogue_parts))
        system = (
            "你是对话上下文压缩器。把旧对话压缩成一份结构化检查点，供后续继续对话使用。\n"
            "必须保留：用户目标与偏好、已确认事实与设定、重要约束、已做决定、未完成事项、重要数字与专有名词、知识库引用片段 ID。\n"
            "不要编造；不要遗漏会改变后续回答的关键信息；用简体中文；控制在 1200 字以内。"
        )
        user = ""
        if previous:
            user += "已有检查点（合并进新检查点）：\n" + clip_text(previous, 2_000)[0] + "\n\n"
        user += "需要压缩的旧对话：\n" + "\n".join(dialogue)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        model_id = str((run.get("selections") or {}).get("model_id") or "")
        try:
            caller = getattr(self.llm, "assistant_chat_with_meta", None)
            if callable(caller):
                result = caller(messages, model_id, None, response_schema=None, tools=None, enable_search=False)
                raw_text = getattr(result, "content", "")
                # 供应商异常时可能回传非字符串（例如测试替身或上游错误对象）；
                # 不能把它的 repr 当成摘要写进检查点。
                text = raw_text.strip() if isinstance(raw_text, str) else ""
                usage = getattr(result, "usage", None) or {}
            else:
                text = (self.llm.assistant_chat(messages, model_id) or "").strip()
                prompt_tokens = estimate_tokens(system) + estimate_tokens(user)
                completion_tokens = estimate_tokens(text)
                usage = {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                    "estimated": True,
                }
            if text:
                return clip_text(text, 6_000)[0], usage if isinstance(usage, dict) else {}, "model"
        except Exception:
            logger.warning("context compaction model call failed; falling back", exc_info=True)
        return self._fallback(older, checkpoint), {}, "fallback"

    @staticmethod
    def _fallback(older: list[dict], checkpoint: Checkpoint | None) -> str:
        """规则摘要：模型不可用时的兜底，必须覆盖首尾。

        只取末尾若干条会把用户最开始的创作目标与设定整段丢掉（这些恰恰是最该
        保留的部分）。这里改成「最早 5 条 + 中间抽样 + 最近 10 条」，去重保序。
        """
        lines = ["【自动压缩检查点】"]
        if checkpoint and checkpoint.summary:
            lines.append("此前检查点：" + clip_text(checkpoint.summary, 1_000)[0])
        if len(older) <= 15:
            picks = list(older)
        else:
            head = list(older[:5])
            tail = list(older[-10:])
            middle = older[5:-10]
            step = max(1, len(middle) // 5)
            picks = head + list(middle[::step])[:5] + tail
        seen: set[str] = set()
        for message in picks:
            identifier = str(message.get("id") or "")
            if identifier and identifier in seen:
                continue
            seen.add(identifier)
            text = clip_text(Compactor._content(message).replace("\n", " "), 240)[0]
            lines.append(f"- {'用户' if message.get('role') == 'user' else '助手'}：{text}")
        lines.append("- 原始对话仍保留在运行轨迹中，可继续追问细节。")
        return "\n".join(lines)

    @staticmethod
    def _content(message: dict) -> str:
        chunks: list[str] = []
        for part in message.get("parts") or []:
            kind = part.get("type")
            if kind == "markdown":
                text = str(part.get("text") or "").strip()
                if text:
                    chunks.append(text)
            elif kind == "attachment":
                attachment = part.get("attachment") if isinstance(part.get("attachment"), dict) else {}
                body = str(part.get("text") or "").strip()
                if body:
                    chunks.append(f"【附件：{attachment.get('name') or '附件'}】\n{body}")
        return "\n\n".join(chunks).strip()
