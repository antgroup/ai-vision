"""Cooperative task cancellation signal and durable status monitor."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from agentlens.domain.errors import TaskCancelledError

_LOCK = threading.Lock()
_ACTIVE_EVENTS: dict[str, set[threading.Event]] = {}


def signal_local_cancel(task_uuid: str) -> None:
    """Wake any in-process Runner currently executing task_uuid."""
    with _LOCK:
        events = list(_ACTIVE_EVENTS.get(task_uuid, ()))
    for event in events:
        event.set()


class TaskCancellationMonitor:
    """Tracks cooperative cancellation via local wakeup event plus throttled DB check."""

    def __init__(
        self,
        task_uuid: str,
        poll_remote: Callable[[], bool] | None = None,
        *,
        poll_interval_sec: float = 0.5,
        on_acknowledged: Callable[[], None] | None = None,
    ) -> None:
        self.task_uuid = task_uuid
        self._poll_remote = poll_remote
        self._poll_interval_sec = max(float(poll_interval_sec), 0.0)
        self._on_acknowledged = on_acknowledged
        self._event = threading.Event()
        self._ack_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        self._last_poll_at: float | None = None
        self._acknowledged = False

    def __enter__(self) -> TaskCancellationMonitor:
        with _LOCK:
            _ACTIVE_EVENTS.setdefault(self.task_uuid, set()).add(self._event)
        return self

    def __exit__(self, *args) -> None:
        with _LOCK:
            bucket = _ACTIVE_EVENTS.get(self.task_uuid)
            if bucket is not None:
                bucket.discard(self._event)
                if not bucket:
                    _ACTIVE_EVENTS.pop(self.task_uuid, None)

    def _acknowledge(self) -> None:
        callback = None
        with self._ack_lock:
            if not self._acknowledged:
                self._acknowledged = True
                callback = self._on_acknowledged
        if callback is not None:
            callback()

    def is_cancelled(self, *, force: bool = False) -> bool:
        if self._event.is_set():
            self._acknowledge()
            return True
        if self._poll_remote is None:
            return False
        now = time.monotonic()
        with self._poll_lock:
            if self._event.is_set():
                self._acknowledge()
                return True
            if (
                not force
                and self._last_poll_at is not None
                and (now - self._last_poll_at) < self._poll_interval_sec
            ):
                return False
            self._last_poll_at = now
        if self._poll_remote():
            self._event.set()
            self._acknowledge()
            return True
        return False

    def raise_if_cancelled(self, stage: str = "", *, force: bool = False) -> None:
        if self.is_cancelled(force=force):
            detail = f" ({stage})" if stage else ""
            raise TaskCancelledError(f"task {self.task_uuid} canceled{detail}")

    def sleep(self, seconds: float) -> None:
        """Sleep interruptibly, waking immediately on local cancel and throttling DB polls."""
        deadline = time.monotonic() + max(float(seconds), 0.0)
        interval = self._poll_interval_sec if self._poll_interval_sec > 0 else 0.5
        while True:
            self.raise_if_cancelled("backoff")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self._event.wait(min(remaining, interval)):
                self._acknowledge()
                raise TaskCancelledError(f"task {self.task_uuid} canceled (backoff)")
