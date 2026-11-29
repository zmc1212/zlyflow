"""Manager-owned headful Chrome channel for Douyin publication.

The manager retains one dedicated Chrome configuration per video publishing
account and drives the creator page over CDP. Production stays with the
configured AI agent.

本目录是由原单文件 browser_channel.py 拆出的包：符号按职责放在 common /
connection / copywriting / upload_driver / cover / verification / flows 子模块，
并在下方 re-export 到包命名空间，保持既有导入路径兼容
（`from .browser_channel import X` 与 `from backend.app.drama.browser_channel
import X` 均指向同一对象）。函数对象以包命名空间为全局作用域重建
（types.FunctionType），因此 `patch.object(browser_channel, 'name', ...)`
等运行时打补丁行为与拆分前的单模块完全一致。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import types as _types
import unicodedata
import uuid
from pathlib import Path

import requests
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from .. import douyin_topics, final_review, manager_publications, publication
from ..library import JSON_LOCK, atomic_json, digest, read_json, safe_path, stamp

from . import common, connection, copywriting, upload_driver, cover, verification, flows

# 组合顺序即子模块依赖顺序（common 无依赖；connection/copywriting 依赖 common；
# upload_driver 依赖 common/copywriting；cover 依赖 common；verification 与 flows
# 依赖以上全部）。后组合的子模块若从兄弟模块导入了同名符号会被跳过，保证每个
# 符号只保留定义点生成的绑定，运行时全局查找全部落在包命名空间。
_CHANNEL_SUBMODULES = (common, connection, copywriting, upload_driver,
                       cover, verification, flows)


def _compose_channel_submodule(module) -> None:
    """Re-export a submodule's top-level definitions into the package namespace."""
    for name, value in list(vars(module).items()):
        if name.startswith('__') or name in globals():
            continue
        if isinstance(value, _types.FunctionType):
            func = _types.FunctionType(value.__code__, globals(), value.__name__,
                                       value.__defaults__, value.__closure__)
            func.__doc__ = value.__doc__
            func.__qualname__ = value.__qualname__
            func.__kwdefaults__ = value.__kwdefaults__
            func.__dict__.update(value.__dict__)
            value = func
        globals()[name] = value


for _submodule in _CHANNEL_SUBMODULES:
    _compose_channel_submodule(_submodule)

__all__ = [
    'CREATOR_ORIGIN',
    'UPLOAD_URL',
    'MANAGE_URL',
    'TITLE_SELECTOR',
    'EDITOR_SELECTOR',
    'TOPIC_ROW_SELECTOR',
    'TOPIC_LOOKUP_SECONDS',
    'COVER_STEPS',
    'COVER_CONTROL_SELECTOR',
    'AI_COVER_TIMEOUT',
    'AI_COVER_FINISH_TIMEOUT',
    'CHROME_FLAGS',
    'LOGIN_HINTS',
    'UPLOAD_ERRORS',
    'SECURITY_HINTS',
    'DRAFT_SAVE_TEXTS',
    'DRAFT_SAVED_HINTS',
    'DRAFT_RESUME_TEXTS',
    'ChannelError',
    'AccountIdentityError',
    'UnverifiedPublish',
    'chrome_candidates',
    'chrome_path',
    'LEGACY_PROFILE_NAME',
    'ACCOUNT_PROFILE_ROOT_NAME',
    'ACCOUNT_BINDINGS_NAME',
    'profile_dir',
    'status',
    'launch',
    'profile_status',
    'launch_custom_profile',
    'CREATOR_IDENTITY_ENDPOINTS',
    'CREATOR_DISPLAY_ENDPOINT',
    'CDP',
    'prepare',
    'latest_preparation',
    'publish',
    'abandon',
]
