"""Single-machine smart editing app: local projects, local media, local SQLite."""
from __future__ import annotations

import os

APP_TITLE = os.environ.get('ZLY_LOCAL_APP_TITLE', "ZLY 智能剪辑")
APP_VERSION = "1.0.2"
LOCAL_USER = {"id": "local", "role": "super_admin", "name": "本机用户"}
