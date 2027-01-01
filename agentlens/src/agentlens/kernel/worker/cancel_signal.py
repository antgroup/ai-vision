"""Cooperative cancellation signal for one running Task attempt.

The database is the only cancellation channel. Polling always uses a fresh short
session: the Runner session may hold a snapshot that never observes ``canceling``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from agentlens.domain.enums import TaskStatus
from agentlens.infra.llm_judge.attempts import AttemptCanceled, AttemptObservation
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger


class TaskCancelAcknowledged(Exception):
    """The Worker acknowledged an accepted cancellation; stop starting new work."""


class CancelSignal:
    def __init__(
        self,
        session_factory,
        task_uuid: str,
        worker: str,
        attempt: int,
        poll_interval: float,
    ) -> None:
        self._sf = session_factory
        self._task_uuid = task_uuid
        self._worker = worker
        self._attempt = attempt
        self._interval = poll_interval
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._last_poll: float | None = None
        self._closed = False
        self._log = get_logger("runner")

    def control_state(self) -> tuple[str, str | None, int] | None:
        with self._sf() as session:
            return TaskTable(session).get_control_state(self._task_uuid)

    def owned_canceling(self) -> bool:
        return self.control_state() == (
            TaskStatus.CANCELING.value,
            self._worker,
            self._attempt,
        )

    def is_set(self) -> bool:
        if self._event.is_set():
            return True
        if self._closed:
            return False
        with self._lock:
            if self._event.is_set():
                return True
            now = time.monotonic()
            if self._last_poll is not None and now - self._last_poll < self._interval:
                return False
            self._last_poll = now
            try:
                state = self.control_state()
            except Exception as exc:  # noqa: BLE001
                # A failed poll must not fail the sample; the next gate polls again.
                self._log.warning(
                    "runner.cancel_poll_failed",
                    task_uuid=self._task_uuid,
                    error_type=type(exc).__name__,
                )
                return False
            if state == (TaskStatus.CANCELING.value, self._worker, self._attempt):
                self._acknowledge()
            elif state != (TaskStatus.RUNNING.value, self._worker, self._attempt):
                self._event.set()
        return self._event.is_set()

    def _record_usage(self, observation: AttemptObservation | None = None) -> bool:
        with self._sf() as session:
            return TaskTable(session).record_usage(
                self._task_uuid, self._worker, self._attempt, observation
            )

    @contextmanager
    def dispatch(self) -> Iterator[None]:
        """Serialize acknowledgment with the handoff to the HTTP transport."""
        with self._lock:
            if self._event.is_set():
                raise AttemptCanceled()
            if not self._record_usage():
                self._acknowledge()
                raise AttemptCanceled()
            yield

    def observe(self, observation: AttemptObservation) -> None:
        with self._lock:
            if not self._record_usage(observation):
                self._acknowledge()

    def wait(self, seconds: float) -> bool:
        """Sleep up to ``seconds``; return True as soon as cancellation is acknowledged."""
        deadline = time.monotonic() + seconds
        while True:
            if self.is_set():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._event.wait(min(remaining, self._interval))

    def _acknowledge(self) -> None:
        if self._event.is_set():
            return
        # Stop new work first; the durable acknowledgment is best-effort and the
        # terminal write records it when this one is lost.
        self._event.set()
        try:
            with self._sf() as session:
                if not TaskTable(session).acknowledge_cancel(
                    self._task_uuid, self._worker, self._attempt
                ):
                    return
        except Exception as exc:  # noqa: BLE001
            self._log.warning(
                "runner.cancel_ack_failed",
                task_uuid=self._task_uuid,
                error_type=type(exc).__name__,
            )
            return
        self._log.info("runner.cancel_acknowledged", task_uuid=self._task_uuid)

    def close(self) -> None:
        self._closed = True
