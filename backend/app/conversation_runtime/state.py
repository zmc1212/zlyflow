"""运行状态机与预算。

Run 的 status 仍保持 queued/running/终态，phase 记录更细的阶段，供 SSE、
Trajectory 和排障使用。预算超限抛 RunBudgetError，由业务层转成可读错误。
"""
from __future__ import annotations

import os
import time


class RunBudgetError(RuntimeError):
    def __init__(self, message: str, *, code: str = "budget_exceeded") -> None:
        super().__init__(message)
        self.code = code


_ALLOWED = {
    "queued": {"assembling", "failed", "cancelled"},
    "assembling": {"compacting", "calling_model", "failed", "cancelled"},
    "compacting": {"assembling", "calling_model", "failed", "cancelled"},
    "calling_model": {"calling_model", "executing_tools", "finalizing", "failed", "cancelled"},
    "executing_tools": {"calling_model", "finalizing", "failed", "cancelled"},
    "finalizing": {"succeeded", "failed", "cancelled", "interrupted"},
    "succeeded": set(),
    "failed": set(),
    "cancelled": set(),
    "interrupted": set(),
}
TERMINAL_PHASES = {"succeeded", "failed", "cancelled", "interrupted"}


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


class RunState:
    def __init__(self, *, max_steps: int | None = None, max_tool_calls: int | None = None, max_seconds: int | None = None):
        self.phase = "queued"
        self.steps = 0
        self.tool_calls = 0
        self.started_at = time.monotonic()
        # 模型按需读取 Skill 参考文件时往往一次只取一个文件，默认步数需覆盖多文件技能。
        self.max_steps = max_steps if max_steps is not None else _env_int("ZLY_AI_VIDEO_STUDIO_ASSISTANT_MAX_STEPS", 14)
        self.max_tool_calls = max_tool_calls if max_tool_calls is not None else _env_int("ZLY_AI_VIDEO_STUDIO_ASSISTANT_MAX_TOOL_CALLS", 12)
        self.max_seconds = max_seconds if max_seconds is not None else _env_int("ZLY_AI_VIDEO_STUDIO_ASSISTANT_MAX_SECONDS", 600)

    @property
    def terminal(self) -> bool:
        return self.phase in TERMINAL_PHASES

    def enter(self, phase: str) -> str:
        if phase not in _ALLOWED:
            raise RunBudgetError(f"未知运行阶段：{phase}", code="invalid_phase")
        if phase not in _ALLOWED[self.phase]:
            raise RunBudgetError(f"运行阶段不能从 {self.phase} 进入 {phase}", code="invalid_transition")
        self.phase = phase
        return phase

    def next_step(self) -> int:
        self.steps += 1
        if self.steps > self.max_steps:
            raise RunBudgetError("本轮步骤过多，请缩小问题或分阶段继续", code="step_budget")
        return self.steps

    def count_tool_call(self) -> int:
        self.tool_calls += 1
        if self.tool_calls > self.max_tool_calls:
            raise RunBudgetError("本轮工具调用过多，请缩小问题或分阶段继续", code="tool_budget")
        return self.tool_calls

    def check_time(self) -> None:
        if time.monotonic() - self.started_at > self.max_seconds:
            raise RunBudgetError("本轮运行时间过长，请缩小问题或分阶段继续", code="time_budget")
