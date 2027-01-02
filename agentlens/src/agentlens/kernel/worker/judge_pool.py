"""Bound Worker Judge checks separately from the shared Rule threads."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Event, Lock
from typing import TypeVar

from agentlens.infra.llm_judge.admission import ConnectionGate, JudgeAdmission, judge_scope

_T = TypeVar("_T")
_Key = tuple[str, str]


@dataclass
class _Connection:
    gate: ConnectionGate = field(default_factory=ConnectionGate)
    scheduled: int = 0


class WorkerJudgePool:
    def __init__(self, *, workers: int = 64, per_connection: int = 16) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="judge")
        self._lock = Lock()
        self._connections: dict[_Key, _Connection] = {}
        self._workers = workers
        self._per_connection = per_connection
        self._scheduled = 0

    def _reserve(self, key: _Key) -> _Connection | None:
        # Do not put an unbounded second queue in front of the timed FIFO.
        with self._lock:
            if self._scheduled >= self._workers:
                return None
            if key not in self._connections:
                if len(self._connections) >= 256:
                    self._connections = {
                        k: v
                        for k, v in self._connections.items()
                        if v.scheduled or not v.gate.can_forget()
                    }
                    if len(self._connections) >= 256:
                        return None
                self._connections[key] = _Connection()
            connection = self._connections[key]
            if connection.scheduled >= self._per_connection:
                return None
            connection.scheduled += 1
            self._scheduled += 1
            return connection

    def _release(self, key: _Key) -> None:
        with self._lock:
            connection = self._connections[key]
            self._scheduled -= 1
            connection.scheduled -= 1
            if not connection.scheduled and connection.gate.recovered():
                del self._connections[key]

    def submit(self, key: _Key, abandoned: Event, check: Callable[[], _T]) -> Future[_T] | None:
        if abandoned.is_set() or (connection := self._reserve(key)) is None:
            return None

        def run() -> _T:
            with judge_scope(JudgeAdmission(connection.gate, abandoned)):
                return check()

        try:
            future = self._pool.submit(run)
        except BaseException:
            self._release(key)
            raise
        # Cancellation before run() starts also releases the scheduled slot.
        future.add_done_callback(lambda _: self._release(key))
        return future

    def shutdown(self) -> None:
        self._pool.shutdown()
