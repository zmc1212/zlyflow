"""Durable bookkeeping for cloud-video submissions.

The provider limit manager owns admission and in-process counters.  This
module owns the part that must survive a worker restart: a submission is
recorded before the upstream call, changed to ``known`` once a remote task ID
is received, and changed to ``uncertain`` when the response cannot prove
whether the provider accepted it.  An uncertain row is never auto-submitted
again.

The table is intentionally independent from ``generation_items`` and the
director ``ai_project_jobs`` archive.  Both callers therefore share the same
remote-inflight capacity, including tasks recovered from either workflow.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import threading
from typing import Any, Callable

from .db import IntegrityError


ACTIVE_STATES = frozenset({"submitting", "known", "uncertain"})
TERMINAL_STATES = frozenset({"completed", "failed", "rejected", "expired"})
# Keep known/uncertain remote slots for the supplier query window rather than
# releasing them at the local 45-minute user-facing timeout.  This avoids
# over-admitting new billable work after a slow provider task.
DEFAULT_TRACKER_TTL_SECONDS = 24 * 60 * 60


class ProviderVideoTaskConflict(RuntimeError):
    """A previous submit is still unresolved and must not be repeated."""

    def __init__(self, record: dict[str, Any]) -> None:
        self.record = record
        state = str(record.get("state") or "uncertain")
        if state == "known" and record.get("remote_task_id"):
            message = "该云端视频任务已提交，正在沿用已保存的远端任务。"
        else:
            message = "云端视频提交结果不确定，请先确认远端任务状态后再重试。"
        super().__init__(message)


@dataclass
class VideoSubmitLease:
    """Admission lease returned before a submit call.

    ``existing_remote_task_id`` is populated when another process already
    persisted the same client reference.  The caller should poll it instead
    of issuing another billable submit.
    """

    task_id: str | None
    permit: Any | None
    existing_remote_task_id: str | None = None
    client_ref: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_text() -> str:
    return _now().isoformat()


def _expiry_text(seconds: int = DEFAULT_TRACKER_TTL_SECONDS) -> str:
    return (_now() + timedelta(seconds=max(1, int(seconds)))).isoformat()


def _parse_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _task_id(pool: str, model: str, client_ref: str) -> str:
    raw = "\x00".join((str(pool), str(model), str(client_ref)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ProviderVideoCapacity:
    """Persist cloud-video lifecycle and bridge it to ``ProviderLimitManager``."""

    def __init__(
        self, store, limits: Any | None = None, *,
        tracker_ttl_seconds: int = DEFAULT_TRACKER_TTL_SECONDS,
    ) -> None:
        self.store = store
        self._limits = limits
        self.tracker_ttl_seconds = max(60, int(tracker_ttl_seconds))
        self._lock = threading.RLock()
        self._permits: dict[str, Any] = {}
        self._ensure_schema()

    @property
    def limits(self) -> Any | None:
        if self._limits is not None:
            return self._limits
        try:
            from .provider_limits import get_provider_limits

            return get_provider_limits()
        except ImportError:  # pragma: no cover - legacy standalone imports
            return None

    def _ensure_schema(self) -> None:
        sqlite_sql = """
        CREATE TABLE IF NOT EXISTS provider_video_capacity_tasks (
            task_id TEXT PRIMARY KEY,
            provider_key TEXT NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            client_ref TEXT,
            remote_task_id TEXT,
            state TEXT NOT NULL,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            expires_at TEXT
        )
        """
        mysql_sql = """
        CREATE TABLE IF NOT EXISTS provider_video_capacity_tasks (
            task_id VARCHAR(64) PRIMARY KEY,
            provider_key VARCHAR(64) NOT NULL,
            model VARCHAR(255) NOT NULL DEFAULT '',
            client_ref VARCHAR(255) NULL,
            remote_task_id VARCHAR(512) NULL,
            state VARCHAR(32) NOT NULL,
            error_message TEXT NULL,
            created_at VARCHAR(64) NOT NULL,
            updated_at VARCHAR(64) NOT NULL,
            expires_at VARCHAR(64) NULL,
            UNIQUE KEY uk_provider_video_capacity_ref (provider_key, model, client_ref),
            KEY idx_provider_video_capacity_state (provider_key, state),
            KEY idx_provider_video_capacity_remote (provider_key, remote_task_id(191))
        )
        """
        with self.store.connection() as connection:
            connection.execute(mysql_sql if connection.dialect == "mysql" else sqlite_sql)
            if connection.dialect == "sqlite":
                connection.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uk_provider_video_capacity_ref "
                    "ON provider_video_capacity_tasks(provider_key, model, client_ref)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_provider_video_capacity_state "
                    "ON provider_video_capacity_tasks(provider_key, state)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_provider_video_capacity_remote "
                    "ON provider_video_capacity_tasks(provider_key, remote_task_id)"
                )

    @staticmethod
    def _active(record: dict[str, Any] | None) -> bool:
        return bool(record and str(record.get("state") or "") in ACTIVE_STATES)

    def _record_by_id(self, task_id: str) -> dict[str, Any] | None:
        with self.store.connection() as connection:
            row = connection.execute(
                "SELECT * FROM provider_video_capacity_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return dict(row) if row else None

    def record_for_ref(self, pool: str, model: str, client_ref: str) -> dict[str, Any] | None:
        if not client_ref:
            return None
        with self.store.connection() as connection:
            row = connection.execute(
                """SELECT * FROM provider_video_capacity_tasks
                WHERE provider_key = ? AND model = ? AND client_ref = ?""",
                (pool, model, client_ref),
            ).fetchone()
        return dict(row) if row else None

    def recover_remote_for_ref(
        self, pool: str, model: str, client_ref: str,
    ) -> str | None:
        """Return a known remote ID for a local task after a crash window."""
        record = self.record_for_ref(pool, model, client_ref)
        if not self._active(record):
            return None
        remote_task_id = str(record.get("remote_task_id") or "").strip()
        if not remote_task_id:
            return None
        task_id = str(record.get("task_id") or "")
        manager = self.limits
        if manager is not None and task_id:
            with self._lock:
                if task_id not in self._permits:
                    self._permits[task_id] = manager.restore_video(pool, model)
        return remote_task_id

    def record_for_remote(
        self, pool: str, remote_task_id: str, *, model: str = "",
    ) -> dict[str, Any] | None:
        if not remote_task_id:
            return None
        with self.store.connection() as connection:
            query = (
                """SELECT * FROM provider_video_capacity_tasks
                WHERE provider_key = ? AND remote_task_id = ?"""
            )
            params: tuple[Any, ...] = (pool, remote_task_id)
            if model:
                query += " AND model = ?"
                params += (model,)
            query += " ORDER BY updated_at DESC LIMIT 1"
            row = connection.execute(query, params).fetchone()
        return dict(row) if row else None

    def _release_permit(self, task_id: str, *, actual_tokens: int | None = None) -> None:
        permit = self._permits.pop(task_id, None)
        if permit is None:
            return
        try:
            permit.finish(actual_tokens)
        except TypeError:
            permit.finish()

    def _note_task_result(self, record: dict[str, Any], *, outcome: str) -> None:
        manager = self.limits
        if manager is None:
            return
        try:
            manager.note_result(
                str(record.get("provider_key") or ""), "video", str(record.get("model") or ""), "task",
                outcome=outcome,
            )
        except Exception:  # pragma: no cover - metrics must not break jobs
            return

    def acquire_submit(
        self, pool: str, model: str, client_ref: str, *,
        timeout: float = 0.0, cancel: Callable[[], bool] | None = None,
    ) -> VideoSubmitLease:
        """Reserve submit capacity and persist a pre-submit marker.

        A known or uncertain row wins over a new reservation.  This is the
        duplicate-charge guard shared by the normal worker and director jobs.
        """
        pool, model, client_ref = str(pool), str(model or ""), str(client_ref or "")
        if not client_ref:
            raise ValueError("云端视频提交必须提供 client_ref")
        existing = self.record_for_ref(pool, model, client_ref)
        if self._active(existing):
            if existing.get("remote_task_id"):
                return VideoSubmitLease(
                    task_id=str(existing.get("task_id")), permit=self._permits.get(str(existing.get("task_id"))),
                    existing_remote_task_id=str(existing.get("remote_task_id")), client_ref=client_ref,
                )
            raise ProviderVideoTaskConflict(existing)

        manager = self.limits
        if manager is None:
            return VideoSubmitLease(task_id=None, permit=None, client_ref=client_ref)
        started = _now().timestamp()
        manager.set_waiting(pool, "video", model, client_ref, True)
        try:
            permit = manager.acquire(
                pool, "video", model, "reserve", timeout=max(0.0, float(timeout)), cancel=cancel,
            )
        finally:
            manager.set_waiting(pool, "video", model, client_ref, False)
            manager.note_queue_wait(pool, "video", model, max(0.0, _now().timestamp() - started))

        task_id = _task_id(pool, model, client_ref)
        timestamp = _now_text()
        try:
            with self.store.connection() as connection:
                row = connection.execute(
                    "SELECT * FROM provider_video_capacity_tasks WHERE task_id = ?", (task_id,)
                ).fetchone()
                if row and str(row["state"] or "") in ACTIVE_STATES:
                    permit.finish()
                    record = dict(row)
                    if record.get("remote_task_id"):
                        return VideoSubmitLease(
                            task_id=task_id, permit=None,
                            existing_remote_task_id=str(record["remote_task_id"]), client_ref=client_ref,
                        )
                    raise ProviderVideoTaskConflict(record)
                if row:
                    connection.execute(
                        """UPDATE provider_video_capacity_tasks SET provider_key = ?, model = ?,
                        client_ref = ?, remote_task_id = NULL, state = 'submitting', error_message = NULL,
                        updated_at = ?, expires_at = ? WHERE task_id = ?""",
                        (pool, model, client_ref, timestamp, _expiry_text(self.tracker_ttl_seconds), task_id),
                    )
                else:
                    connection.execute(
                        """INSERT INTO provider_video_capacity_tasks
                        (task_id, provider_key, model, client_ref, state, created_at, updated_at, expires_at)
                        VALUES (?, ?, ?, ?, 'submitting', ?, ?, ?)""",
                        (task_id, pool, model, client_ref, timestamp, timestamp, _expiry_text(self.tracker_ttl_seconds)),
                    )
        except IntegrityError:
            permit.finish()
            record = self.record_for_ref(pool, model, client_ref)
            if self._active(record):
                if record.get("remote_task_id"):
                    return VideoSubmitLease(
                        task_id=str(record.get("task_id")), permit=None,
                        existing_remote_task_id=str(record.get("remote_task_id")), client_ref=client_ref,
                    )
                raise ProviderVideoTaskConflict(record)
            raise
        with self._lock:
            self._permits[task_id] = permit
        return VideoSubmitLease(task_id=task_id, permit=permit, client_ref=client_ref)

    def acquire_poll(
        self, pool: str, model: str, *, timeout: float = 0.0,
        cancel: Callable[[], bool] | None = None, key: str = "",
    ) -> Any | None:
        """Reserve one poll request; unlike submit it never owns remote inflight."""
        manager = self.limits
        if manager is None:
            return None
        started = _now().timestamp()
        if key:
            manager.set_waiting(pool, "video", model, key, True)
        try:
            return manager.acquire(
                pool, "video", model, "poll", timeout=max(0.0, float(timeout)), cancel=cancel,
            )
        finally:
            if key:
                manager.set_waiting(pool, "video", model, key, False)
            manager.note_queue_wait(pool, "video", model, max(0.0, _now().timestamp() - started))

    def note_rate_limited(
        self, pool: str, model: str, action: str, retry_after: float | None,
    ) -> None:
        manager = self.limits
        if manager is None:
            return
        try:
            manager.note_result(
                pool, "video", model, action, outcome="rate_limited", retry_after=retry_after,
            )
        except Exception:  # pragma: no cover - metrics must not break jobs
            return

    def mark_known(self, lease: VideoSubmitLease, pool: str, model: str, remote_task_id: str) -> None:
        if not remote_task_id:
            raise ValueError("远端任务 ID 不能为空")
        task_id = lease.task_id or _task_id(pool, model, lease.client_ref or remote_task_id)
        timestamp = _now_text()
        with self.store.connection() as connection:
            connection.execute(
                """UPDATE provider_video_capacity_tasks SET remote_task_id = ?, state = 'known',
                updated_at = ?, expires_at = ? WHERE task_id = ?""",
                (remote_task_id, timestamp, _expiry_text(self.tracker_ttl_seconds), task_id),
            )
        with self._lock:
            if lease.permit is not None:
                self._permits[task_id] = lease.permit

    def restore_known(
        self, pool: str, model: str, remote_task_id: str, *, client_ref: str | None = None,
    ) -> dict[str, Any]:
        """Attach a permit to a task persisted by an older process or caller."""
        existing = self.record_for_remote(pool, remote_task_id, model=model)
        if existing and self._active(existing):
            task_id = str(existing["task_id"])
            with self._lock:
                if task_id not in self._permits and self.limits is not None:
                    self._permits[task_id] = self.limits.restore_video(pool, model)
            return existing
        client_ref = str(client_ref or f"remote:{remote_task_id}")
        task_id = _task_id(pool, model, client_ref)
        timestamp = _now_text()
        with self.store.connection() as connection:
            row = connection.execute(
                "SELECT * FROM provider_video_capacity_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row and str(row["state"] or "") in ACTIVE_STATES:
                record = dict(row)
            elif row:
                connection.execute(
                    """UPDATE provider_video_capacity_tasks SET provider_key = ?, model = ?,
                    client_ref = ?, remote_task_id = ?, state = 'known', error_message = NULL,
                    updated_at = ?, expires_at = ? WHERE task_id = ?""",
                    (pool, model, client_ref, remote_task_id, timestamp,
                     _expiry_text(self.tracker_ttl_seconds), task_id),
                )
                record = dict(connection.execute(
                    "SELECT * FROM provider_video_capacity_tasks WHERE task_id = ?", (task_id,)
                ).fetchone())
            else:
                connection.execute(
                    """INSERT INTO provider_video_capacity_tasks
                    (task_id, provider_key, model, client_ref, remote_task_id, state, created_at, updated_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, 'known', ?, ?, ?)""",
                    (task_id, pool, model, client_ref, remote_task_id, timestamp, timestamp,
                     _expiry_text(self.tracker_ttl_seconds)),
                )
                record = dict(connection.execute(
                    "SELECT * FROM provider_video_capacity_tasks WHERE task_id = ?", (task_id,)
                ).fetchone())
        with self._lock:
            if task_id not in self._permits and self.limits is not None:
                self._permits[task_id] = self.limits.restore_video(pool, model)
        return record

    def restore_active(self) -> int:
        """Restore known/submitting/uncertain remote capacity before workers start."""
        self.expire_stale()
        with self.store.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM provider_video_capacity_tasks WHERE state IN ('submitting', 'known', 'uncertain')"
            ).fetchall()
        restored = 0
        manager = self.limits
        if manager is None:
            return 0
        with self._lock:
            for row in rows:
                record = dict(row)
                task_id = str(record.get("task_id") or "")
                if not task_id or task_id in self._permits:
                    continue
                self._permits[task_id] = manager.restore_video(
                    str(record.get("provider_key") or ""), str(record.get("model") or ""),
                )
                restored += 1
        return restored

    def finish(
        self, pool: str, model: str, remote_task_id: str, *,
        state: str, error: str | None = None,
    ) -> bool:
        """Mark one remote task terminal and release its inflight permit once."""
        if state not in TERMINAL_STATES:
            raise ValueError(f"非法云端任务终态: {state}")
        record = self.record_for_remote(pool, remote_task_id, model=model)
        if record is None:
            return False
        old_state = str(record.get("state") or "")
        if old_state in TERMINAL_STATES:
            with self._lock:
                self._release_permit(str(record.get("task_id") or ""))
            return False
        timestamp = _now_text()
        with self.store.connection() as connection:
            updated = connection.execute(
                """UPDATE provider_video_capacity_tasks SET state = ?, error_message = ?,
                updated_at = ?, expires_at = NULL WHERE task_id = ?
                AND state IN ('submitting', 'known', 'uncertain')""",
                (state, (error or "")[:1000], timestamp, str(record.get("task_id") or "")),
            ).rowcount
        if not updated:
            return False
        with self._lock:
            self._release_permit(str(record.get("task_id") or ""))
        self._note_task_result(record, outcome="ok" if state == "completed" else "error")
        return True

    def reject_submit(
        self, lease: VideoSubmitLease, *, status_code: int | None = None,
        retry_after: float | None = None, error: str | None = None, count_outcome: bool = True,
    ) -> None:
        """Release a submit that the provider definitely rejected."""
        if lease.task_id:
            record = self._record_by_id(lease.task_id)
            if record:
                timestamp = _now_text()
                with self.store.connection() as connection:
                    connection.execute(
                        """UPDATE provider_video_capacity_tasks SET state = 'rejected',
                        error_message = ?, updated_at = ?, expires_at = NULL
                        WHERE task_id = ? AND state IN ('submitting', 'known', 'uncertain')""",
                        ((error or "")[:1000], timestamp, lease.task_id),
                    )
                with self._lock:
                    self._release_permit(lease.task_id)
                if count_outcome and status_code != 429:
                    self._note_task_result(record, outcome="error")
                return
        if lease.permit is not None:
            try:
                lease.permit.finish()
            except Exception:
                pass

    def mark_uncertain(self, lease: VideoSubmitLease, *, error: str | None = None) -> None:
        if not lease.task_id:
            if lease.permit is not None:
                with self._lock:
                    try:
                        lease.permit.finish()
                    except Exception:
                        pass
            return
        timestamp = _now_text()
        with self.store.connection() as connection:
            connection.execute(
                """UPDATE provider_video_capacity_tasks SET state = 'uncertain', error_message = ?,
                updated_at = ?, expires_at = ? WHERE task_id = ?
                AND state IN ('submitting', 'known', 'uncertain')""",
                ((error or "")[:1000], timestamp, _expiry_text(self.tracker_ttl_seconds), lease.task_id),
            )
        # Keep the permit until startup/expiry cleanup.  Automatic resubmit is
        # forbidden because the provider may already have accepted the task.

    def finish_by_remote(
        self, pool: str, model: str, remote_task_id: str, *,
        completed: bool, error: str | None = None,
    ) -> bool:
        return self.finish(pool, model, remote_task_id, state="completed" if completed else "failed", error=error)

    def defer_remote(
        self, pool: str, model: str, remote_task_id: str, *, error: str | None = None,
    ) -> bool:
        """Keep a known task's permit after the local poll deadline."""
        record = self.record_for_remote(pool, remote_task_id, model=model)
        if not record or not self._active(record):
            return False
        with self.store.connection() as connection:
            updated = connection.execute(
                """UPDATE provider_video_capacity_tasks SET error_message = ?,
                updated_at = ?, expires_at = ? WHERE task_id = ?
                AND state IN ('submitting', 'known', 'uncertain')""",
                ((error or "")[:1000], _now_text(), _expiry_text(self.tracker_ttl_seconds), record["task_id"]),
            ).rowcount
        return bool(updated)

    def expire_stale(self) -> int:
        """Stop reserving permits for local tracker rows past their safety TTL."""
        with self.store.connection() as connection:
            rows = connection.execute(
                "SELECT * FROM provider_video_capacity_tasks WHERE state IN ('submitting', 'known', 'uncertain')"
            ).fetchall()
        expired: list[dict[str, Any]] = []
        current = _now()
        for row in rows:
            record = dict(row)
            deadline = _parse_time(record.get("expires_at"))
            if deadline is not None and deadline <= current:
                expired.append(record)
        for record in expired:
            task_id = str(record.get("task_id") or "")
            with self.store.connection() as connection:
                updated = connection.execute(
                    """UPDATE provider_video_capacity_tasks SET state = 'expired',
                    error_message = ?, updated_at = ?, expires_at = NULL WHERE task_id = ?
                    AND state IN ('submitting', 'known', 'uncertain') AND expires_at = ?""",
                    (
                        "云端任务跟踪已超时，请确认供应商任务状态后再重试。",
                        _now_text(), task_id, record.get("expires_at"),
                    ),
                ).rowcount
            if not updated:
                continue
            with self._lock:
                self._release_permit(task_id)
            self._note_task_result(record, outcome="error")
        return len(expired)

    def shutdown(self) -> None:
        """Release process-local permits while leaving durable active rows intact."""
        with self._lock:
            for task_id in list(self._permits):
                self._release_permit(task_id)


__all__ = [
    "ACTIVE_STATES",
    "DEFAULT_TRACKER_TTL_SECONDS",
    "ProviderVideoCapacity",
    "ProviderVideoTaskConflict",
    "TERMINAL_STATES",
    "VideoSubmitLease",
]
