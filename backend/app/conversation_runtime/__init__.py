"""DSH 式对话运行时：append-only 轨迹、上下文装配、压缩检查点、工具与运行状态机。

这里只提供与业务无关的运行时原语；账号、积分、资源库和具体工具仍由各助手模块注入。
"""

from .compaction import Checkpoint, Compactor
from .context import DECISION_CHARS_LIMIT, ContextAssembler, ContextBundle, clip_decisions
from .state import RunBudgetError, RunState
from .tools import ToolOutcome, ToolRegistry, ToolSpec
from .tokens import clip_text, estimate_tokens, message_tokens
from .trace import TraceStore

__all__ = [
    "Checkpoint",
    "Compactor",
    "ContextAssembler",
    "ContextBundle",
    "DECISION_CHARS_LIMIT",
    "clip_decisions",
    "RunBudgetError",
    "RunState",
    "ToolOutcome",
    "ToolRegistry",
    "ToolSpec",
    "TraceStore",
    "clip_text",
    "estimate_tokens",
    "message_tokens",
]
