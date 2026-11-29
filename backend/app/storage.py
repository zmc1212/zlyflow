"""Local SQLite settings shared by the drama library and editing engine."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .db import DbConnection, SqliteDatabase


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class JobStore:
    def __init__(self, database: Path) -> None:
        self._db = SqliteDatabase(Path(database))
        self.database_path = self._db.path
        with self.connection() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS llm_provider_settings (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    enabled INTEGER NOT NULL DEFAULT 0,
                    base_url TEXT NOT NULL DEFAULT 'https://api-inference.modelscope.cn/v1',
                    api_key_encrypted TEXT,
                    model TEXT NOT NULL DEFAULT 'Qwen/Qwen2.5-72B-Instruct',
                    last_test_status TEXT,
                    last_test_message TEXT,
                    last_test_at TEXT,
                    updated_at TEXT NOT NULL
                );
            """)
            connection.execute(
                "INSERT OR IGNORE INTO llm_provider_settings (id, updated_at) VALUES (1, ?)",
                (now(),),
            )

    def connection(self) -> DbConnection:
        return self._db.connection()

    def get_llm_settings(self) -> dict:
        with self.connection() as connection:
            row = connection.execute("SELECT * FROM llm_provider_settings WHERE id = 1").fetchone()
        data = dict(row)
        data["enabled"] = bool(data["enabled"])
        return data

    def update_llm_settings(self, values: dict | None = None, **kwargs: Any) -> dict:
        allowed = {
            "enabled", "base_url", "api_key_encrypted", "model",
            "last_test_status", "last_test_message", "last_test_at",
        }
        merged = dict(values) if isinstance(values, dict) else {}
        merged.update(kwargs)
        updates = {key: value for key, value in merged.items() if key in allowed}
        updates["updated_at"] = now()
        assignment = ", ".join(f"{key} = ?" for key in updates)
        with self.connection() as connection:
            connection.execute(f"UPDATE llm_provider_settings SET {assignment} WHERE id = 1", tuple(updates.values()))
        return self.get_llm_settings()
