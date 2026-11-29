"""Local adapters used by the editing service; no remote database connections."""
from __future__ import annotations

import datetime
from typing import Any

from .. import config
from ..db import SqliteDatabase


def now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def query_one(sql: str, params: tuple | list | None = None) -> dict[str, Any] | None:
    with SqliteDatabase(config.settings.data_dir / "smart-edit.db").connection() as connection:
        return connection.execute(sql.replace("%s", "?"), params).fetchone()


def execute_sql(sql: str, params: tuple | list | None = None) -> int:
    with SqliteDatabase(config.settings.data_dir / "smart-edit.db").connection() as connection:
        return connection.execute(sql.replace("%s", "?"), params).rowcount
