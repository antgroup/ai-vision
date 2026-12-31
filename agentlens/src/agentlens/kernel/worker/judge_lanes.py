"""Separate threads per model connection, so a throttled one cannot starve the others."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from time import monotonic
from typing import Any

from agentlens.diagnoser.base import ExecutorFailure
from agentlens.infra.llm_judge.connection_gate import MAX_IN_FLIGHT

# Runners wait for each Trace, so admitted Tasks already limit this queue. These bounds only
# stop a pathological backlog and stay clear of a busy but healthy connection.
MAX_OUTSTANDING = 1024
MAX_START_WAIT_SEC = 600.0


class _Lane:
    def __init__(self) -> None:
        self.pool = ThreadPoolExecutor(max_workers=MAX_IN_FLIGHT, thread_name_prefix="judge")
        self.outstanding = 0


class JudgeLanes:
    def __init__(self) -> None:
        self._lock = Lock()
        self._lanes: dict[str, _Lane] = {}

    def submit(self, connection_uuid: str, fn: Callable[..., Any], *args: Any) -> Future:
        with self._lock:
            lane = self._lanes.get(connection_uuid)
            if lane is None:
                lane = self._lanes[connection_uuid] = _Lane()
            if lane.outstanding >= MAX_OUTSTANDING:
                refused: Future = Future()
                refused.set_exception(_overloaded("queue is full"))
                return refused
            future = lane.pool.submit(_start, monotonic() + MAX_START_WAIT_SEC, fn, args)
            lane.outstanding += 1
        # Also runs for a cancelled future. Registered outside the lock because a finished
        # future invokes it immediately.
        future.add_done_callback(lambda _: self._finished(connection_uuid, lane))
        return future

    def _finished(self, connection_uuid: str, lane: _Lane) -> None:
        with self._lock:
            lane.outstanding -= 1
            if lane.outstanding:
                return
            del self._lanes[connection_uuid]
        lane.pool.shutdown(wait=False)


def _overloaded(reason: str) -> ExecutorFailure:
    return ExecutorFailure("judge_unavailable", "LLM 评判失败", {"error": f"judge lane {reason}"})


def _start(deadline: float, fn: Callable[..., Any], args: tuple) -> Any:
    if monotonic() >= deadline:
        raise _overloaded("wait timed out")
    return fn(*args)
