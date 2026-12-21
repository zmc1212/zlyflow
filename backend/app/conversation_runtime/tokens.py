"""轻量 token 估算。

不引入 tokenizer 依赖：中文按 1 字 ≈ 1 token，其他字符按 4 字符 ≈ 1 token。
用于上下文预算和压缩触发，不用于计费（计费仍使用供应商返回的真实 usage）。
"""
from __future__ import annotations

import re

_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def estimate_tokens(text: str) -> int:
    value = str(text or "")
    if not value:
        return 0
    cjk = len(_CJK.findall(value))
    other = len(value) - cjk
    return cjk + max(1, (other + 3) // 4)


def message_tokens(role: str, content: str) -> int:
    return 4 + estimate_tokens(role) + estimate_tokens(content)


def clip_text(text: str, limit: int, suffix: str = "\n…（内容已截断）") -> tuple[str, bool]:
    value = str(text or "")
    if limit <= 0 or len(value) <= limit:
        return value, False
    return value[:max(0, limit - len(suffix))] + suffix, True
