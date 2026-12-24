"""Per-run workspace policy. No state is shared across users or conversations."""
# MIT License
#
# Copyright (c) 2026 DeepSeek
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
from __future__ import annotations

import json
import logging
import math
import os
import re
import time


def _limit(name, default):
    try:
        value = float(os.getenv("ZLY_AI_VIDEO_STUDIO_ASSISTANT_MAX_" + name, default))
        return value if math.isfinite(value) and value > 0 else default
    except ValueError:
        return default


def strategy(message):
    parts = message.get("parts", [])
    prompt = " ".join(p.get("text", "") for p in parts if p.get("type") == "markdown")
    count = sum(p.get("type") == "attachment" for p in parts)
    if re.search(r"并行|分工|子代理|独立评审|parallel|subagent", prompt, re.I):
        return "parallel"
    if count > 1:
        return "batch"
    if re.search(r"研究|调研|交叉验证|综合分析|research", prompt, re.I):
        return "research"
    return "single" if count else "direct"


HINTS = {
    "direct": "直接处理用户请求，按需使用工具。",
    "single": "由主对话直接分析附件，优先使用已有资料。",
    "batch": "分批核对各附件，按来源归纳后合并，说明未覆盖的内容。",
    "research": "先确定证据缺口，再有针对性地检索或委派独立研究。",
    "parallel": "仅委派相互独立且材料充分的子任务，最后统一核对结果。",
}


def call_key(name, arguments):
    # Port of canonicalize/sortJsonValue from DeepSeek Harness repeat-tool-reminder.
    # Python's sort_keys recurses into objects and preserves array order.
    if name == "load_skill_reference":
        path = str(arguments.get("path") or "").strip().replace(chr(92), "/").removeprefix("./")
        arguments = {"path": path}
    elif name == "delegate_task":
        arguments = {"task": " ".join(str(arguments.get("task", "")).split())}
    elif name == "generate_image":
        arguments = {k: str(arguments.get(k) or "").strip() for k in ("prompt", "aspect_ratio")}
    return name, json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class RunPolicy:
    def __init__(self, message, state, credits, model):
        self.mode = strategy(message)
        self.state = state
        self.credits = credits
        self.model = model
        self.tokens = _limit("TOKENS", 200_000)
        self.cost = _limit("COST_CNY", 1.0)
        self.estimated = 0
        self.spent = 0
        self.seen = set()
        self.outputs = set()
        self.stale = 0
        self.delegates = 0
        self.resuming = False

    def account(self, usage, estimate=0):
        self.estimated += estimate
        if self.credits is not None and usage:
            try:
                meta = self.credits.call_usage_meta("llm", "assistant_chat", usage=usage, model=self.model)
                if isinstance(meta, dict) and meta.get("cost_cny") is not None:
                    self.spent = float(meta["cost_cny"])
            except Exception:
                logging.getLogger(__name__).warning("Workspace cost preview unavailable", exc_info=True)

    def pressure(self, usage):
        state = self.state
        return max(state.tool_calls / state.max_tool_calls, (state.steps - 1) / state.max_steps,
                   (time.monotonic() - state.started_at) / state.max_seconds,
                   max(usage.get("total_tokens", 0), self.estimated) / self.tokens, self.spent / self.cost)

    def can_delegate(self, pressure):
        return self.mode in {"parallel", "research"} and pressure < .8 and self.delegates < 3

    def available_tools(self, tools, pressure):
        hidden = set()
        if not self.can_delegate(pressure):
            hidden.add("delegate_task")
        if self.resuming:
            hidden.add("generate_image")
        return [t for t in tools if t["function"]["name"] not in hidden]

    def block(self, name, arguments, usage):
        pressure = self.pressure(usage)
        if pressure >= .9:
            return "预算接近上限，请依据现有材料收尾。"
        if name == "generate_image" and self.resuming:
            return "恢复任务时禁止自动重新生图，请核对上一轮任务。"
        if name == "delegate_task" and not self.can_delegate(pressure):
            return "请由主对话直接完成剩余工作。"
        key = call_key(name, arguments)
        if key in self.seen:
            return "相同调用已处理，请使用已有结果或说明缺口。"
        self.seen.add(key)
        if name == "delegate_task":
            self.delegates += 1
        return ""

    def observe(self, name, outcome):
        # Three consecutive non-progress results trigger finalization. Compare
        # returned evidence, not just the query, and ignore variable usage fields.
        data = outcome.data
        if isinstance(data, dict):
            data = data.get("results", data.get("report", data.get("content", data)))
        key = (name, json.dumps(data, sort_keys=True, ensure_ascii=False, default=str))
        duplicate = key in self.outputs
        self.outputs.add(key)
        self.stale = self.stale + 1 if duplicate or not outcome.ok or not data else 0
        return duplicate
