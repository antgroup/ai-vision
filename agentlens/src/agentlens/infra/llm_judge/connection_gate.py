"""Process-local pacing of Judge requests that share one saved model connection.

The gate decides only when an attempt may start. It never counts, claims or repeats requests,
and it stores no prompt, credential or endpoint.
"""

from __future__ import annotations

import math
import re
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from threading import Condition, Event, Lock
from time import monotonic

# Matches the size of the diagnosis pool, so an unthrottled connection keeps its throughput.
MAX_IN_FLIGHT = 8
MAX_WAITING = 32
MIN_COOLDOWN_SEC = 1.0
# A longer pause is probed again after this interval, so one absurd header cannot disable a
# connection until the process restarts.
MAX_COOLDOWN_SEC = 300.0
# Formal Tasks can ride out a per-minute limit. Trials are synchronous: the platform allows 30
# seconds beyond the HTTP timeouts for at most two Judge calls and their backoff.
TASK_QUEUE_TIMEOUT_SEC = 120.0
DEFAULT_QUEUE_TIMEOUT_SEC = 10.0

_DELAY_SECONDS_RE = re.compile(r"[0-9]+(\.[0-9]+)?")


class AdmissionRefused(RuntimeError):
    """The attempt was not sent. This is neither an HTTP failure nor a budget refusal."""


def cooldown_seconds(retry_after: str | None) -> float:
    """Read delay seconds or an HTTP date; anything unusable means the minimum cooldown."""
    value = (retry_after or "").strip()
    seconds = MIN_COOLDOWN_SEC
    if _DELAY_SECONDS_RE.fullmatch(value):
        seconds = float(value)
    else:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            seconds = (date - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, IndexError, OverflowError):
            pass
    return min(max(seconds, MIN_COOLDOWN_SEC), MAX_COOLDOWN_SEC)


class ConnectionGate:
    """FIFO admission with a cooldown and additive recovery."""

    def __init__(self) -> None:
        self._changed = Condition()
        self._waiting: deque[object] = deque()
        self._in_flight = 0
        self._limit = MAX_IN_FLIGHT
        self._successes = 0
        self._resume_at = 0.0
        self._epoch = 0

    def enter(self, deadline: float, closed: Event, *, first: bool = False) -> int:
        """Take a slot and return the throttle epoch it belongs to."""
        place = object()
        with self._changed:
            if first:
                self._waiting.appendleft(place)
            elif len(self._waiting) >= MAX_WAITING:
                raise AdmissionRefused("model connection queue is full")
            else:
                self._waiting.append(place)
            try:
                while True:
                    now = monotonic()
                    if closed.is_set():
                        raise AdmissionRefused("judge client closed")
                    cooling = self._resume_at - now
                    if cooling <= 0 and self._waiting[0] is place and self._in_flight < self._limit:
                        break
                    if cooling > 0 and self._resume_at >= deadline:
                        # Waiting cannot succeed, so free the thread now.
                        raise AdmissionRefused(
                            f"model connection rate limited for {math.ceil(cooling)}s"
                        )
                    if now >= deadline:
                        raise AdmissionRefused("model connection queue wait timed out")
                    self._changed.wait(cooling if cooling > 0 else deadline - now)
            finally:
                # Covers refusal and interruption: an abandoned place must not block the next.
                self._waiting.remove(place)
                self._changed.notify_all()
            self._in_flight += 1
            return self._epoch

    def leave(self, epoch: int, *, clean: bool) -> None:
        with self._changed:
            self._in_flight -= 1
            # A request admitted before the latest 429 says nothing about recovery.
            if clean and epoch == self._epoch and self._limit < MAX_IN_FLIGHT:
                self._successes += 1
                if self._successes >= self._limit:
                    self._limit += 1
                    self._successes = 0
            self._changed.notify_all()

    def throttle(self, cooldown: float) -> None:
        with self._changed:
            self._resume_at = max(self._resume_at, monotonic() + cooldown)
            self._epoch += 1
            self._limit = 1
            self._successes = 0
            self._changed.notify_all()

    def throttled_since(self, epoch: int) -> bool:
        with self._changed:
            return epoch != self._epoch

    def wake(self) -> None:
        with self._changed:
            self._changed.notify_all()


class CallAdmission:
    """One judge() call. Its attempts share a single queue-time allowance.

    Without a gate every operation is a no-op, which keeps probes, model validation and
    unsaved connections on their existing path.
    """

    def __init__(self, gate: ConnectionGate | None, queue_timeout: float, closed: Event) -> None:
        self._gate = gate
        self._allowance = queue_timeout
        self._closed = closed
        self._epoch: int | None = None
        self.clean = False

    @contextmanager
    def attempt(self) -> Iterator[None]:
        self.clean = False
        self._enter()
        try:
            yield
        finally:
            self._leave()

    def confirm(self) -> None:
        """Hold back a claimed attempt if a 429 arrived while its claim was being stored.

        It requeues at the front and keeps its ticket, so it is still sent at most once.
        """
        if self._gate and self._epoch is not None and self._gate.throttled_since(self._epoch):
            self._leave()
            self._enter(first=True)

    def rate_limited(self, retry_after: str | None) -> float | None:
        if self._gate is None:
            return None
        cooldown = cooldown_seconds(retry_after)
        self._gate.throttle(cooldown)
        return cooldown

    def _enter(self, *, first: bool = False) -> None:
        if self._gate is None:
            return
        started = monotonic()
        try:
            self._epoch = self._gate.enter(started + self._allowance, self._closed, first=first)
        finally:
            self._allowance = max(0.0, self._allowance - (monotonic() - started))

    def _leave(self) -> None:
        if self._gate is not None and self._epoch is not None:
            epoch, self._epoch = self._epoch, None
            self._gate.leave(epoch, clean=self.clean)


_gates: dict[str, ConnectionGate] = {}
_gates_lock = Lock()


def connection_gate(connection_uuid: str) -> ConnectionGate:
    """Return the process-wide gate.

    Gates outlive the Task that was throttled, so the next Task still observes its cooldown.
    They are small and limited by the number of saved connections, hence never evicted.
    """
    with _gates_lock:
        return _gates.setdefault(connection_uuid, ConnectionGate())
