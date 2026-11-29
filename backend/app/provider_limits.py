"""Process-wide admission and counters for upstream AI requests."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import math
import threading
import time
from typing import TYPE_CHECKING, Callable, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

if TYPE_CHECKING:
    from .storage import JobStore


VIDEO_FIELDS = ("submit_rpm", "submit_rps", "max_inflight", "poll_rps", "poll_interval_seconds")
LLM_FIELDS = ("rpm", "tpm", "max_concurrency")
MINUTE = 60.0
METRICS_WINDOW = 900.0
MAX_LLM_WAITERS = 8
MAX_LLM_WAIT_SECONDS = 2.0
_ACTIVE_FIELDS = {"call": "max_concurrency", "submit": "max_inflight", "reserve": "max_inflight"}
_REQUEST_FIELDS = {"call": "rpm", "submit": "submit_rpm"}
_SECOND_FIELDS = {"submit": "submit_rps", "poll": "poll_rps"}
_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS provider_limit_policies (
    pool TEXT NOT NULL,
    kind TEXT NOT NULL,
    model TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (pool, kind, model)
)
"""


class ProviderLimitPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pool: str = Field(min_length=1, max_length=255)
    kind: Literal["llm", "video"]
    model: str = Field(default="", max_length=255)
    enabled: bool = Field(strict=True)
    submit_rpm: int | None = Field(default=None, strict=True, gt=0, le=1_000_000)
    submit_rps: int | None = Field(default=None, strict=True, gt=0, le=100_000)
    max_inflight: int | None = Field(default=None, strict=True, gt=0, le=10_000)
    poll_rps: int | None = Field(default=None, strict=True, gt=0, le=100_000)
    poll_interval_seconds: int | None = Field(default=None, strict=True, gt=0, le=3600)
    rpm: int | None = Field(default=None, strict=True, gt=0, le=1_000_000)
    tpm: int | None = Field(default=None, strict=True, gt=0, le=1_000_000_000)
    max_concurrency: int | None = Field(default=None, strict=True, gt=0, le=10_000)

    @model_validator(mode="after")
    def validate_scope(self) -> ProviderLimitPolicy:
        if self.pool.strip() != self.pool or self.model.strip() != self.model:
            raise ValueError("供应商或模型标识不能包含首尾空格")
        other_fields = VIDEO_FIELDS if self.kind == "llm" else LLM_FIELDS
        if any(getattr(self, name) is not None for name in other_fields):
            raise ValueError("限额参数与供应商类型不匹配")
        return self


def llm_pool_key(base_url: str) -> str:
    from .llm_client import catalog_provider_key

    provider = catalog_provider_key(base_url)
    if provider not in {"custom", "ollama"}:
        return provider
    try:
        endpoint = urlsplit(base_url)
        hostname = endpoint.hostname or ""
        port = endpoint.port
    except ValueError:
        return provider
    if not hostname:
        return provider
    host = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None and (endpoint.scheme, port) not in {("http", 80), ("https", 443)}:
        host = f"{host}:{port}"
    # Keep custom endpoints isolated without including credentials or URL query strings.
    return f"{provider}:{host}{endpoint.path.rstrip('/')}"[:255]


def parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            seconds = (date - datetime.now(timezone.utc)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


class ProviderLimitBusy(RuntimeError):
    def __init__(self, retry_after: float, reason: str) -> None:
        self.retry_after = retry_after
        self.reason = reason
        super().__init__(f"供应商额度暂忙（{reason}），请稍后重试。")


@dataclass
class _TokenReservation:
    started: float
    amount: int


@dataclass
class _Scope:
    active: int = 0
    waiting: set[str] = field(default_factory=set)
    sync_waiters: int = 0
    starts: dict[str, deque[float]] = field(
        default_factory=lambda: {action: deque() for action in ("call", "submit", "poll")},
    )
    reservations: deque[_TokenReservation] = field(default_factory=deque)
    outcomes: deque[tuple[float, str, str]] = field(default_factory=deque)
    queue_waits: deque[tuple[float, float]] = field(default_factory=deque)
    cooldowns: dict[str, float] = field(default_factory=dict)

    def expire(self, now: float) -> None:
        for action, starts in self.starts.items():
            cutoff = now - (1.0 if action == "poll" else MINUTE)
            while starts and starts[0] <= cutoff:
                starts.popleft()
        while self.reservations and self.reservations[0].started <= now - MINUTE:
            self.reservations.popleft()
        while self.outcomes and self.outcomes[0][0] <= now - METRICS_WINDOW:
            self.outcomes.popleft()
        while self.queue_waits and self.queue_waits[0][0] <= now - METRICS_WINDOW:
            self.queue_waits.popleft()


class Permit:
    """Reserved upstream capacity, released independently from the rate window."""

    def __init__(
        self, manager: ProviderLimitManager, scopes: tuple[_Scope, ...], *,
        active: bool, reservations: tuple[_TokenReservation, ...] = (),
    ) -> None:
        self._manager = manager
        self._scopes = scopes
        self._active = active
        self._reservations = reservations
        self._finished = False

    def finish(self, actual_tokens: int | None = None) -> None:
        with self._manager._condition:
            if self._finished:
                return
            self._finished = True
            if self._active:
                for scope in self._scopes:
                    scope.active -= 1
            if actual_tokens is not None:
                for reservation in self._reservations:
                    reservation.amount = max(0, actual_tokens)
            self._manager._condition.notify_all()


def _window_delay(starts: deque[float], limit: int, now: float, seconds: float) -> float:
    if len(starts) < limit:
        return 0.0
    return max(0.0, starts[-limit] + seconds - now)


def _token_delay(scope: _Scope, limit: int, tokens: int, now: float) -> float:
    if tokens > limit:
        return math.inf
    excess = sum(reservation.amount for reservation in scope.reservations) + tokens - limit
    if excess <= 0:
        return 0.0
    for reservation in scope.reservations:
        excess -= reservation.amount
        if excess <= 0:
            return reservation.started + MINUTE - now
    return 0.0


class ProviderLimitManager:
    def __init__(
        self, store: JobStore | None = None, *,
        clock: Callable[[], float] = time.monotonic, default_video_inflight: int = 2,
    ) -> None:
        self._store = store
        self._clock = clock
        self._default_video_inflight = max(1, default_video_inflight)
        self._condition = threading.Condition()
        self._save_lock = threading.Lock()
        self._policies: dict[tuple[str, str, str], tuple[ProviderLimitPolicy, str]] = {}
        self._scopes: dict[tuple[str, str, str], _Scope] = {}
        self._llm_waiters = 0
        if store is not None:
            with store.connection() as connection:
                if connection.dialect == "sqlite":
                    connection.execute(_SQLITE_SCHEMA)
                for row in connection.execute("SELECT * FROM provider_limit_policies").fetchall():
                    policy = ProviderLimitPolicy(
                        pool=row["pool"], kind=row["kind"], model=row["model"],
                        **json.loads(row["settings_json"]),
                    )
                    self._policies[(policy.pool, policy.kind, policy.model)] = (policy, row["updated_at"])

    @staticmethod
    def _keys(pool: str, kind: str, model: str) -> tuple[tuple[str, str, str], ...]:
        base = (pool, kind, "")
        return (base, (pool, kind, model)) if model else (base,)

    def _state(self, key: tuple[str, str, str]) -> _Scope:
        state = self._scopes.get(key)
        if state is None:
            state = self._scopes[key] = _Scope()
        return state

    def save(self, policy: ProviderLimitPolicy) -> None:
        key = (policy.pool, policy.kind, policy.model)
        updated_at = datetime.now(timezone.utc).isoformat()
        with self._save_lock:
            if self._store is not None:
                values = policy.model_dump_json(exclude={"pool", "kind", "model"}, exclude_none=True)
                with self._store.connection() as connection:
                    if key in self._policies:
                        connection.execute(
                            """UPDATE provider_limit_policies SET settings_json = ?, updated_at = ?
                            WHERE pool = ? AND kind = ? AND model = ?""",
                            (values, updated_at, *key),
                        )
                    else:
                        connection.execute(
                            """INSERT INTO provider_limit_policies
                            (pool, kind, model, settings_json, updated_at) VALUES (?, ?, ?, ?, ?)""",
                            (*key, values, updated_at),
                        )
            with self._condition:
                self._policies[key] = (policy, updated_at)
                self._condition.notify_all()

    def _effective(self, key: tuple[str, str, str]) -> ProviderLimitPolicy | None:
        entry = self._policies.get(key)
        return entry[0] if entry and entry[0].enabled else None

    def enabled(self, pool: str, kind: str, model: str = "") -> bool:
        with self._condition:
            return any(self._effective(key) is not None for key in self._keys(pool, kind, model))

    def has_enabled_policy(self, kind: str) -> bool:
        with self._condition:
            return any(policy.kind == kind and policy.enabled for policy, _ in self._policies.values())

    def value(self, pool: str, kind: str, model: str, field_name: str) -> int | None:
        with self._condition:
            configured = [
                value for key in self._keys(pool, kind, model)
                if (policy := self._effective(key)) is not None
                if (value := getattr(policy, field_name)) is not None
            ]
        if not configured:
            return None
        return max(configured) if field_name == "poll_interval_seconds" else min(configured)

    @staticmethod
    def _delay(
        scope: _Scope, policy: ProviderLimitPolicy, action: str, tokens: int, now: float,
    ) -> tuple[float, str]:
        rate_action = "submit" if action == "send" else action
        delay, reason = max(0.0, scope.cooldowns.get(rate_action, 0.0) - now), "上游限流退避"
        if active_field := _ACTIVE_FIELDS.get(action):
            limit = getattr(policy, active_field)
            if limit is not None and scope.active >= limit and delay < 0.25:
                delay, reason = 0.25, "达到在途或并发上限"
        if action == "reserve":
            return delay, reason
        starts = scope.starts[rate_action]
        second_field = _SECOND_FIELDS.get(rate_action)
        second_limit = getattr(policy, second_field) if second_field else None
        if second_limit is not None:
            candidate = _window_delay(starts, second_limit, now, 1.0)
            if candidate > delay:
                delay, reason = candidate, "达到每秒请求上限"
        if request_field := _REQUEST_FIELDS.get(rate_action):
            limit = getattr(policy, request_field)
            if limit is not None:
                candidate = _window_delay(starts, limit, now, MINUTE)
                if starts and second_limit is None:
                    candidate = max(candidate, starts[-1] + MINUTE / limit - now)
                if candidate > delay:
                    delay, reason = candidate, "达到每分钟请求上限"
        if action == "call" and tokens > 0 and policy.tpm is not None:
            candidate = _token_delay(scope, policy.tpm, tokens, now)
            if candidate > delay:
                reason = "单次请求超过 TPM 上限" if math.isinf(candidate) else "达到每分钟 Token 上限"
                delay = candidate
        return delay, reason

    def acquire(
        self, pool: str, kind: str, model: str, action: str, *,
        tokens: int = 0, timeout: float = 0.0, cancel: Callable[[], bool] | None = None,
    ) -> Permit:
        keys = self._keys(pool, kind, model)
        started = self._clock()
        if kind == "llm":
            timeout = min(timeout, MAX_LLM_WAIT_SECONDS)
        deadline = started + timeout
        waiting = False
        rate_action = "submit" if action == "send" else action
        with self._condition:
            scopes = tuple(self._state(key) for key in keys)
            try:
                while True:
                    if cancel is not None and cancel():
                        raise ProviderLimitBusy(0.0, "请求已取消")
                    now = self._clock()
                    delay, reason = 0.0, ""
                    policies = [self._effective(key) for key in keys]
                    active_policy = any(policies)
                    if (
                        action in {"reserve", "submit"} and active_policy
                        and not any(policy is not None and policy.max_inflight is not None for policy in policies)
                        and scopes[0].active >= self._default_video_inflight
                    ):
                        delay, reason = 0.25, "达到默认在途上限"
                    for policy, scope in zip(policies, scopes):
                        scope.expire(now)
                        if policy:
                            candidate, candidate_reason = self._delay(scope, policy, action, tokens, now)
                            if candidate > delay:
                                delay, reason = candidate, candidate_reason
                        elif active_policy:
                            candidate = scope.cooldowns.get(rate_action, 0.0) - now
                            if candidate > delay:
                                delay, reason = candidate, "上游限流退避"
                    if delay <= 0:
                        reservations = []
                        for scope in scopes:
                            if action != "reserve":
                                scope.starts[rate_action].append(now)
                            if action in _ACTIVE_FIELDS:
                                scope.active += 1
                            if action == "call" and tokens > 0:
                                reservation = _TokenReservation(now, tokens)
                                scope.reservations.append(reservation)
                                reservations.append(reservation)
                            if action == "call":
                                scope.queue_waits.append((now, now - started))
                        return Permit(
                            self, scopes, active=action in _ACTIVE_FIELDS, reservations=tuple(reservations),
                        )
                    llm_queue_full = kind == "llm" and not waiting and self._llm_waiters >= MAX_LLM_WAITERS
                    if now >= deadline or math.isinf(delay) or llm_queue_full:
                        if kind == "llm" or action == "send":
                            for scope in scopes:
                                scope.outcomes.append((now, action, "local_limited"))
                                if kind == "llm":
                                    scope.queue_waits.append((now, now - started))
                        raise ProviderLimitBusy(MINUTE if math.isinf(delay) else delay, reason)
                    if not waiting:
                        waiting = True
                        for scope in scopes:
                            scope.sync_waiters += 1
                        if kind == "llm":
                            self._llm_waiters += 1
                    self._condition.wait(min(delay, deadline - now, 0.25 if cancel else math.inf))
            finally:
                if waiting:
                    for scope in scopes:
                        scope.sync_waiters -= 1
                    if kind == "llm":
                        self._llm_waiters -= 1

    def restore_video(self, pool: str, model: str) -> Permit:
        with self._condition:
            scopes = tuple(self._state(key) for key in self._keys(pool, "video", model))
            for scope in scopes:
                scope.active += 1
            return Permit(self, scopes, active=True)

    def set_waiting(self, pool: str, kind: str, model: str, key: str, waiting: bool) -> None:
        with self._condition:
            for scope_key in self._keys(pool, kind, model):
                queue = self._state(scope_key).waiting
                if waiting:
                    queue.add(key)
                else:
                    queue.discard(key)

    def note_queue_wait(self, pool: str, kind: str, model: str, seconds: float) -> None:
        with self._condition:
            now = self._clock()
            for key in self._keys(pool, kind, model):
                scope = self._state(key)
                scope.expire(now)
                scope.queue_waits.append((now, max(0.0, seconds)))

    def note_result(
        self, pool: str, kind: str, model: str, action: str, *,
        outcome: str, retry_after: float | None = None,
    ) -> None:
        with self._condition:
            keys = self._keys(pool, kind, model)
            now = self._clock()
            for key in keys:
                scope = self._state(key)
                scope.expire(now)
                scope.outcomes.append((now, action, outcome))
            if outcome == "rate_limited":
                # Query endpoints share a cooldown across models in their provider pool.
                cooldown_key = keys[0] if action == "poll" else keys[-1]
                scope = self._state(cooldown_key)
                deadline = now + max(1.0, retry_after if retry_after is not None else 2.0)
                scope.cooldowns[action] = max(scope.cooldowns.get(action, 0.0), deadline)
                self._condition.notify_all()

    def snapshot(self) -> tuple[list[dict], list[dict]]:
        with self._condition:
            now = self._clock()
            policies = [dict(policy.model_dump(), updated_at=updated) for policy, updated in self._policies.values()]
            runtime = []
            for (pool, kind, model), scope in sorted(self._scopes.items()):
                scope.expire(now)
                waits = sorted(wait for _, wait in scope.queue_waits)
                completion_action = "call" if kind == "llm" else "task"
                settled = [
                    result for _, action, result in scope.outcomes
                    if action == completion_action and result in {"ok", "error", "rate_limited"}
                ]
                runtime.append({
                    "pool": pool, "kind": kind, "model": model,
                    "waiting": len(scope.waiting) + scope.sync_waiters, "inflight": scope.active,
                    "rpm": len(scope.starts["call" if kind == "llm" else "submit"]),
                    "poll_rps": len(scope.starts["poll"]),
                    "tpm": sum(reservation.amount for reservation in scope.reservations),
                    "upstream_429": sum(result == "rate_limited" for _, _, result in scope.outcomes),
                    "local_limited": sum(result == "local_limited" for _, _, result in scope.outcomes),
                    "p95_wait_seconds": round(waits[math.ceil(0.95 * len(waits)) - 1], 2) if waits else None,
                    "success_rate": round(100.0 * settled.count("ok") / len(settled), 2) if settled else None,
                })
            return policies, runtime


_manager: ProviderLimitManager | None = None


def get_provider_limits() -> ProviderLimitManager | None:
    return _manager


def install_provider_limits(manager: ProviderLimitManager | None) -> ProviderLimitManager | None:
    global _manager
    previous, _manager = _manager, manager
    return previous
