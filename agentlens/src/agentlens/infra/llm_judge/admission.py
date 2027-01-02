"""Process-local admission for individual Worker Judge HTTP attempts."""

import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from threading import Condition, Event


class AdmissionUnavailable(RuntimeError):
    """No HTTP request was sent for this attempt."""


def retry_delay(value: str | None) -> float:
    """Convert Retry-After once. All subsequent waiting uses a monotonic clock."""
    value = (value or "").strip()
    if value.isascii() and value.isdigit():
        return float(value)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(0.0, date.timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return 1.0


class ConnectionGate:
    """A connection's waiters, in-flight limit and rate-limit history."""

    def __init__(self, *, capacity: int = 4, wait_seconds: float = 30.0) -> None:
        self._condition = Condition()
        self._queue: deque[object] = deque()
        self._in_flight = 0
        self._capacity = self._limit = capacity
        self._wait_seconds = wait_seconds
        self._generation = 0
        self._resume_at = 0.0
        self._successes = 0

    def throttled(self, retry_after: str | None) -> None:
        delay = retry_delay(retry_after)
        with self._condition:
            self._resume_at = max(self._resume_at, time.monotonic() + delay)
            self._generation += 1
            self._limit = 1
            self._successes = 0
            self._condition.notify_all()

    def recovered(self) -> bool:
        with self._condition:
            return self._limit == self._capacity and time.monotonic() >= self._resume_at

    def can_forget(self) -> bool:
        # Under registry pressure, idle connections may lose old ramp history,
        # never an active Retry-After interval.
        with self._condition:
            return time.monotonic() >= self._resume_at + 60

    def _enter(self, abandoned: Event) -> int:
        deadline = time.monotonic() + self._wait_seconds
        waiter = object()
        with self._condition:
            if len(self._queue) >= 16:
                raise AdmissionUnavailable
            self._queue.append(waiter)
            try:
                while True:
                    now = time.monotonic()
                    if abandoned.is_set() or now >= deadline:
                        raise AdmissionUnavailable
                    if (
                        self._queue[0] is waiter
                        and now >= self._resume_at
                        and self._in_flight < self._limit
                    ):
                        self._in_flight += 1
                        return self._generation
                    # Event cancellation does not signal the condition.
                    delay = min(deadline - now, 0.05)
                    if self._resume_at > now:
                        delay = min(delay, self._resume_at - now)
                    self._condition.wait(delay)
            finally:
                self._queue.remove(waiter)
                self._condition.notify_all()

    @contextmanager
    def attempt(self, abandoned: Event) -> Iterator["Permit"]:
        generation = self._enter(abandoned)
        permit = Permit(self, generation, abandoned)
        try:
            yield permit
        finally:
            with self._condition:
                self._in_flight -= 1
                if (
                    permit.success
                    and generation == self._generation
                    and self._limit < self._capacity
                ):
                    self._successes += 1
                    if self._successes == self._limit:
                        self._limit += 1
                        self._successes = 0
                self._condition.notify_all()


@dataclass
class Permit:
    gate: ConnectionGate
    generation: int
    abandoned: Event
    success: bool = False

    def check_dispatch(self) -> None:
        # A different request may have received 429 during a ledger commit.
        # Never send late, requeue a reservation, or claim again to repair it.
        with self.gate._condition:
            if self.abandoned.is_set() or self.generation != self.gate._generation:
                raise AdmissionUnavailable


@dataclass(frozen=True)
class JudgeAdmission:
    gate: ConnectionGate
    abandoned: Event


# Bound only around a saved Worker check. Neither Trials nor connection probes
# in the same process inherit a Worker's connection or cancellation signal.
current_admission: ContextVar[JudgeAdmission | None] = ContextVar("judge_admission", default=None)


@contextmanager
def judge_scope(admission: JudgeAdmission) -> Iterator[None]:
    token = current_admission.set(admission)
    try:
        yield
    finally:
        current_admission.reset(token)
