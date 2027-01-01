"""Per-Worker, per-connection admission and rate-limit cooldown for LLM Judge requests.

A lease is taken before a request permission is claimed and returned before the
observation is finished, so queueing never consumes request budget and accounting
never decides whether a request is sent again.
"""

from __future__ import annotations

import email.utils
import hashlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC
from typing import Literal

from agentlens.logging import get_logger

RejectReason = Literal[
    "queue_full", "wait_timeout", "cooldown_exceeds_wait", "cooldown_started", "closed"
]
Outcome = Literal["success", "rate_limited", "transient", "neutral", "not_dispatched"]
Phase = Literal["steady", "cooldown", "probing", "ramping"]

_MAX_BUCKETS = 1024


def parse_retry_after(value: str | None, *, now_wall: float, max_seconds: float) -> float | None:
    """Return a bounded non-negative delay, or None when the header is unusable."""
    if value is None or not value.isascii() or "\r" in value or "\n" in value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            moment = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        seconds = max(0.0, moment.timestamp() - now_wall)
    else:
        if math.isinf(seconds) and text.isdecimal():
            return max_seconds
        if not math.isfinite(seconds) or seconds < 0:
            return None
    return min(seconds, max_seconds)


def build_connection_key(base_url: str, model: str, *, connection_uuid: str | None = None) -> str:
    url = base_url.strip().rstrip("/")
    model = model.strip()
    if connection_uuid and connection_uuid.strip():
        return f"conn:{connection_uuid.strip()}|{url}|{model}"
    return f"endpoint:{url}|model:{model}"


def safe_connection_label(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class JudgeConcurrencyConfig:
    max_concurrency: int = 8
    queue_max_size: int = 64
    queue_max_wait_sec: float = 30.0
    retry_after_max_sec: float = 60.0
    default_cooldown_sec: float = 1.0
    ramp_up_successes: int = 2


class JudgeQueueRejected(RuntimeError):
    def __init__(self, reason: RejectReason, waited_sec: float) -> None:
        super().__init__(f"judge queue rejected: {reason}")
        self.reason = reason
        self.waited_sec = waited_sec


class JudgeCancellation:
    """Wake this run's admissions without closing clients that are still sending."""

    def __init__(self) -> None:
        self.cancelled = False
        self._lock = threading.Lock()
        self._conditions: set[threading.Condition] = set()

    def watch(self, condition: threading.Condition) -> None:
        with self._lock:
            self._conditions.add(condition)

    def cancel(self) -> None:
        with self._lock:
            self.cancelled = True
            conditions = tuple(self._conditions)
        for condition in conditions:
            with condition:
                condition.notify_all()


judge_cancellation: ContextVar[JudgeCancellation | None] = ContextVar(
    "judge_cancellation", default=None
)


@dataclass(frozen=True)
class ConnectionSnapshot:
    phase: Phase
    limit: int
    in_flight: int
    queued: int
    probe_in_flight: bool
    cooldown_remaining_sec: float
    generation: int


class _Bucket:
    def __init__(self, max_concurrency: int) -> None:
        self.cond = threading.Condition()
        self.phase: Phase = "steady"
        self.limit = max_concurrency
        self.in_flight = 0
        self.probe_in_flight = False
        self.waiters: deque[object] = deque()
        self.cooldown_until = 0.0
        self.success_streak = 0
        self.consecutive_429s = 0
        self.generation = 0
        # Callers holding this bucket; guarded by the coordinator registry lock.
        self.refs = 0


class ConnectionLease:
    def __init__(
        self,
        coordinator: JudgeConnectionCoordinator,
        connection_key: str,
        bucket: _Bucket,
        *,
        generation: int,
        is_probe: bool,
        waited_sec: float,
        cancelled: threading.Event | None,
    ) -> None:
        self.connection_key = connection_key
        self.generation = generation
        self.is_probe = is_probe
        self.waited_sec = waited_sec
        self._coordinator = coordinator
        self._bucket = bucket
        self._cancelled = cancelled
        self._released = False
        self._limited = False

    def check_dispatch(self) -> None:
        with self._bucket.cond:
            if self._coordinator._is_closed(self._cancelled):
                raise JudgeQueueRejected("closed", self.waited_sec)
            if self.generation != self._bucket.generation:
                raise JudgeQueueRejected("cooldown_started", self.waited_sec)

    def report_rate_limit(self, retry_after_sec: float | None) -> None:
        self._coordinator._rate_limit(self, retry_after_sec)

    def release(self, outcome: Outcome = "not_dispatched") -> None:
        self._coordinator._release(self, outcome)


class JudgeConnectionCoordinator:
    """Bounded FIFO admission per connection key inside one Worker process."""

    def __init__(
        self,
        config: JudgeConcurrencyConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or JudgeConcurrencyConfig()
        self._clock = clock
        self._registry_lock = threading.Lock()
        self._buckets: dict[str, _Bucket] = {}
        self._closed = False
        self._log = get_logger("llm_judge")

    def acquire(
        self, connection_key: str, *, timeout: float, cancelled: threading.Event | None = None
    ) -> ConnectionLease:
        bucket = self._checkout(connection_key)
        try:
            if cancellation := judge_cancellation.get():
                cancellation.watch(bucket.cond)
            with bucket.cond:
                return self._admit(connection_key, bucket, timeout, cancelled)
        except BaseException:
            self._checkin(bucket)
            raise

    def snapshot(self, connection_key: str) -> ConnectionSnapshot:
        with self._registry_lock:
            bucket = self._buckets.get(connection_key)
        if bucket is None:
            return ConnectionSnapshot("steady", self.config.max_concurrency, 0, 0, False, 0.0, 0)
        with bucket.cond:
            now = self._clock()
            self._refresh(bucket, now)
            remaining = max(0.0, bucket.cooldown_until - now) if bucket.phase == "cooldown" else 0.0
            return ConnectionSnapshot(
                bucket.phase,
                bucket.limit,
                bucket.in_flight,
                len(bucket.waiters),
                bucket.probe_in_flight,
                remaining,
                bucket.generation,
            )

    def wake_waiters(self, connection_key: str) -> None:
        with self._registry_lock:
            bucket = self._buckets.get(connection_key)
        if bucket is not None:
            with bucket.cond:
                bucket.cond.notify_all()

    def _is_closed(self, cancelled: threading.Event | None) -> bool:
        cancellation = judge_cancellation.get()
        return (
            self._closed
            or (cancelled is not None and cancelled.is_set())
            or (cancellation is not None and cancellation.cancelled)
        )

    def close(self) -> None:
        self._closed = True
        with self._registry_lock:
            buckets = list(self._buckets.values())
        for bucket in buckets:
            with bucket.cond:
                bucket.cond.notify_all()

    def _checkout(self, key: str) -> _Bucket:
        with self._registry_lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= _MAX_BUCKETS:
                    for idle, candidate in list(self._buckets.items()):
                        if candidate.refs == 0 and candidate.phase == "steady":
                            del self._buckets[idle]
                            if len(self._buckets) < _MAX_BUCKETS:
                                break
                bucket = self._buckets[key] = _Bucket(self.config.max_concurrency)
            bucket.refs += 1
            return bucket

    def _checkin(self, bucket: _Bucket) -> None:
        with self._registry_lock:
            bucket.refs -= 1

    @staticmethod
    def _refresh(bucket: _Bucket, now: float) -> None:
        if bucket.phase == "cooldown" and now >= bucket.cooldown_until:
            bucket.phase = "probing"

    @staticmethod
    def _admissible(bucket: _Bucket) -> bool:
        if bucket.phase == "cooldown":
            return False
        if bucket.phase == "probing":
            return bucket.in_flight == 0 and not bucket.probe_in_flight
        return bucket.in_flight < bucket.limit

    def _admit(
        self,
        key: str,
        bucket: _Bucket,
        timeout: float,
        cancelled: threading.Event | None,
    ) -> ConnectionLease:
        start = self._clock()
        deadline = start + max(0.0, timeout)

        def reject(reason: RejectReason, now: float) -> JudgeQueueRejected:
            return JudgeQueueRejected(reason, now - start)

        def grant(now: float) -> ConnectionLease:
            is_probe = bucket.phase == "probing"
            bucket.in_flight += 1
            if is_probe:
                bucket.probe_in_flight = True
            return ConnectionLease(
                self,
                key,
                bucket,
                generation=bucket.generation,
                is_probe=is_probe,
                waited_sec=now - start,
                cancelled=cancelled,
            )

        if self._is_closed(cancelled):
            raise reject("closed", start)
        self._refresh(bucket, start)
        if not bucket.waiters and self._admissible(bucket):
            return grant(start)
        if bucket.phase == "cooldown" and bucket.cooldown_until > deadline:
            raise reject("cooldown_exceeds_wait", start)
        if timeout <= 0:
            raise reject("wait_timeout", start)
        if len(bucket.waiters) >= self.config.queue_max_size:
            raise reject("queue_full", start)

        token = object()
        bucket.waiters.append(token)
        now = start
        try:
            while True:
                remaining = deadline - now
                if bucket.phase == "cooldown":
                    remaining = min(remaining, bucket.cooldown_until - now)
                bucket.cond.wait(max(0.0, remaining))
                now = self._clock()
                if self._is_closed(cancelled):
                    raise reject("closed", now)
                if now >= deadline:
                    raise reject("wait_timeout", now)
                self._refresh(bucket, now)
                if bucket.waiters[0] is token and self._admissible(bucket):
                    bucket.waiters.popleft()
                    return grant(now)
                if bucket.phase == "cooldown" and bucket.cooldown_until > deadline:
                    raise reject("cooldown_exceeds_wait", now)
        finally:
            if token in bucket.waiters:
                bucket.waiters.remove(token)
            bucket.cond.notify_all()

    def _rate_limit(self, lease: ConnectionLease, retry_after_sec: float | None) -> None:
        bucket = lease._bucket
        cfg = self.config
        with bucket.cond:
            if self._closed or lease._released or lease._limited:
                return
            lease._limited = True
            now = self._clock()
            current = lease.generation == bucket.generation
            cooldown = retry_after_sec
            if cooldown is None:
                if current:
                    bucket.consecutive_429s += 1
                exponent = max(0, bucket.consecutive_429s - 1)
                cooldown = min(
                    cfg.retry_after_max_sec, cfg.default_cooldown_sec * 2 ** min(exponent, 6)
                )
            bucket.cooldown_until = max(bucket.cooldown_until, now + cooldown)
            bucket.phase = "cooldown"
            if current:
                bucket.generation += 1
                bucket.success_streak = 0
                bucket.limit = 1
            bucket.cond.notify_all()
        if current:
            self._log.warning(
                "llm_judge.connection_cooldown",
                connection=safe_connection_label(lease.connection_key),
                retry_after_sec=retry_after_sec,
                cooldown_sec=cooldown,
                generation=lease.generation + 1,
            )

    def _release(self, lease: ConnectionLease, outcome: Outcome) -> None:
        bucket = lease._bucket
        cfg = self.config
        with bucket.cond:
            if lease._released:
                return
            lease._released = True
            bucket.in_flight -= 1
            if lease.is_probe:
                bucket.probe_in_flight = False
            if not self._closed:
                current = lease.generation == bucket.generation
                if lease._limited:
                    outcome = "rate_limited"
                if outcome == "success" and current:
                    bucket.consecutive_429s = 0
                    if lease.is_probe:
                        bucket.phase = "steady" if cfg.max_concurrency == 1 else "ramping"
                    if bucket.phase == "ramping":
                        bucket.success_streak += 1
                        if bucket.success_streak >= cfg.ramp_up_successes:
                            bucket.limit += 1
                            bucket.success_streak = 0
                            if bucket.limit >= cfg.max_concurrency:
                                bucket.phase = "steady"
                elif current and outcome in ("transient", "neutral"):
                    bucket.success_streak = 0
                bucket.cond.notify_all()
        self._checkin(bucket)


_coordinator: JudgeConnectionCoordinator | None = None


def get_judge_coordinator() -> JudgeConnectionCoordinator | None:
    return _coordinator


def set_judge_coordinator(coordinator: JudgeConnectionCoordinator | None) -> None:
    global _coordinator
    _coordinator = coordinator
