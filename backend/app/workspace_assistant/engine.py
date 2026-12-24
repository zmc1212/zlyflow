"""Private, one-run bridge to the official DSH AgentLoop. No network listener."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
from threading import Thread

from .protocol import ASSISTANT_TOOLS

WORKER = Path(__file__).resolve().parents[2] / "workspace_dsh" / "worker.mjs"
EXECUTABLE = {"knowledge_read", "knowledge_search", "load_skill_reference", "delegate_task", "generate_image"}
SCHEMAS = [tool["function"] for tool in ASSISTANT_TOOLS if tool["function"]["name"] in EXECUTABLE]


class WorkspaceLoop:
    """A model step is entered only when DSH requests it. No replay after startup."""

    def __init__(self):
        self.process = None
        self.reader = None
        self.events = Queue(maxsize=16)
        self.pending = None
        self.name = "legacy"

    def start(self, prompt, *, state=None, complete=None):
        self.context = {}
        self.completion_started = False
        mode = os.getenv("ZLY_WORKSPACE_ENGINE", "dsh").strip().lower()
        if mode == "legacy":
            return
        if mode not in {"auto", "dsh"}:
            raise ValueError("未知创作空间内核配置")
        try:
            node = shutil.which("node")
            if not node:
                raise RuntimeError("找不到 Node.js")
            env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "TEMP", "TMP", "LANG"}}
            self.process = subprocess.Popen(
                [node, "--max-old-space-size=192", str(WORKER)], cwd=WORKER.parent, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.reader = Thread(target=self._read, daemon=True)
            self.reader.start()
            self._send(kind="start", prompt=prompt or "请继续", schemas=SCHEMAS, state=state or {})
            self.pending = self._next()
            if self.pending.get("kind") == "compact":
                self.completion_started = True
                self._send(kind="completion", text=complete(self.pending["messages"]))
                self.pending = self._next()
            self.context = self.pending.get("context") or {}
            if self.pending.get("kind") != "model" or self.pending.get("step") != 0:
                raise RuntimeError("DSH 初始化响应无效")
            self.name = "dsh"
        except (OSError, RuntimeError, ValueError):
            self.close()
            self.pending = None
            if mode == "dsh" or self.completion_started:
                raise
            logging.getLogger(__name__).warning("DSH unavailable before first step, using legacy", exc_info=True)

    def _read(self):
        try:
            for line in self.process.stdout:
                self.events.put(json.loads(line))
        finally:
            self.events.put(None)

    def _send(self, **packet):
        self.process.stdin.write((json.dumps(packet, ensure_ascii=False) + "\n").encode())
        self.process.stdin.flush()

    def _next(self):
        try:
            event = self.events.get(timeout=15)
        except Empty:
            raise RuntimeError("DSH 内核运行超时") from None
        if not isinstance(event, dict):
            raise RuntimeError("DSH 内核已退出，请检查 Node.js 和运行时依赖")
        return event

    def steps(self, limit):
        for step in range(limit):
            if self.name == "dsh" and (self.pending.get("kind") != "model" or self.pending.get("step") != step):
                raise RuntimeError("DSH 请求步骤不同步")
            yield step

    def visible_tools(self, tools):
        if self.name == "legacy":
            return tools
        # The two UI-only replies are parsed by FastAPI, never executed as tools.
        visible = set(self.pending["tools"]) | {"ask_question", "cite_sources"}
        return [tool for tool in tools if tool["function"]["name"] in visible]

    def dispatch(self, text, calls, allowed, results):
        """Return one result per original call, including rejected schema or guard checks."""
        if self.name == "legacy":
            for tool in calls:
                yield tool, tool.name in allowed
            return
        step = self.pending["step"] + 1
        self._send(kind="reply", text=text, calls=[call.model_dump() for call in calls], tools=sorted(allowed))
        event = self._next()
        for index, tool in enumerate(calls):
            match = event["kind"] == "tool" and event["id"] == f"{step}-{index}"
            if match and (event["name"] != tool.name or event["args"] != tool.arguments):
                raise RuntimeError("DSH 工具参数不一致")
            yield tool, match and tool.name in allowed
            if match:
                self._send(kind="result", content=results[index]["result"])
                event = self._next()
        if event["kind"] != ("model" if calls else "done"):
            raise RuntimeError("DSH 工具批次未正常结束")
        self.pending = event

    def delegate(self, task, complete):
        # Called only from an approved delegate_task while its DSH handler waits.
        self._send(kind="delegate", task=task)
        event = self._next()
        if event["kind"] == "child":
            try:
                text = complete(event["messages"])
            except Exception:
                self._send(kind="completion", text="")
                self._next()
                raise
            self._send(kind="completion", text=text)
            event = self._next()
        if event.get("kind") != "report" or not event.get("report"):
            raise RuntimeError("DSH 子代理没有返回有效报告")
        return event["report"]

    def close(self):
        proc = self.process
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        if self.reader:
            self.reader.join(timeout=1)
        proc.stdout.close()
        self.process = None
