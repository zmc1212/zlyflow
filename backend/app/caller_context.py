"""请求级调用方身份上下文。

BYOK（企业自带 Key）解析需要知道“这次 LLM 调用是谁发起的”。Web 路由统一在
``current_user`` 依赖里调用 :func:`set_caller`；``asyncio.to_thread`` 与在请求
上下文中创建的后台 Task 会自动复制 contextvar，因此请求链路内无需逐点传递。
worker 等独立后台线程在任务入口显式 set（取任务/操作的 owner）。

取不到调用方身份时一律回退平台 Key（现状行为），这是有意设计：BYOK 是可选
叠加，不允许身份缺失导致任务失败。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Iterator

_caller_user_id: ContextVar[str | None] = ContextVar("caller_user_id", default=None)


def current_caller() -> str | None:
    """当前请求/后台任务的调用方用户 ID；无身份上下文时返回 None。"""
    return _caller_user_id.get()


def set_caller(user_id: str | None) -> Token[str | None]:
    return _caller_user_id.set(str(user_id) if user_id else None)


def reset_caller(token: Token[str | None]) -> None:
    _caller_user_id.reset(token)


@contextmanager
def caller_scope(user_id: str | None) -> Iterator[None]:
    """以指定身份执行一段代码；用于 worker 后台线程与测试。"""
    token = set_caller(user_id)
    try:
        yield
    finally:
        reset_caller(token)


class CallerContext:
    """简单线程级作用域，供无法用 with 包裹的回调式入口手动开合。"""

    def __init__(self, user_id: str | None) -> None:
        self._user_id = user_id
        self._token: Token[str | None] | None = None
        self._lock = threading.Lock()

    def __enter__(self) -> "CallerContext":
        with self._lock:
            self._token = set_caller(self._user_id)
        return self

    def __exit__(self, *_exc: object) -> None:
        with self._lock:
            if self._token is not None:
                reset_caller(self._token)
                self._token = None
