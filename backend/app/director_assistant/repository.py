from __future__ import annotations

import json
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from typing import Any


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def identifier(prefix: str = "as") -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class AssistantConflict(ValueError):
    pass


class AssistantNotFound(ValueError):
    pass


class AssistantRepository:
    """Local editing and transcription records with optimistic revisions."""

    def __init__(self, store: Any):
        self.store = store
        with store.connection() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS ai_assistant_records (
                id VARCHAR(96) PRIMARY KEY, owner_id VARCHAR(64) NOT NULL,
                kind VARCHAR(32) NOT NULL, parent_id VARCHAR(96) NOT NULL DEFAULT '',
                status VARCHAR(32) NOT NULL DEFAULT 'ready', version INTEGER NOT NULL DEFAULT 1,
                payload_json LONGTEXT NOT NULL, created_at VARCHAR(64) NOT NULL,
                updated_at VARCHAR(64) NOT NULL)""")
            for name, columns in [
                ("idx_assistant_owner_kind", "owner_id, kind, updated_at"),
                ("idx_assistant_parent", "parent_id, kind, created_at"),
            ]:
                store._db.ensure_index(conn, "ai_assistant_records", name, columns)

    @contextmanager
    def transaction(self):
        with self.store.connection() as conn:
            if conn.dialect == "sqlite":
                conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def decode(row: Any) -> dict:
        return {
            **json.loads(row["payload_json"]), "id": row["id"], "kind": row["kind"],
            "status": row["status"], "version": row["version"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def get(self, owner: str, record_id: str, kind: str | None = None, *, shared=False, conn=None, lock=False) -> dict:
        with nullcontext(conn) if conn is not None else self.store.connection() as db:
            row = db.execute(
                "SELECT * FROM ai_assistant_records WHERE id=? AND (owner_id=? OR owner_id=?)",
                (record_id, owner, "" if shared else owner), for_update=lock,
            ).fetchone()
        if not row or (kind and row["kind"] != kind) or row["status"] == "deleted":
            raise AssistantNotFound("内容不存在或无权访问")
        return self.decode(row)

    def list(self, owner: str, kind: str, *, parent: str | None = None, shared=False, limit=200, conn=None) -> list[dict]:
        sql = "SELECT * FROM ai_assistant_records WHERE kind=? AND status<>'deleted' AND (owner_id=? OR owner_id=?)"
        args: list[Any] = [kind, owner, "" if shared else owner]
        if parent is not None:
            sql += " AND parent_id=?"
            args.append(parent)
        sql += " ORDER BY created_at, id LIMIT ?"
        args.append(limit)
        with nullcontext(conn) if conn is not None else self.store.connection() as db:
            return [self.decode(row) for row in db.execute(sql, args).fetchall()]

    def insert(self, owner: str, kind: str, payload: dict, *, parent="", record_id=None, status="ready", conn=None) -> dict:
        record_id, now = record_id or identifier(), timestamp()
        with nullcontext(conn) if conn is not None else self.store.connection() as db:
            db.execute(
                "INSERT INTO ai_assistant_records (id,owner_id,kind,parent_id,status,version,payload_json,created_at,updated_at) VALUES (?,?,?,?,?,1,?,?,?)",
                (record_id, owner, kind, parent, status, dumps(payload), now, now),
            )
            return self.get(owner, record_id, conn=db)

    def update(self, owner: str, record: dict, changes: dict, *, status=None, conn=None) -> dict:
        payload = {k: v for k, v in {**record, **changes}.items() if k not in {
            "id", "kind", "status", "version", "created_at", "updated_at",
        }}
        with nullcontext(conn) if conn is not None else self.store.connection() as db:
            result = db.execute(
                "UPDATE ai_assistant_records SET payload_json=?,status=?,version=version+1,updated_at=? WHERE id=? AND owner_id=? AND version=?",
                (dumps(payload), status or record["status"], timestamp(), record["id"], owner, record["version"]),
            )
            if result.rowcount != 1:
                raise AssistantConflict("内容已变化，请刷新后重试")
            if status == "deleted":
                return {"id": record["id"], "status": "deleted"}
            return self.get(owner, record["id"], conn=db)
