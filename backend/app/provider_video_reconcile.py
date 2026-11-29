"""Recheck paid remote tasks that no foreground video worker is polling."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging

from .cloud_video.base import CloudVideoError
from .cloud_video_service import CloudVideoService
from .provider_limits import ProviderLimitBusy


logger = logging.getLogger(__name__)
RECONCILE_INTERVAL_SECONDS = 60
MAX_RECONCILE_REQUESTS = 32
DIRECTOR_ACTIVE_STATUSES = frozenset({"queued", "preparing", "uploading", "running", "comfy_queued"})


def reconcile_unobserved_video_tasks(service: CloudVideoService, active_items: frozenset[str]) -> None:
    service.expire_video_trackers()
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=RECONCILE_INTERVAL_SECONDS)
    with service.store.connection() as connection:
        records = connection.execute(
            """SELECT task_id, provider_key, model, client_ref, remote_task_id
            FROM provider_video_capacity_tasks
            WHERE state = 'known' AND remote_task_id IS NOT NULL AND updated_at <= ?
            ORDER BY updated_at""",
            (cutoff.isoformat(),),
        ).fetchall()
        candidates = []
        for row in records:
            client_ref = row["client_ref"] or ""
            if client_ref in active_items:
                continue
            # Director shot references use job_id:beat_id. SQLite test apps
            # have no director job table and never query the production DB.
            if connection.dialect == "mysql" and ":" in client_ref:
                job_id = client_ref.split(":", 1)[0]
                job = connection.execute("SELECT status FROM ai_project_jobs WHERE id = ?", (job_id,)).fetchone()
                if job is not None and job["status"] in DIRECTOR_ACTIVE_STATUSES:
                    continue
            candidates.append(row)

    attempts = 0
    for row in candidates:
        provider = row["provider_key"]
        model = row["model"]
        remote_id = row["remote_task_id"]
        if not service.video_limits_enabled(provider, model):
            continue
        try:
            service.resume_snapshot(provider, remote_id, model=model, client_ref=row["client_ref"])
        except ProviderLimitBusy:
            continue
        except CloudVideoError as error:
            logger.debug("后台查询云端视频任务暂未确认 %s: %s", row["task_id"], type(error).__name__)
        attempts += 1
        with service.store.connection() as connection:
            connection.execute(
                """UPDATE provider_video_capacity_tasks SET updated_at = ?
                WHERE task_id = ? AND state = 'known'""",
                (datetime.now(timezone.utc).isoformat(), row["task_id"]),
            )
        if attempts >= MAX_RECONCILE_REQUESTS:
            break


async def watch_unobserved_video_tasks(
    service: CloudVideoService, active_items: set[str], recover: Callable[[str], None],
) -> None:
    while True:
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(seconds=RECONCILE_INTERVAL_SECONDS)
            detached = await asyncio.to_thread(
                service.store.detached_cloud_video_ids, before=cutoff.isoformat(), limit=MAX_RECONCILE_REQUESTS,
            )
            for item_id in detached:
                recover(item_id)
            if service.video_capacity.limits is not None:
                await asyncio.to_thread(reconcile_unobserved_video_tasks, service, frozenset(active_items))
        except Exception:
            logger.exception("后台查询云端视频任务失败")
        await asyncio.sleep(RECONCILE_INTERVAL_SECONDS)
