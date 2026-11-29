"""统一的本机 API 异常映射：drama 与 standalone 两个路由层共用同一套语义。

服务层抛出的冲突类异常映射为 409，参数/环境类异常映射为 400；此前 KeyError、
TypeError 等会带着英文 traceback 摘要裸露为 500，现在统一给出可读的 400 语义。
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import HTTPException


def call_core(function: Callable, args: tuple = (), kwargs: dict | None = None,
              conflicts: tuple = (FileExistsError,), bad_requests: tuple = (ValueError, OSError)) -> Any:
    try:
        return function(*args, **(kwargs or {}))
    except HTTPException:
        raise
    except conflicts as error:
        raise HTTPException(409, str(error)) from error
    except bad_requests as error:
        raise HTTPException(400, str(error)) from error
    except (KeyError, TypeError) as error:
        raise HTTPException(400, f'请求参数或本地数据状态不合法：{error!r}') from error
