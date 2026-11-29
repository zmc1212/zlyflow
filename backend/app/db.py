"""SQLite connections for local projects, settings and optimistic revisions."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Sequence


class DictRow(dict):
    def __getitem__(self, key: Any) -> Any:
        return list(self.values())[key] if isinstance(key, int) else super().__getitem__(key)


class _CursorAdapter:
    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def fetchone(self) -> DictRow | None:
        row = self._cursor.fetchone()
        return DictRow(row) if row is not None else None

    def fetchall(self) -> list[DictRow]:
        return [DictRow(row) for row in self._cursor.fetchall()]


class DbConnection:
    dialect = "sqlite"

    def __init__(self, raw: sqlite3.Connection) -> None:
        self._raw = raw

    def execute(self, sql: str, parameters: Sequence[Any] | None = None, *, for_update: bool = False) -> _CursorAdapter:
        # Writers acquire BEGIN IMMEDIATE in the repository transaction.
        return _CursorAdapter(self._raw.execute(sql, parameters or ()))

    def executescript(self, script: str) -> None:
        self._raw.executescript(script)

    def __enter__(self) -> DbConnection:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self._raw.commit()
            else:
                self._raw.rollback()
        finally:
            self._raw.close()


class SqliteDatabase:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def connection(self) -> DbConnection:
        raw = sqlite3.connect(self.path, timeout=30)
        raw.row_factory = sqlite3.Row
        raw.execute("PRAGMA foreign_keys = ON")
        raw.execute("PRAGMA busy_timeout = 10000")
        raw.execute("PRAGMA synchronous = NORMAL")
        # WAL lets media-library reads proceed while an edit transaction is open; it is
        # persistent per database file, so re-stating it per connection is a cheap no-op.
        raw.execute("PRAGMA journal_mode = WAL")
        return DbConnection(raw)

    def ensure_index(self, connection: DbConnection, table: str, name: str, columns: str) -> None:
        connection.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})")
