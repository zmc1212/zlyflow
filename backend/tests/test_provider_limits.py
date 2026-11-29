import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from backend.app.auth import AuthStore, csrf_token
from backend.app.cloud_video.base import CloudTaskSnapshot, CloudVideoTemporaryError
from backend.app.cloud_video.http import CloudVideoHttpClient
from backend.app.cloud_video_service import CloudVideoService
from backend.app.llm_provider import LlmProviderService
from backend.app.main import SESSION_COOKIE, app
from backend.app.models import JobMode, JobStatus, UserRole
from backend.app.provider_limits import ProviderLimitBusy, ProviderLimitManager, ProviderLimitPolicy, llm_pool_key
from backend.app.provider_video_reconcile import reconcile_unobserved_video_tasks, watch_unobserved_video_tasks
from backend.app.resource_storage import BrowserStreamStorage
from backend.app.storage import CLOUD_VIDEO_RECOVERY_STAGE, JobCreditQuote, JobStore
from backend.app.vlm_provider import VlmProviderService
from backend.app.worker import JobWorker
from backend.tests.app_state_guard import isolated_lifespan_state


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def policy(kind: str, model: str = "", **limits) -> ProviderLimitPolicy:
    return ProviderLimitPolicy(pool="dashscope", kind=kind, model=model, enabled=True, **limits)


def test_provider_and_model_caps_are_atomic_across_100_mixed_requests():
    limits = ProviderLimitManager()
    limits.save(policy("video", max_inflight=5))
    limits.save(policy("video", "wan", max_inflight=3))
    limits.save(policy("llm", max_concurrency=7))
    start = Barrier(10)

    def request(index: int):
        if index < 10:
            start.wait(timeout=5)
        if index % 2:
            pool, kind, model, action = "dashscope", "llm", "qwen", "call"
        elif index % 10 == 0:
            pool, kind, model, action = "minimax", "video", "h3", "submit"
        else:
            model = "wan" if index % 4 == 0 else "wan-prime"
            pool, kind, action = "dashscope", "video", "submit"
        try:
            return limits.acquire(pool, kind, model, action)
        except ProviderLimitBusy:
            return None

    with ThreadPoolExecutor(max_workers=10) as executor:
        permits = list(executor.map(request, range(100)))
    _, runtime = limits.snapshot()
    scopes = {(row["pool"], row["kind"], row["model"]): row for row in runtime}
    assert scopes["dashscope", "video", ""]["inflight"] == 5
    assert scopes["dashscope", "video", "wan"]["inflight"] <= 3
    assert scopes["dashscope", "llm", ""]["inflight"] == 7
    assert scopes["dashscope", "llm", ""]["local_limited"] == 43
    assert scopes["minimax", "video", ""]["inflight"] == 10
    for permit in permits:
        if permit is not None:
            permit.finish()
            permit.finish()
    assert all(row["inflight"] == 0 for row in limits.snapshot()[1])


def test_hot_update_preserves_active_and_rolling_rate_counts():
    clock = Clock()
    limits = ProviderLimitManager(clock=clock)
    first = limits.acquire("dashscope", "video", "wan", "submit")
    limits.save(policy("video", max_inflight=1, submit_rpm=60, submit_rps=1, poll_rps=1))
    with pytest.raises(ProviderLimitBusy):
        limits.acquire("dashscope", "video", "wan-prime", "submit")
    first.finish()
    with pytest.raises(ProviderLimitBusy, match="每秒"):
        limits.acquire("dashscope", "video", "wan", "submit")
    limits.acquire("dashscope", "video", "wan", "poll").finish()
    with pytest.raises(ProviderLimitBusy, match="每秒"):
        limits.acquire("dashscope", "video", "wan-prime", "poll")
    clock.now += 1.0
    limits.acquire("dashscope", "video", "wan-prime", "submit").finish()
    limits.acquire("dashscope", "video", "wan-prime", "poll").finish()


def test_tpm_reserves_before_request_and_reconciles_only_confirmed_usage():
    clock = Clock()
    limits = ProviderLimitManager(clock=clock)
    limits.save(policy("llm", tpm=100))
    permit = limits.acquire("dashscope", "llm", "qwen", "call", tokens=90)
    with pytest.raises(ProviderLimitBusy, match="Token"):
        limits.acquire("dashscope", "llm", "qwen", "call", tokens=20)
    permit.finish(actual_tokens=30)
    permit = limits.acquire("dashscope", "llm", "qwen", "call", tokens=70)
    permit.finish()
    with pytest.raises(ProviderLimitBusy, match="Token"):
        limits.acquire("dashscope", "llm", "qwen", "call", tokens=1)
    clock.now += 60.0
    limits.acquire("dashscope", "llm", "qwen", "call", tokens=100).finish(actual_tokens=0)
    assert limits.snapshot()[1][0]["tpm"] == 0


def test_rate_only_video_policy_keeps_a_provider_inflight_default():
    limits = ProviderLimitManager(default_video_inflight=2)
    limits.save(policy("video", submit_rps=10))
    first = limits.acquire("dashscope", "video", "wan", "submit")
    second = limits.acquire("dashscope", "video", "wan-prime", "submit")
    with pytest.raises(ProviderLimitBusy, match="默认在途"):
        limits.acquire("dashscope", "video", "wan", "submit")
    limits.acquire("minimax", "video", "h3", "submit").finish()
    first.finish()
    limits.acquire("dashscope", "video", "wan", "submit").finish()
    second.finish()


def test_query_cooldown_shared_and_unblocks_without_resetting_usage():
    clock = Clock()
    limits = ProviderLimitManager(clock=clock)
    limits.save(policy("video", "wan", poll_rps=10))
    limits.save(policy("video", "wan-prime", poll_rps=10))
    limits.note_result("dashscope", "video", "wan", "poll", outcome="rate_limited", retry_after=5.0)
    with pytest.raises(ProviderLimitBusy, match="退避") as raised:
        limits.acquire("dashscope", "video", "wan-prime", "poll")
    assert raised.value.retry_after == 5.0
    clock.now += 5.0
    limits.acquire("dashscope", "video", "wan-prime", "poll").finish()
    assert limits.snapshot()[1][0]["upstream_429"] == 1


def test_dashscope_key_aliases_share_a_pool():
    assert llm_pool_key("https://dashscope.aliyuncs.com/compatible-mode/v1") == "dashscope"
    assert llm_pool_key("https://demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1") == "dashscope"
    assert llm_pool_key("https://example.com/chat/v1") != llm_pool_key("https://example.com:8888/chat/v1")


def test_rate_limited_video_keeps_its_deduction_and_cannot_resurrect_after_cancel(tmp_path: Path):
    store = JobStore(tmp_path / "jobs.db")
    store.adjust_personal_credit("creator", 100, reason="seed")
    store.create(
        "video", JobMode.CLOUD_DASHSCOPE_WAN_T2V, "prompt", "", None, [],
        owner_user_id="creator", credit_quote=JobCreditQuote(10, 10, None, "video"),
    )
    item_id = store.recoverable_generation_items("cloud_video")[0]["id"]
    retry = {"stage": "等待供应商额度", "error": "HTTP 429"}
    assert store.claim_generation(item_id, stage="提交中", progress=5)
    assert store.requeue_cloud_video_after_rejection(item_id, **retry)
    assert store.get_or_create_credit_account("creator")["balance"] == 90
    assert store.claim_generation(item_id, stage="再次提交", progress=5)
    store.update_generation(item_id, status=JobStatus.CANCELLED, cancel_requested=True)
    assert not store.requeue_cloud_video_after_rejection(item_id, **retry)
    assert store.get_generation(item_id)["status"] == JobStatus.CANCELLED
    assert store.get_or_create_credit_account("creator")["balance"] == 100


def test_reconciliation_only_polls_detached_known_tasks_and_releases_terminal_capacity(tmp_path: Path):
    store = JobStore(tmp_path / "video.db")
    limits = ProviderLimitManager()
    limits.save(policy("video", max_inflight=1))
    service = CloudVideoService(store, "", None, provider_limits=limits)
    lease = service.acquire_video_submit("dashscope", "wan", client_ref="generation-1")
    service.video_capacity.mark_known(lease, "dashscope", "wan", "remote-1")
    with store.connection() as connection:
        connection.execute(
            "UPDATE provider_video_capacity_tasks SET updated_at = ? WHERE task_id = ?",
            ("2020-01-01T00:00:00+00:00", lease.task_id),
        )
    client = Mock()
    client.poll.return_value = CloudTaskSnapshot(status="completed")
    with patch.object(service, "client", return_value=client):
        reconcile_unobserved_video_tasks(service, frozenset({"generation-1"}))
        client.poll.assert_not_called()
        reconcile_unobserved_video_tasks(service, frozenset())
        client.poll.assert_called_once_with("remote-1")
    assert limits.snapshot()[1][0]["inflight"] == 0


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_background_recovers_interrupted_video_without_a_policy(tmp_path: Path, status: str):
    store = JobStore(tmp_path / "recovery.db")
    storage = BrowserStreamStorage(tmp_path / "staging")
    service = CloudVideoService(store, "", storage, provider_limits=ProviderLimitManager())
    worker = JobWorker(store, Mock(), resource_storage=storage)
    store.adjust_personal_credit("creator", 100, reason="seed")
    store.create(
        "video", JobMode.CLOUD_KLING_T2V, "prompt", "", None, [],
        owner_user_id="creator", credit_quote=JobCreditQuote(10, 10, None, "video"),
    )
    item_id = store.recoverable_generation_items("cloud_video")[0]["id"]
    store.update_generation(
        item_id, status=JobStatus.INTERRUPTED, stage=CLOUD_VIDEO_RECOVERY_STAGE, remote_task_id="remote-1",
    )
    with store.connection() as connection:
        old = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
        connection.execute("UPDATE generation_items SET updated_at = ? WHERE id = ?", (old, item_id))
    client = Mock()
    client.poll.return_value = CloudTaskSnapshot(
        status=status, remote_status=status, video_urls=["https://example.test/mock.mp4"] if status == "completed" else [],
    )

    async def recover_from_watch() -> None:
        scheduled = asyncio.Event()

        def enqueue(candidate_id: str) -> None:
            worker.enqueue_cloud_video_generation(candidate_id, recover=True)
            scheduled.set()

        watch = asyncio.create_task(watch_unobserved_video_tasks(service, worker.queued_cloud_video_ids, enqueue))
        try:
            await asyncio.wait_for(scheduled.wait(), timeout=5)
            await asyncio.gather(*worker.cloud_video_tasks)
            await worker._recover_cloud_video_once(item_id)
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

    with patch.object(CloudVideoService, "instance", return_value=service), patch.object(
        service, "client", return_value=client,
    ), patch.object(service, "_download_video", return_value=b"synthetic-video") as download:
        asyncio.run(recover_from_watch())
    client.poll.assert_called_once_with("remote-1")
    client.submit.assert_not_called()
    item = store.get_generation(item_id)
    balance = store.get_or_create_credit_account("creator")["balance"]
    if status == "completed":
        assert item["status"] == JobStatus.SUCCEEDED
        assert balance == 90
        assert storage.resolve(item["outputs"][0]["path"]).read_bytes() == b"synthetic-video"
        download.assert_called_once()
    else:
        assert item["status"] == JobStatus.FAILED
        assert item["credits_settled"]
        assert balance == 100
        download.assert_not_called()


def test_late_video_snapshot_cannot_override_cancellation(tmp_path: Path):
    store = JobStore(tmp_path / "cancel.db")
    store.create("video", JobMode.CLOUD_KLING_T2V, "prompt", "", None, [])
    item_id = store.recoverable_generation_items("cloud_video")[0]["id"]
    store.update_generation(
        item_id, status=JobStatus.INTERRUPTED, stage=CLOUD_VIDEO_RECOVERY_STAGE, remote_task_id="remote-1",
    )
    worker = JobWorker(store, Mock())
    service = Mock()
    service.resume_snapshot.side_effect = CloudVideoTemporaryError("temporary failure")
    with patch.object(CloudVideoService, "instance", return_value=service):
        asyncio.run(worker._recover_cloud_video_once(item_id))
    assert store.get_generation(item_id)["status"] == JobStatus.INTERRUPTED

    service.resume_snapshot.side_effect = None
    service.resume_snapshot.return_value = CloudTaskSnapshot(
        status="completed", remote_status="completed", video_urls=["https://example.test/mock.mp4"],
    )

    def cancel_while_archiving(*args, **kwargs):
        store.update_generation(item_id, status=JobStatus.CANCELLED, cancel_requested=True)
        return {"path": "detached-video.mp4"}

    service.download_and_store.side_effect = cancel_while_archiving
    with patch.object(CloudVideoService, "instance", return_value=service):
        asyncio.run(worker._recover_cloud_video_once(item_id))
    item = store.get_generation(item_id)
    assert item["status"] == JobStatus.CANCELLED
    assert item["outputs"] == []
    service.resource_storage.delete.assert_called_once_with("detached-video.mp4")


def test_submission_rate_counts_http_dispatch_separately_from_reserved_remote_capacity(tmp_path: Path):
    store = JobStore(tmp_path / "video.db")
    clock = Clock()
    limits = ProviderLimitManager(clock=clock)
    limits.save(policy("video", submit_rps=1, max_inflight=2))
    service = CloudVideoService(store, "", None, provider_limits=limits)
    first = service.acquire_video_submit("dashscope", "wan", client_ref="first")
    second = service.acquire_video_submit("dashscope", "wan", client_ref="second")
    assert limits.snapshot()[1][0]["rpm"] == 0
    assert limits.snapshot()[1][0]["inflight"] == 2

    session = Mock()
    adapter = Mock()
    adapter.http = CloudVideoHttpClient("https://example.test", session=session)

    def send(request):
        adapter.http.request("post", "https://example.test/submit", action="提交", timeout=1)
        return f"remote-{request.client_ref}"

    adapter.submit.side_effect = send
    clock.now += 10.0
    with patch.object(service, "client", return_value=adapter):
        assert service.submit_generation(
            "dashscope", model="wan", prompt="hello", client_ref="first", submit_lease=first,
        ) == "remote-first"
        with pytest.raises(ProviderLimitBusy, match="每秒"):
            service.submit_generation(
                "dashscope", model="wan", prompt="hello", client_ref="second", submit_lease=second,
            )
        assert session.post.call_count == 1
        assert limits.snapshot()[1][0]["inflight"] == 1
        clock.now += 1.0
        assert service.submit_generation(
            "dashscope", model="wan", prompt="hello", client_ref="second",
        ) == "remote-second"
    assert session.post.call_count == 2


def test_policy_api_authentication_csrf_audit_and_reload(tmp_path: Path):
    store = JobStore(tmp_path / "limits.db")
    auth = AuthStore(tmp_path / "auth.db")
    root = auth.create_user("root", "超管", "test-password", UserRole.SUPER_ADMIN, must_change_password=False)
    admin = auth.create_user("admin", "管理员", "test-password", UserRole.ADMIN, must_change_password=False)
    root_token, _ = auth.create_session(root["id"])
    admin_token, _ = auth.create_session(admin["id"])
    change = policy("video", "wan", max_inflight=3).model_dump()
    endpoint = "/api/admin/providers/limits"

    with isolated_lifespan_state(app), patch("backend.app.main.enabled_dashscope_video_workflows", return_value=[]):
        app.state.auth_store = auth
        app.state.store = store
        app.state.llm_provider = LlmProviderService(store, "")
        app.state.vlm_provider = VlmProviderService(store, "")
        app.state.provider_limits = ProviderLimitManager(store)
        client = TestClient(app)
        assert client.get(endpoint).status_code == 401
        client.cookies.set(SESSION_COOKIE, admin_token)
        assert client.get(endpoint).status_code == 403
        assert client.patch(endpoint, json=change, headers={"X-CSRF-Token": csrf_token(admin_token)}).status_code == 403
        client.cookies.set(SESSION_COOKIE, root_token)
        assert client.patch(endpoint, json=change).status_code == 403
        headers = {"X-CSRF-Token": csrf_token(root_token)}
        assert client.patch(endpoint, json=dict(change, max_inflight=0), headers=headers).status_code == 422
        response = client.patch(endpoint, json=change, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["policies"][0]["max_inflight"] == 3
        assert app.state.provider_limits.enabled("dashscope", "video", "wan")
        app.state.provider_limits = ProviderLimitManager(store)
        loaded = client.get(endpoint).json()["policies"][0]
        assert loaded["max_inflight"] == 3
        assert client.patch(endpoint, json=dict(change, enabled=False), headers=headers).status_code == 200
        assert not app.state.provider_limits.enabled("dashscope", "video", "wan")
        with auth.connection() as connection:
            audit = connection.execute(
                "SELECT detail FROM audit_logs WHERE action = ? ORDER BY id DESC LIMIT 1",
                ("update_provider_limits",),
            ).fetchone()
        assert '"enabled":false' in audit["detail"]
