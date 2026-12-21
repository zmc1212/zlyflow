"""Append-only 会话轨迹。

每一次模型调用的上下文注入、工具调用与结果、压缩检查点、用量和运行状态
都会写入 agent_trace_events。原始消息仍保存在各自的业务表里，轨迹只追加，
不修改历史；压缩只是新增一个 checkpoint 事件改变后续装配结果。
"""
from __future__ import annotations

import json
from typing import Any

from ..director_assistant.repository import AssistantRepository, dumps, timestamp

MAX_PAYLOAD_CHARS = 300_000


def _clip_strings(value: Any, limit: int, depth: int = 0) -> Any:
    if depth > 8:
        return "…"
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return value[:limit] + "\n…（轨迹内容已截断）"
    if isinstance(value, list):
        return [_clip_strings(item, limit, depth + 1) for item in value[:200]]
    if isinstance(value, dict):
        return {str(key): _clip_strings(item, limit, depth + 1) for key, item in list(value.items())[:120]}
    return value


def _dump_limited(payload: dict) -> str:
    text = dumps(payload)
    if len(text) <= MAX_PAYLOAD_CHARS:
        return text
    for limit in (12_000, 4_000, 1_000, 240):
        text = dumps(_clip_strings(payload, limit))
        if len(text) <= MAX_PAYLOAD_CHARS:
            return text
    return dumps({"_truncated": True, "_original_chars": len(text)})


class TraceStore:
    def __init__(self, repo: AssistantRepository, *, session_kind: str = "ws_session", table: str = "agent_trace_events"):
        self.repo = repo
        self.session_kind = session_kind
        self.table = table
        self._ensure_table()

    def _ensure_table(self):
        with self.repo.store.connection() as conn:
            conn.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
                session_id VARCHAR(96) NOT NULL,
                seq INTEGER NOT NULL,
                run_id VARCHAR(96) NOT NULL DEFAULT '',
                kind VARCHAR(40) NOT NULL,
                payload_json LONGTEXT NOT NULL,
                created_at VARCHAR(64) NOT NULL,
                PRIMARY KEY (session_id, seq))""")
            self.repo.store._db.ensure_index(conn, self.table, "idx_agent_trace_kind", "session_id, kind, seq")

    def append(self, owner: str, session_id: str, run_id: str, kind: str, payload: dict) -> dict:
        value = payload if isinstance(payload, dict) else {"value": payload}
        text = _dump_limited(value)
        now = timestamp()
        with self.repo.transaction() as conn:
            # 以会话记录作为锁，保证同一会话的 seq 严格递增且校验归属。
            self.repo.get(owner, session_id, self.session_kind, conn=conn, lock=True)
            row = conn.execute(f"SELECT MAX(seq) AS seq FROM {self.table} WHERE session_id=?", (session_id,)).fetchone()
            seq = int(row["seq"] or 0) + 1
            conn.execute(
                f"INSERT INTO {self.table} (session_id,seq,run_id,kind,payload_json,created_at) VALUES (?,?,?,?,?,?)",
                (session_id, seq, run_id, kind, text, now),
            )
        return {"seq": seq, "run_id": run_id, "kind": kind, "payload": value, "created_at": now}

    def list(self, owner: str, session_id: str, since: int = 0, limit: int = 500, *, tail: bool = False) -> list[dict]:
        self.repo.get(owner, session_id, self.session_kind)
        start = max(0, int(since))
        capped = max(1, min(2000, int(limit)))
        with self.repo.store.connection() as conn:
            if tail and start <= 0:
                row = conn.execute(f"SELECT MAX(seq) AS seq FROM {self.table} WHERE session_id=?", (session_id,)).fetchone()
                max_seq = int(row["seq"] or 0)
                start = max(0, max_seq - capped)
            rows = conn.execute(
                f"SELECT seq,run_id,kind,payload_json,created_at FROM {self.table} WHERE session_id=? AND seq>? ORDER BY seq LIMIT ?",
                (session_id, start, capped),
            ).fetchall()
        return [
            {
                "seq": int(row["seq"]),
                "run_id": row["run_id"],
                "kind": row["kind"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def latest(self, owner: str, session_id: str, kind: str) -> dict | None:
        self.repo.get(owner, session_id, self.session_kind)
        with self.repo.store.connection() as conn:
            row = conn.execute(
                f"SELECT seq,run_id,kind,payload_json,created_at FROM {self.table} WHERE session_id=? AND kind=? ORDER BY seq DESC LIMIT 1",
                (session_id, kind),
            ).fetchone()
        if not row:
            return None
        return {
            "seq": int(row["seq"]),
            "run_id": row["run_id"],
            "kind": row["kind"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
        }

    def count(self, owner: str, session_id: str) -> int:
        self.repo.get(owner, session_id, self.session_kind)
        with self.repo.store.connection() as conn:
            row = conn.execute(f"SELECT COUNT(*) AS count FROM {self.table} WHERE session_id=?", (session_id,)).fetchone()
        return int(row["count"] or 0)
