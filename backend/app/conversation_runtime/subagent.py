"""子代理：独立上下文完成一个自包含任务，不继承父对话历史。

第一版不做递归子代理，也不暴露工具循环；它会把任务、所选 Skill/专家和
预检索到的知识库片段装配成独立提示词，调用一次模型返回精炼报告。用量由
调用方合并进父轮计费。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ..director_assistant.repository import dumps
from .tokens import clip_text, estimate_tokens

logger = logging.getLogger(__name__)


@dataclass
class SubagentResult:
    ok: bool
    task: str
    role: str
    report: str = ""
    usage: dict = field(default_factory=dict)
    citations: list[dict] = field(default_factory=list)
    error: str = ""


class SubagentRunner:
    def __init__(self, llm: Any, knowledge: Any):
        self.llm = llm
        self.knowledge = knowledge

    def run(self, owner: str, parent_run: dict, task: str, *, role: str = "", max_report_chars: int = 6_000) -> SubagentResult:
        task = str(task or "").strip()
        role = str(role or "").strip()[:200]
        if not task:
            return SubagentResult(False, task, role, error="请提供子任务说明")
        selections = parent_run.get("selections") or {}
        snapshot = parent_run.get("resource_snapshot") or {}
        knowledge_ids = selections.get("knowledge_ids") or []
        citations: list[dict] = []
        if knowledge_ids:
            try:
                citations = self.knowledge.search(owner, knowledge_ids, task, limit=6)
            except Exception as exc:
                return SubagentResult(False, task, role, error=str(exc)[:500])

        skill = snapshot.get("skill") if isinstance(snapshot.get("skill"), dict) else None
        expert = snapshot.get("expert") if isinstance(snapshot.get("expert"), dict) else None
        system = (
            "你是「创作空间」的子代理，独立完成一个自包含的子任务。"
            "你没有与用户的父对话历史，不能向用户反问；只能依据任务说明、Skill、专家视角和参考资料工作。"
        )
        if role:
            system += f"\n你的角色：{role}"
        if skill:
            system += "\n必须遵循的 Skill 方法：\n" + clip_text(str(skill.get("instructions") or ""), 12_000)[0]
        if expert:
            system += "\n专业视角：\n" + clip_text(str(expert.get("instructions") or ""), 4_000)[0]
        system += (
            "\n输出要求：直接给出可交付结果，不要复述任务说明；资料不足时明确列出假设，不要编造；"
            "用简体中文，结构清晰；除非任务要求更长，控制在 1200 字以内。"
        )
        user = "任务：\n" + clip_text(task, 8_000)[0]
        if citations:
            user += "\n\n可引用的知识库片段（引用时标注文件名与片段ID）：\n" + dumps(citations)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        model_id = str(selections.get("model_id") or "")
        try:
            caller = getattr(self.llm, "assistant_chat_with_meta", None)
            if callable(caller):
                result = caller(messages, model_id, None, response_schema=None, tools=None, enable_search=False)
                text = (getattr(result, "content", "") or "").strip()
                usage = getattr(result, "usage", None)
                usage = usage if isinstance(usage, dict) else {}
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
            if not text:
                return SubagentResult(False, task, role, usage=usage, citations=citations, error="子代理没有返回内容")
            return SubagentResult(True, task, role, report=clip_text(text, max_report_chars)[0], usage=usage, citations=citations)
        except Exception as exc:
            logger.warning("subagent run failed", exc_info=True)
            return SubagentResult(False, task, role, error=str(exc)[:1_000])
