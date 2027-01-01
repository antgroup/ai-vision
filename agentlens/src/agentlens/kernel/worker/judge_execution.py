"""Isolate synchronous Judge evaluations from other connections and rule threads."""

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock

from agentlens.diagnoser.base import Executor, ExecutorFailure, execute_with_applicability
from agentlens.infra.llm_judge.connection_limiter import ConnectionKey, ConnectionLimiter
from agentlens.service.datasource.trace import Trace


@dataclass
class _Lane:
    pool: ThreadPoolExecutor
    pending: int = 0


class WorkerJudgeExecution:
    def __init__(self, limiter: ConnectionLimiter) -> None:
        self.limiter = limiter
        self._capacity = limiter.max_concurrency + limiter.max_queue
        self._lock = Lock()
        self._lanes: dict[ConnectionKey, _Lane] = {}

    def submit(self, key: ConnectionKey, executor: Executor, trace: Trace) -> Future:
        with self._lock:
            lane = self._lanes.get(key)
            if lane is None:
                lane = _Lane(ThreadPoolExecutor(self._capacity, thread_name_prefix="judge"))
                self._lanes[key] = lane
            if lane.pending >= self._capacity:
                future: Future = Future()
                future.set_exception(
                    ExecutorFailure(
                        "judge_unavailable", "judge connection evaluation capacity full"
                    )
                )
                return future
            lane.pending += 1

        def release() -> None:
            with self._lock:
                lane.pending -= 1
                if lane.pending == 0:
                    del self._lanes[key]
                    lane.pool.shutdown(wait=False)

        def evaluate():
            try:
                return execute_with_applicability(executor, trace)
            finally:
                release()

        try:
            future = lane.pool.submit(evaluate)
        except BaseException:
            release()
            raise
        future.add_done_callback(lambda done: release() if done.cancelled() else None)
        return future
