"""Worker-local admission for individual Judge HTTP attempts."""

from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from threading import Condition, Event
from time import monotonic, time

import httpx

ConnectionKey = tuple[str, ...]
_MIN_COOLDOWN_SECONDS = 1.0
_MAX_COOLDOWN_SECONDS = 60.0
_SUCCESSES_PER_INCREASE = 3


def connection_key(base_url: str, model: str, connection_uuid: str | None) -> ConnectionKey:
    if connection_uuid:
        return ("connection", connection_uuid)
    endpoint = base_url.strip().rstrip("/")
    try:
        endpoint = str(httpx.URL(endpoint)).rstrip("/")
    except httpx.InvalidURL:
        pass  # Preserve normal transport error handling for malformed URLs.
    return ("endpoint", endpoint, model.strip())


def _cooldown_seconds(retry_after: str | None) -> float:
    if retry_after:
        value = retry_after.strip()
        try:
            if value.isascii() and value.isdecimal():
                # Bound conversion even for headers exceeding Python's integer digit limit.
                digits = value.lstrip("0")
                delay = float(digits or "0") if len(digits) < 3 else _MAX_COOLDOWN_SECONDS
            else:
                date = parsedate_to_datetime(value)
                delay = date.timestamp() - time() if date.tzinfo else _MIN_COOLDOWN_SECONDS
            return min(_MAX_COOLDOWN_SECONDS, max(_MIN_COOLDOWN_SECONDS, delay))
        except (TypeError, ValueError, OverflowError, OSError, IndexError):
            pass
    return _MIN_COOLDOWN_SECONDS


class ConnectionAdmissionError(RuntimeError):
    """An attempt could not enter the connection's dispatch window."""


@dataclass
class _Connection:
    limit: int
    in_flight: int = 0
    waiters: deque[object] = field(default_factory=deque)
    generation: int = 0
    cooldown_until: float = 0.0
    successes: int = 0


@dataclass
class _DispatchSlot:
    limiter: "ConnectionLimiter"
    state: _Connection
    generation: int
    clean: bool = False

    def rate_limited(self, retry_after: str | None) -> None:
        delay = _cooldown_seconds(retry_after)
        with self.limiter._changed:
            state = self.state
            state.generation += 1
            state.limit = 1
            state.successes = 0
            state.cooldown_until = max(state.cooldown_until, monotonic() + delay)
            self.limiter._changed.notify_all()


class ConnectionLimiter:
    def __init__(
        self,
        *,
        max_concurrency: int = 4,
        max_queue: int = 16,
        max_wait_seconds: float = 30.0,
    ) -> None:
        self.max_concurrency = max_concurrency
        self.max_queue = max_queue
        self.max_wait_seconds = max_wait_seconds
        self._changed = Condition()
        self._connections: dict[ConnectionKey, _Connection] = {}

    @contextmanager
    def dispatch(
        self, key: ConnectionKey, cancel_event: Event | None = None
    ) -> Iterator[_DispatchSlot]:
        deadline = monotonic() + self.max_wait_seconds
        with self._changed:
            state = self._connections.setdefault(key, _Connection(limit=self.max_concurrency))
            try:
                generation = self._acquire(state, deadline, cancel_event)
            except BaseException:
                self._forget_idle(key, state)
                raise
        slot = _DispatchSlot(self, state, generation)
        try:
            yield slot
        finally:
            with self._changed:
                state.in_flight -= 1
                # A response dispatched before a 429 cannot advance recovery.
                if slot.generation == state.generation and state.limit < self.max_concurrency:
                    state.successes = state.successes + 1 if slot.clean else 0
                    if state.successes == _SUCCESSES_PER_INCREASE:
                        state.limit += 1
                        state.successes = 0
                self._forget_idle(key, state)
                self._changed.notify_all()

    def _acquire(self, state: _Connection, deadline: float, cancel_event: Event | None) -> int:
        waiter = None
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise ConnectionAdmissionError("judge connection wait canceled")
                now = monotonic()
                if now >= deadline:
                    raise ConnectionAdmissionError("judge connection wait timed out")
                first = state.waiters[0] if state.waiters else None
                cooldown = state.cooldown_until - now
                if first is waiter and state.in_flight < state.limit and cooldown <= 0:
                    state.in_flight += 1
                    return state.generation
                if waiter is None:
                    if len(state.waiters) >= self.max_queue:
                        raise ConnectionAdmissionError("judge connection queue full")
                    waiter = object()
                    state.waiters.append(waiter)
                wait = min(deadline - now, cooldown) if cooldown > 0 else deadline - now
                # threading.Event cannot wake a Condition directly.
                self._changed.wait(min(wait, 0.1) if cancel_event is not None else wait)
        finally:
            if waiter is not None:
                state.waiters.remove(waiter)
                self._changed.notify_all()

    def _forget_idle(self, key: ConnectionKey, state: _Connection) -> None:
        if (
            not state.in_flight
            and not state.waiters
            and state.limit == self.max_concurrency
            and state.cooldown_until <= monotonic()
        ):
            del self._connections[key]
