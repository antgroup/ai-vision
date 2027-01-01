"""Per-connection adaptive concurrency, bounded queueing, and rate-limit cooldown for LLM Judge.

Pure communication-layer primitive: coordinates in-flight concurrency, FIFO queueing,
Retry-After cooldowns, and AIMD gradual ramp-up per model connection within one Worker
without knowing about Tasks, Traces, or business workflows.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from agentlens.logging import get_logger

_log = get_logger("llm_judge")
_CANCEL_POLL_SLICE_SEC = 0.01


class JudgeQueueError(RuntimeError):
    """Base error for per-connection judge dispatch queueing/capacity failures."""


class JudgeQueueFull(JudgeQueueError):
    """Raised when a model connection's bounded wait queue is full."""

    def __init__(self, connection_key: str, *, queue_size: int, max_queue_size: int) -> None:
        self.connection_key = connection_key
        self.queue_size = queue_size
        self.max_queue_size = max_queue_size
        super().__init__(f"connection queue full ({queue_size}/{max_queue_size})")


class JudgeQueueTimeout(JudgeQueueError):
    """Raised when waiting for a model connection dispatch slot exceeds its deadline."""

    def __init__(
        self,
        connection_key: str,
        *,
        wait_sec: float,
        cooldown_remaining_sec: float = 0.0,
    ) -> None:
        self.connection_key = connection_key
        self.wait_sec = wait_sec
        self.cooldown_remaining_sec = cooldown_remaining_sec
        detail = (
            f"connection cooldown ({cooldown_remaining_sec:.3f}s) exceeds wait budget"
            if cooldown_remaining_sec > 0
            else f"connection queue wait timed out after {wait_sec:.3f}s"
        )
        super().__init__(detail)


class JudgeQueueCancelled(JudgeQueueError):
    """Raised when a caller cancels while waiting for a model connection slot."""


@dataclass(frozen=True)
class CoordinatorPolicy:
    """Bounds and adaptive concurrency parameters shared across connections in a Worker."""

    initial_concurrency: int = 4
    min_concurrency: int = 1
    max_concurrency: int = 8
    max_queue_size: int = 32
    max_queue_wait_sec: float = 30.0
    ramp_up_successes: int = 2
    min_cooldown_sec: float = 0.0
    max_cooldown_sec: float = 60.0

    def __post_init__(self) -> None:
        if self.min_concurrency < 1:
            raise ValueError("min_concurrency must be >= 1")
        if self.max_concurrency < self.min_concurrency:
            raise ValueError("max_concurrency must be >= min_concurrency")
        if not (self.min_concurrency <= self.initial_concurrency <= self.max_concurrency):
            raise ValueError(
                "initial_concurrency must be between min_concurrency and max_concurrency"
            )
        if self.max_queue_size < 0:
            raise ValueError("max_queue_size must be >= 0")
        if not math.isfinite(self.max_queue_wait_sec) or self.max_queue_wait_sec <= 0:
            raise ValueError("max_queue_wait_sec must be finite and > 0")
        if self.ramp_up_successes < 1:
            raise ValueError("ramp_up_successes must be >= 1")
        if not math.isfinite(self.min_cooldown_sec) or self.min_cooldown_sec < 0:
            raise ValueError("min_cooldown_sec must be finite and >= 0")
        if (
            not math.isfinite(self.max_cooldown_sec)
            or self.max_cooldown_sec < self.min_cooldown_sec
        ):
            raise ValueError("max_cooldown_sec must be finite and >= min_cooldown_sec")


@dataclass(frozen=True)
class ConnectionSnapshot:
    """Safe, point-in-time state for a single model connection."""

    connection_key: str
    limit: int
    in_flight: int
    queued: int
    cooldown_remaining_sec: float
    consecutive_successes: int
    total_acquired: int
    total_rejected_full: int
    total_rejected_timeout: int
    total_cancelled: int
    total_rate_limited: int
    total_succeeded: int


def connection_key_for(
    endpoint: str,
    model: str,
    *,
    connection_uuid: str | None = None,
) -> str:
    """Derive the canonical per-connection isolation key without including credentials."""
    if isinstance(connection_uuid, str) and connection_uuid.strip():
        return f"connection:{connection_uuid.strip()}"
    raw_endpoint = endpoint.strip()
    normalized_endpoint = raw_endpoint.rstrip("/")
    try:
        parsed = urlsplit(raw_endpoint)
        port = parsed.port
    except ValueError:
        parsed = None
        port = None
    if parsed is not None and parsed.scheme and parsed.hostname:
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        port_part = f":{port}" if port is not None else ""
        path = parsed.path.rstrip("/")
        normalized_endpoint = f"{parsed.scheme.lower()}://{host}{port_part}{path}"
    normalized_model = model.strip()
    return f"endpoint:{normalized_endpoint}|model:{normalized_model}"


def safe_connection_label(connection_key: str) -> str:
    """Return a log-safe label that never exposes credentials, queries, or raw paths."""
    if connection_key.startswith("connection:"):
        return connection_key
    if connection_key.startswith("endpoint:"):
        rest = connection_key[len("endpoint:") :]
        endpoint_part, sep, model_part = rest.partition("|model:")
        try:
            parsed = urlsplit(endpoint_part)
            port = parsed.port
        except ValueError:
            parsed = None
            port = None
        raw_host = parsed.hostname if parsed is not None and parsed.hostname else "unknown"
        host = f"[{raw_host}]" if ":" in raw_host else raw_host
        port_part = f":{port}" if port is not None else ""
        scheme = parsed.scheme.lower() if parsed is not None and parsed.scheme else "http"
        if sep:
            return f"endpoint:{scheme}://{host}{port_part}|model:{model_part}"
        return f"endpoint:{scheme}://{host}{port_part}"
    return connection_key[:128]


def parse_retry_after(
    value: str | None,
    *,
    now_wall: float | None = None,
    max_delay_sec: float = 60.0,
) -> float | None:
    """Parse RFC 9110 Retry-After (delta-seconds or HTTP-date), safely clamped.

    Returns None when absent or malformed so callers can fall back to local backoff.
    Past HTTP-dates clamp to 0.0; values above max_delay_sec clamp to max_delay_sec.
    """
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    cap = max(0.0, max_delay_sec) if math.isfinite(max_delay_sec) else 60.0
    try:
        seconds = float(raw)
    except ValueError:
        seconds = None
    if seconds is not None:
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return min(seconds, cap)
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    now_ts = time.time() if now_wall is None else now_wall
    delta = dt.timestamp() - now_ts
    if not math.isfinite(delta):
        return None
    return max(0.0, min(delta, cap))


class _Waiter:
    """Marker object for strict FIFO ordering in a connection's wait queue."""

    __slots__ = ()


class _ConnectionState:
    """Independent per-connection concurrency, cooldown, and queue state."""

    def __init__(self, key: str, policy: CoordinatorPolicy) -> None:
        self.key = key
        self.label = safe_connection_label(key)
        self.condition = threading.Condition(threading.Lock())
        self.limit = policy.initial_concurrency
        self.in_flight = 0
        self.cooldown_until = 0.0
        self.consecutive_successes = 0
        self.throttled_epoch = 0
        self.waiters: deque[_Waiter] = deque()
        self.total_acquired = 0
        self.total_rejected_full = 0
        self.total_rejected_timeout = 0
        self.total_cancelled = 0
        self.total_rate_limited = 0
        self.total_succeeded = 0


class ConnectionLease:
    """Active dispatch slot for one model connection; always releases on exit."""

    def __init__(
        self,
        *,
        coordinator: JudgeConnectionCoordinator,
        state: _ConnectionState,
        epoch: int,
        acquired_at: float,
    ) -> None:
        self._coordinator = coordinator
        self._state = state
        self.connection_key = state.key
        self.epoch = epoch
        self.acquired_at = acquired_at
        self._released = False

    def __enter__(self) -> ConnectionLease:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    def record_success(self) -> None:
        """Mark a non-throttled response and release capacity."""
        self._coordinator._release_success(self)

    def record_rate_limit(
        self,
        retry_after_sec: float | None = None,
        *,
        fallback_cooldown_sec: float = 0.0,
    ) -> float:
        """Enter/extend per-connection cooldown, drop to probe capacity, and release slot."""
        return self._coordinator._release_rate_limit(
            self,
            retry_after_sec=retry_after_sec,
            fallback_cooldown_sec=fallback_cooldown_sec,
        )

    def record_failure(self, *, transient: bool = True) -> None:
        """Mark a non-429 failure (timeout/5xx/transport) and release capacity."""
        self._coordinator._release_failure(self, transient=transient)

    def release(self) -> None:
        """Neutrally release capacity if not already released (idempotent)."""
        self._coordinator._release_neutral(self)


class JudgeConnectionCoordinator:
    """Worker-local per-connection concurrency and rate-limit coordinator."""

    def __init__(
        self,
        policy: CoordinatorPolicy | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self.policy = policy or CoordinatorPolicy()
        self._clock = clock
        self._wall_clock = wall_clock
        self._registry_lock = threading.Lock()
        self._states: dict[str, _ConnectionState] = {}

    def _get_state(self, connection_key: str) -> _ConnectionState:
        with self._registry_lock:
            state = self._states.get(connection_key)
            if state is None:
                state = _ConnectionState(connection_key, self.policy)
                self._states[connection_key] = state
            return state

    def parse_retry_after(self, value: str | None) -> float | None:
        """Parse Retry-After using this coordinator's wall clock and cooldown cap."""
        return parse_retry_after(
            value,
            now_wall=self._wall_clock(),
            max_delay_sec=self.policy.max_cooldown_sec,
        )

    def acquire(
        self,
        connection_key: str,
        *,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ConnectionLease:
        """Acquire a dispatch slot for connection_key, waiting in bounded FIFO order if needed."""
        state = self._get_state(connection_key)
        wait_budget = self.policy.max_queue_wait_sec
        if timeout_sec is not None:
            if not math.isfinite(timeout_sec) or timeout_sec <= 0:
                raise ValueError("timeout_sec must be finite and > 0")
            wait_budget = min(timeout_sec, wait_budget)
        deadline = self._clock() + wait_budget

        with state.condition:
            if cancel_event is not None and cancel_event.is_set():
                state.total_cancelled += 1
                raise JudgeQueueCancelled("judge request cancelled before dispatch")

            now = self._clock()
            if not state.waiters and now >= state.cooldown_until and state.in_flight < state.limit:
                state.in_flight += 1
                state.total_acquired += 1
                return ConnectionLease(
                    coordinator=self,
                    state=state,
                    epoch=state.throttled_epoch,
                    acquired_at=now,
                )

            # Fail fast when cooldown mathematically exceeds our entire wait budget.
            if now < state.cooldown_until and state.cooldown_until > deadline:
                cooldown_remaining = state.cooldown_until - now
                state.total_rejected_timeout += 1
                _log.warning(
                    "llm_judge.connection_queue_rejected",
                    connection=state.label,
                    reason="cooldown_exceeds_wait_budget",
                    cooldown_remaining_sec=round(cooldown_remaining, 3),
                    queued=len(state.waiters),
                    in_flight=state.in_flight,
                    limit=state.limit,
                )
                raise JudgeQueueTimeout(
                    connection_key,
                    wait_sec=wait_budget,
                    cooldown_remaining_sec=cooldown_remaining,
                )

            if len(state.waiters) >= self.policy.max_queue_size:
                state.total_rejected_full += 1
                _log.warning(
                    "llm_judge.connection_queue_rejected",
                    connection=state.label,
                    reason="queue_full",
                    queued=len(state.waiters),
                    max_queue_size=self.policy.max_queue_size,
                    in_flight=state.in_flight,
                    limit=state.limit,
                )
                raise JudgeQueueFull(
                    connection_key,
                    queue_size=len(state.waiters),
                    max_queue_size=self.policy.max_queue_size,
                )

            waiter = _Waiter()
            state.waiters.append(waiter)
            acquired = False
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        state.total_cancelled += 1
                        raise JudgeQueueCancelled("judge request cancelled while queued")

                    now = self._clock()
                    is_head = bool(state.waiters) and state.waiters[0] is waiter
                    if is_head and now >= state.cooldown_until and state.in_flight < state.limit:
                        state.waiters.popleft()
                        state.in_flight += 1
                        state.total_acquired += 1
                        acquired = True
                        if state.waiters and state.in_flight < state.limit:
                            state.condition.notify_all()
                        return ConnectionLease(
                            coordinator=self,
                            state=state,
                            epoch=state.throttled_epoch,
                            acquired_at=now,
                        )

                    remaining = deadline - now
                    if remaining <= 0 or (
                        now < state.cooldown_until and state.cooldown_until > deadline
                    ):
                        cooldown_remaining = max(0.0, state.cooldown_until - now)
                        reason = (
                            "cooldown_exceeds_wait_budget"
                            if (
                                remaining > 0
                                and now < state.cooldown_until
                                and state.cooldown_until > deadline
                            )
                            else "queue_timeout"
                        )
                        state.total_rejected_timeout += 1
                        _log.warning(
                            "llm_judge.connection_queue_rejected",
                            connection=state.label,
                            reason=reason,
                            cooldown_remaining_sec=round(cooldown_remaining, 3),
                            queued=len(state.waiters),
                            in_flight=state.in_flight,
                            limit=state.limit,
                        )
                        raise JudgeQueueTimeout(
                            connection_key,
                            wait_sec=wait_budget,
                            cooldown_remaining_sec=cooldown_remaining,
                        )

                    wait_for = remaining
                    if is_head and now < state.cooldown_until:
                        wait_for = min(wait_for, state.cooldown_until - now)
                    if cancel_event is not None:
                        wait_for = min(wait_for, _CANCEL_POLL_SLICE_SEC)
                    state.condition.wait(timeout=max(0.0, wait_for))
            finally:
                if not acquired:
                    try:
                        state.waiters.remove(waiter)
                    except ValueError:
                        pass
                    state.condition.notify_all()

    def _release_success(self, lease: ConnectionLease) -> None:
        state = lease._state
        with state.condition:
            if lease._released:
                return
            lease._released = True
            state.in_flight = max(0, state.in_flight - 1)
            state.total_succeeded += 1
            if lease.epoch == state.throttled_epoch:
                state.consecutive_successes += 1
                if (
                    state.limit < self.policy.max_concurrency
                    and state.consecutive_successes >= self.policy.ramp_up_successes
                ):
                    state.limit += 1
                    state.consecutive_successes = 0
                    _log.info(
                        "llm_judge.connection_ramp_up",
                        connection=state.label,
                        limit=state.limit,
                        max_concurrency=self.policy.max_concurrency,
                    )
            state.condition.notify_all()

    def _release_rate_limit(
        self,
        lease: ConnectionLease,
        *,
        retry_after_sec: float | None,
        fallback_cooldown_sec: float,
    ) -> float:
        state = lease._state
        if retry_after_sec is not None:
            delay = max(0.0, min(retry_after_sec, self.policy.max_cooldown_sec))
        else:
            delay = max(
                self.policy.min_cooldown_sec,
                min(max(0.0, fallback_cooldown_sec), self.policy.max_cooldown_sec),
            )
        with state.condition:
            if lease._released:
                return delay
            lease._released = True
            now = self._clock()
            state.in_flight = max(0, state.in_flight - 1)
            state.total_rate_limited += 1
            state.throttled_epoch += 1
            state.consecutive_successes = 0
            state.limit = self.policy.min_concurrency
            if delay > 0:
                state.cooldown_until = max(state.cooldown_until, now + delay)
            _log.warning(
                "llm_judge.connection_cooldown",
                connection=state.label,
                cooldown_sec=round(delay, 3),
                limit=state.limit,
                in_flight=state.in_flight,
                queued=len(state.waiters),
            )
            state.condition.notify_all()
            return delay

    def _release_failure(self, lease: ConnectionLease, *, transient: bool) -> None:
        state = lease._state
        with state.condition:
            if lease._released:
                return
            lease._released = True
            state.in_flight = max(0, state.in_flight - 1)
            if transient and lease.epoch == state.throttled_epoch:
                state.consecutive_successes = 0
                state.limit = max(self.policy.min_concurrency, state.limit // 2)
            state.condition.notify_all()

    def _release_neutral(self, lease: ConnectionLease) -> None:
        state = lease._state
        with state.condition:
            if lease._released:
                return
            lease._released = True
            state.in_flight = max(0, state.in_flight - 1)
            state.condition.notify_all()

    def snapshot(self, connection_key: str) -> ConnectionSnapshot:
        """Return safe point-in-time metrics for one connection."""
        state = self._get_state(connection_key)
        with state.condition:
            cooldown_remaining = max(0.0, state.cooldown_until - self._clock())
            return ConnectionSnapshot(
                connection_key=state.key,
                limit=state.limit,
                in_flight=state.in_flight,
                queued=len(state.waiters),
                cooldown_remaining_sec=cooldown_remaining,
                consecutive_successes=state.consecutive_successes,
                total_acquired=state.total_acquired,
                total_rejected_full=state.total_rejected_full,
                total_rejected_timeout=state.total_rejected_timeout,
                total_cancelled=state.total_cancelled,
                total_rate_limited=state.total_rate_limited,
                total_succeeded=state.total_succeeded,
            )

    def snapshots(self) -> dict[str, ConnectionSnapshot]:
        """Return snapshots for all connections observed by this coordinator."""
        with self._registry_lock:
            keys = list(self._states)
        return {key: self.snapshot(key) for key in keys}


_coordinator_lock = threading.Lock()
_default_coordinator: JudgeConnectionCoordinator | None = None


def get_judge_coordinator() -> JudgeConnectionCoordinator:
    """Return the process-wide Worker coordinator, initializing with defaults on demand."""
    global _default_coordinator
    with _coordinator_lock:
        if _default_coordinator is None:
            _default_coordinator = JudgeConnectionCoordinator()
        return _default_coordinator


def set_judge_coordinator(coordinator: JudgeConnectionCoordinator | None) -> None:
    """Replace or clear the process-wide Worker coordinator."""
    global _default_coordinator
    with _coordinator_lock:
        _default_coordinator = coordinator


def configure_judge_coordinator(policy: CoordinatorPolicy) -> JudgeConnectionCoordinator:
    """Create and install the Worker's default coordinator with the given policy."""
    coordinator = JudgeConnectionCoordinator(policy)
    set_judge_coordinator(coordinator)
    return coordinator
