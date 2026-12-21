"""工具注册表。

工具声明只描述能力与输出上限；鉴权、计费、审批仍由业务层决定。当前创作空间
只注册只读工具，后续可扩展 write/external 类型并在执行前要求用户确认。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ..director_assistant.repository import dumps


@dataclass(frozen=True)
class ToolSpec:
    name: str
    label: str
    description: str
    kind: str = "read"
    max_output_chars: int = 30_000
    requires_approval: bool = False
    handler: Callable[..., Any] | None = None


@dataclass
class ToolOutcome:
    ok: bool
    data: Any
    content: str
    chars: int
    truncated: bool = False
    error: str = ""


class ToolRegistry:
    def __init__(self):
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if not spec.name or spec.handler is None:
            raise ValueError("工具必须有名称和处理器")
        if spec.kind not in {"read", "write", "external"}:
            raise ValueError("工具类型必须为 read/write/external")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def labels(self) -> dict[str, str]:
        return {name: spec.label for name, spec in self._specs.items()}

    def execute(self, name: str, arguments: dict, *, owner: str, run: dict, sources: dict) -> ToolOutcome:
        spec = self._specs.get(name)
        if spec is None:
            message = f"未注册的工具：{name}"
            return ToolOutcome(False, {"error": message}, dumps({"error": message}), len(message), error=message)
        try:
            data = spec.handler(owner=owner, run=run, arguments=arguments or {}, sources=sources)
        except Exception as exc:
            message = str(exc)[:1500] or "工具执行失败"
            return ToolOutcome(False, {"error": message}, dumps({"error": message}), len(message), error=message)
        content = data if isinstance(data, str) else dumps(data)
        content, truncated = _clip_content(content, spec.max_output_chars)
        return ToolOutcome(True, data, content, len(content), truncated=truncated)


def _clip_content(content: str, limit: int) -> tuple[str, bool]:
    if limit <= 0 or len(content) <= limit:
        return content, False
    note = "\n…（工具结果已截断，完整内容见运行轨迹）"
    return content[: max(0, limit - len(note))] + note, True
