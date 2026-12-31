"""Process-local admission for evaluations sharing a ModelConnection."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime
from math import isfinite
from threading import Condition, Event, Lock
from time import monotonic, time

# Leave room in the eight-thread diagnosis pool even during retry backoff.
_MAX_CALLERS = 6
_MAX_IN_FLIGHT = 4
# Leave forwarding headroom for synchronous Trials with up to three attempts.
_WAIT_SECONDS = 5.0
_IDLE_SECONDS = 300.0


class AdmissionError(RuntimeError):
    """A local refusal, separate from a durable budget refusal."""


def _retry_delay(header: str | None) -> float:
    """Convert a provider delay or HTTP date once, then wait on the monotonic clock."""
    if header:
        try:
            seconds = float(header)
        except ValueError:
            try:
                date = parsedate_to_datetime(header)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=UTC)
                seconds = date.timestamp() - time()
            except (ValueError, TypeError, OverflowError, OSError):
                return 1.0
        if isfinite(seconds) and seconds >= 0:
            return min(seconds, 86400.0)
    return 1.0


class ConnectionGate:
    def __init__(self) -> None:
        self.callers = 0
        self.expires_at = 0.0
        self.changed = Condition()
        self.waiters: deque[object] = deque()
        self.in_flight = 0
        self.limit = _MAX_IN_FLIGHT
        self.resume_at = 0.0
        self.generation = 0
        self.successes = 0

    @contextmanager
    def attempt(self, closed: Event) -> Iterator[int]:
        deadline = monotonic() + _WAIT_SECONDS
        waiter = object()
        with self.changed:
            self.waiters.append(waiter)
            try:
                while True:
                    now = monotonic()
                    if closed.is_set():
                        raise AdmissionError("judge client closed")
                    if now >= deadline:
                        raise AdmissionError("judge connection wait timed out")
                    if (
                        self.waiters[0] is waiter
                        and self.in_flight < self.limit
                        and now >= self.resume_at
                    ):
                        break
                    wake = min(deadline, self.resume_at) if self.resume_at > now else deadline
                    self.changed.wait(wake - now)
            finally:
                # An abandoned head must not strand the next waiter.
                self.waiters.remove(waiter)
                self.changed.notify_all()
            self.in_flight += 1
            generation = self.generation
        try:
            yield generation
        finally:
            with self.changed:
                self.in_flight -= 1
                self.changed.notify_all()

    def check_dispatch(self, generation: int, closed: Event) -> None:
        # A concurrent close or 429 may have arrived during a slow ledger commit.
        with self.changed:
            if closed.is_set():
                raise AdmissionError("judge client closed")
            if generation != self.generation:
                raise AdmissionError("judge connection throttled during authorization")

    def throttle(self, retry_after: str | None) -> None:
        delay = _retry_delay(retry_after)
        with self.changed:
            self.generation += 1
            self.resume_at = max(self.resume_at, monotonic() + delay)
            self.limit = 1
            self.successes = 0

    def succeeded(self, generation: int) -> None:
        with self.changed:
            if generation != self.generation or self.limit == _MAX_IN_FLIGHT:
                return
            self.successes += 1
            if self.successes == self.limit:
                self.limit += 1
                self.successes = 0
                self.changed.notify_all()


_lock = Lock()
_connections: dict[str, ConnectionGate] = {}
_next_cleanup = 0.0


@contextmanager
def connection_call(uuid: str | None) -> Iterator[ConnectionGate | None]:
    """Count the whole call, including time outside an attempt between retries."""
    global _next_cleanup
    if not uuid:
        yield None
        return
    with _lock:
        now = monotonic()
        if now >= _next_cleanup:
            for key, state in list(_connections.items()):
                if not state.callers and state.expires_at <= now:
                    del _connections[key]
            _next_cleanup = now + _IDLE_SECONDS
        connection = _connections.get(uuid)
        if connection is None:
            connection = _connections[uuid] = ConnectionGate()
        if connection.callers >= _MAX_CALLERS:
            raise AdmissionError("judge connection queue full")
        connection.callers += 1
    try:
        yield connection
    finally:
        with _lock:
            connection.callers -= 1
            if not connection.callers:
                if connection.limit == _MAX_IN_FLIGHT:
                    del _connections[uuid]
                else:
                    # A fresh Task must still observe the last Task's cooldown and ramp.
                    connection.expires_at = max(monotonic(), connection.resume_at) + _IDLE_SECONDS


def wake_waiters(uuid: str | None) -> None:
    if uuid:
        with _lock:
            connection = _connections.get(uuid)
        if connection is not None:
            with connection.changed:
                connection.changed.notify_all()
