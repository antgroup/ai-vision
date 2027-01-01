"""Worker-local per-connection adaptive concurrency and rate-limit coordinator."""

from __future__ import annotations

import email.utils
import hashlib
import math
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


def connection_key(
    base_url: str,
    *,
    connection_uuid: str | None = None,
    api_key: str = "",
) -> str:
    """Return a stable, secret-free key identifying one model connection."""
    if isinstance(connection_uuid, str) and connection_uuid.strip():
        return f"conn:{connection_uuid.strip()}"
    normalized = base_url.strip().rstrip("/").lower()
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12] if api_key else "nokey"
    return f"url:{normalized}#{digest}"


def parse_retry_after(
    header_value: str | None,
    *,
    now_wall: float | None = None,
    default_sec: float = 0.5,
    max_sec: float = 60.0,
) -> float:
    """Parse HTTP Retry-After (delta-seconds or HTTP-date) clamped to [0, max_sec]."""
    if header_value is None:
        return default_sec
    text = header_value.strip()
    if not text:
        return default_sec
    try:
        seconds = float(text)
    except ValueError:
        pass
    else:
        if math.isfinite(seconds):
            return max(0.0, min(seconds, max_sec))
        return default_sec
    try:
        target = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        return default_sec
    if target is None:
        return default_sec
    now_ts = time.time() if now_wall is None else now_wall
    delta = target.timestamp() - now_ts
    if not math.isfinite(delta):
        return default_sec
    return max(0.0, min(delta, max_sec))


class JudgeAdmissionError(RuntimeError):
    """Raised before request budget claim when a connection cannot admit a call."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class CoordinatorConfig:
    initial_limit: int = 4
    max_limit: int = 4
    max_queue: int = 16
    max_wait_sec: float = 30.0
    default_retry_after_sec: float = 0.5
    max_retry_after_sec: float = 60.0
    recovery_successes: int = 2

    def __post_init__(self) -> None:
        if self.max_limit < 1:
            raise ValueError("max_limit must be >= 1")
        if not 1 <= self.initial_limit <= self.max_limit:
            raise ValueError("initial_limit must be between 1 and max_limit")
        if self.max_queue < 0:
            raise ValueError("max_queue must be >= 0")
        if self.max_wait_sec < 0:
            raise ValueError("max_wait_sec must be >= 0")
        if self.default_retry_after_sec < 0 or self.max_retry_after_sec < 0:
            raise ValueError("retry-after bounds must be >= 0")
        if self.recovery_successes < 1:
            raise ValueError("recovery_successes must be >= 1")


class _Waiter:
    __slots__ = ()


@dataclass
class _ConnectionSlot:
    key: str
    config: CoordinatorConfig
    current_limit: int = field(init=False)
    in_flight: int = 0
    cooldown_until: float = 0.0
    probing_required: bool = False
    probe_in_flight: bool = False
    consecutive_successes: int = 0
    waiters: deque[_Waiter] = field(default_factory=deque)
    admitted: int = 0
    completed: int = 0
    rate_limited: int = 0
    queue_rejected: int = 0
    queue_timeouts: int = 0
    queue_cancelled: int = 0
    peak_in_flight: int = 0
    cond: threading.Condition = field(default_factory=lambda: threading.Condition(threading.Lock()))

    def __post_init__(self) -> None:
        self.current_limit = self.config.initial_limit

    def can_dispatch_locked(self, waiter: _Waiter | None, now: float) -> bool:
        if waiter is not None and (not self.waiters or self.waiters[0] is not waiter):
            return False
        if waiter is None and self.waiters:
            return False
        if now < self.cooldown_until:
            return False
        if self.probing_required:
            return self.in_flight == 0 and not self.probe_in_flight
        return self.in_flight < self.current_limit

    def snapshot(self, now: float) -> dict[str, Any]:
        return {
            "key": self.key,
            "current_limit": self.current_limit,
            "max_limit": self.config.max_limit,
            "in_flight": self.in_flight,
            "queued": len(self.waiters),
            "cooldown_remaining_sec": max(0.0, self.cooldown_until - now),
            "probing_required": self.probing_required,
            "probe_in_flight": self.probe_in_flight,
            "consecutive_successes": self.consecutive_successes,
            "admitted": self.admitted,
            "completed": self.completed,
            "rate_limited": self.rate_limited,
            "queue_rejected": self.queue_rejected,
            "queue_timeouts": self.queue_timeouts,
            "queue_cancelled": self.queue_cancelled,
            "peak_in_flight": self.peak_in_flight,
        }


class JudgeLease:
    """Active dispatch slot for one connection attempt; safe to release repeatedly."""

    def __init__(
        self,
        slot: _ConnectionSlot,
        *,
        clock: Callable[[], float],
        is_probe: bool,
    ) -> None:
        self._slot = slot
        self._clock = clock
        self._is_probe = is_probe
        self._released = False
        self._rate_limited_recorded = False

    @property
    def is_probe(self) -> bool:
        return self._is_probe

    def record_rate_limit(self, retry_after_sec: float | None = None) -> None:
        """Pause new dispatches immediately when HTTP 429 headers arrive."""
        slot = self._slot
        delay = (
            slot.config.default_retry_after_sec
            if retry_after_sec is None
            else max(0.0, min(retry_after_sec, slot.config.max_retry_after_sec))
        )
        with slot.cond:
            if self._rate_limited_recorded or self._released:
                return
            self._rate_limited_recorded = True
            now = self._clock()
            slot.cooldown_until = max(slot.cooldown_until, now + delay)
            slot.current_limit = 1
            slot.probing_required = True
            slot.consecutive_successes = 0
            slot.rate_limited += 1
            slot.cond.notify_all()

    def release(self, outcome: str = "neutral") -> None:
        """Release capacity once and apply conservative recovery on success."""
        slot = self._slot
        with slot.cond:
            if self._released:
                return
            self._released = True
            slot.in_flight = max(0, slot.in_flight - 1)
            if self._is_probe:
                slot.probe_in_flight = False
            if outcome == "success" and not self._rate_limited_recorded:
                slot.completed += 1
                if slot.probing_required and self._is_probe:
                    slot.probing_required = False
                    slot.consecutive_successes = 1
                    if (
                        slot.consecutive_successes >= slot.config.recovery_successes
                        and slot.current_limit < slot.config.max_limit
                    ):
                        slot.current_limit += 1
                        slot.consecutive_successes = 0
                elif not slot.probing_required:
                    slot.consecutive_successes += 1
                    if (
                        slot.consecutive_successes >= slot.config.recovery_successes
                        and slot.current_limit < slot.config.max_limit
                    ):
                        slot.current_limit += 1
                        slot.consecutive_successes = 0
            elif outcome in {"transient_error", "exception", "timeout"}:
                if not self._rate_limited_recorded:
                    slot.consecutive_successes = 0
            slot.cond.notify_all()

    def __enter__(self) -> JudgeLease:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release("exception" if exc_type is not None else "neutral")


class LLMJudgeCoordinator:
    """Thread-safe per-connection concurrency & cooldown coordinator for one Worker."""

    def __init__(
        self,
        config: CoordinatorConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or CoordinatorConfig()
        self._clock = clock
        self._registry_lock = threading.Lock()
        self._slots: dict[str, _ConnectionSlot] = {}

    def _slot(self, key: str) -> _ConnectionSlot:
        with self._registry_lock:
            slot = self._slots.get(key)
            if slot is None:
                slot = _ConnectionSlot(key=key, config=self.config)
                self._slots[key] = slot
            return slot

    def acquire(
        self,
        key: str,
        *,
        max_wait_sec: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> JudgeLease:
        slot = self._slot(key)
        wait_budget = self.config.max_wait_sec if max_wait_sec is None else max(0.0, max_wait_sec)
        deadline = self._clock() + wait_budget

        with slot.cond:
            if cancel_event is not None and cancel_event.is_set():
                slot.queue_cancelled += 1
                raise JudgeAdmissionError("queue_cancelled", "judge wait cancelled before dispatch")
            now = self._clock()
            if slot.can_dispatch_locked(None, now):
                return self._grant_locked(slot)
            if len(slot.waiters) >= self.config.max_queue:
                slot.queue_rejected += 1
                raise JudgeAdmissionError("queue_full", "connection judge queue is full")

            waiter = _Waiter()
            slot.waiters.append(waiter)
            try:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        slot.queue_cancelled += 1
                        raise JudgeAdmissionError(
                            "queue_cancelled", "judge wait cancelled before dispatch"
                        )
                    now = self._clock()
                    if slot.can_dispatch_locked(waiter, now):
                        slot.waiters.popleft()
                        lease = self._grant_locked(slot)
                        slot.cond.notify_all()
                        return lease
                    remaining = deadline - now
                    if remaining <= 0:
                        slot.queue_timeouts += 1
                        raise JudgeAdmissionError(
                            "queue_timeout", "timed out waiting for connection capacity"
                        )
                    wait_slice = remaining
                    if now < slot.cooldown_until:
                        wait_slice = min(wait_slice, slot.cooldown_until - now)
                    if cancel_event is not None:
                        wait_slice = min(wait_slice, 0.05)
                    slot.cond.wait(timeout=max(0.0, wait_slice))
            except BaseException:
                try:
                    slot.waiters.remove(waiter)
                except ValueError:
                    pass
                slot.cond.notify_all()
                raise

    def _grant_locked(self, slot: _ConnectionSlot) -> JudgeLease:
        slot.in_flight += 1
        slot.admitted += 1
        if slot.in_flight > slot.peak_in_flight:
            slot.peak_in_flight = slot.in_flight
        is_probe = slot.probing_required
        if is_probe:
            slot.probe_in_flight = True
        return JudgeLease(slot, clock=self._clock, is_probe=is_probe)

    def snapshot(self, key: str) -> dict[str, Any]:
        slot = self._slot(key)
        with slot.cond:
            return slot.snapshot(self._clock())

    def snapshot_all(self) -> dict[str, dict[str, Any]]:
        with self._registry_lock:
            keys = list(self._slots)
        return {key: self.snapshot(key) for key in keys}
