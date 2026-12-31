"""Attempt-local telemetry. This module has no dependency on diagnosis results or scores."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from math import ceil
from threading import Lock
from time import perf_counter
from typing import TypeVar

from sqlalchemy.exc import SQLAlchemyError

from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.task import Task
from agentlens.logging import get_logger

DEFAULT_PROGRESS_INTERVAL_SEC = 1.0
_WINDOW_SECONDS = 30
_SLOW_STAGE_MS = 250
_MAX_EVALUATORS = 64
_P95_SAMPLE_SIZE = 128
_log = get_logger("runner.progress")
T = TypeVar("T")


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


@dataclass
class _Evaluator:
    name: str
    mode: str
    completed: int = 0
    calls: int = 0
    work: float = 0
    wall: float = 0
    active_count: int = 0
    active_since: float | None = None
    bindings: int = 0
    recent: deque[float] = field(default_factory=lambda: deque(maxlen=_P95_SAMPLE_SIZE))


class LiveProgress:
    def __init__(
        self,
        task: Task,
        write: Callable[[dict], bool],
        interval: float,
    ) -> None:
        self.attempt = task.attempt
        self.interval = interval
        self._write = write
        self._task_uuid = task.uuid
        self._started = perf_counter() - max(
            0.0, (datetime.now() - task.started_at).total_seconds() if task.started_at else 0.0
        )
        self._last_write = float("-inf")
        self._owned = True
        self._lock = Lock()
        self._evaluators: dict[str, _Evaluator] = {}
        self._stage: str | None = None
        self._phase1 = 0.0
        self._hydrate = 0.0
        self._batch_count = 0
        self._samples = 0
        self._total: int | None = None
        # Coalesce completions by monotonic second so memory is independent of sample rate.
        self._buckets: deque[tuple[int, int, int]] = deque(maxlen=_WINDOW_SECONDS + 1)

    def plan(self, total: int, diagnosers: list[Diagnoser]) -> None:
        self._total = total
        for d in diagnosers:
            if d.uuid not in self._evaluators:
                self._evaluators[d.uuid] = _Evaluator(d.name, d.mode.value)
            self._evaluators[d.uuid].bindings += 1

    def stage(self, name: str) -> None:
        if name == self._stage:
            return
        self._stage = name
        self.publish(force=True)

    def phase1_done(self, duration: float) -> None:
        self._phase1 = duration

    def hydration_batch_done(self, duration: float) -> None:
        self._hydrate += duration
        self._batch_count += 1
        self.publish()

    def _tick(self, *, samples: int = 0, checks: int = 0) -> None:
        second = int(perf_counter())
        if self._buckets and self._buckets[-1][0] == second:
            _, previous_samples, previous_checks = self._buckets.pop()
            samples += previous_samples
            checks += previous_checks
        self._buckets.append((second, samples, checks))

    def sample_done(self) -> None:
        with self._lock:
            self._samples += 1
            self._tick(samples=1)
        self.publish()

    def check_done(self, uuid: str) -> None:
        with self._lock:
            self._evaluators[uuid].completed += 1
            self._tick(checks=1)

    def evaluate(self, uuid: str, execute: Callable[..., T], *args) -> T:
        evaluator = self._evaluators[uuid]
        with self._lock:
            started = perf_counter()
            if not evaluator.active_count:
                evaluator.active_since = started
            evaluator.active_count += 1
        try:
            return execute(*args)
        finally:
            with self._lock:
                finished = perf_counter()
                duration = finished - started
                evaluator.calls += 1
                evaluator.work += duration
                evaluator.recent.append(duration)
                evaluator.active_count -= 1
                if not evaluator.active_count:
                    assert evaluator.active_since is not None
                    evaluator.wall += finished - evaluator.active_since
                    evaluator.active_since = None
                evaluator.completed += 1
                self._tick(checks=1)

    def _snapshot(self, now: float) -> dict:
        phase1 = self._phase1
        hydrate = self._hydrate
        evaluators = []
        with self._lock:
            samples = self._samples
            checks = sum(item.completed for item in self._evaluators.values())
            recent = [bucket for bucket in self._buckets if bucket[0] > int(now) - _WINDOW_SECONDS]
            for uuid, item in self._evaluators.items():
                occupied = item.wall
                if item.active_since is not None:
                    occupied += max(0.0, now - item.active_since)
                evaluators.append((occupied, uuid, item))
            evaluators.sort(key=lambda row: (-row[0], row[1]))
            rows = []
            for occupied, uuid, item in evaluators[:_MAX_EVALUATORS]:
                times = sorted(item.recent)
                rows.append(
                    {
                        "diagnoser_uuid": uuid,
                        "name": item.name,
                        "mode": item.mode,
                        "completed_checks": item.completed,
                        "total_checks": (self._total or 0) * item.bindings,
                        "cumulative_work_ms": _ms(item.work),
                        "wall_ms": _ms(occupied),
                        "avg_ms": _ms(item.work / item.calls) if item.calls else None,
                        "p95_ms": _ms(times[ceil(len(times) * 0.95) - 1]) if times else None,
                    }
                )
        wall = phase1 + hydrate
        bottleneck = None
        if rows and rows[0]["wall_ms"] > _ms(wall):
            if rows[0]["wall_ms"] >= _SLOW_STAGE_MS:
                bottleneck = {
                    "kind": "evaluator",
                    **{key: rows[0][key] for key in ("diagnoser_uuid", "name", "mode")},
                }
        elif _ms(wall) >= _SLOW_STAGE_MS:
            bottleneck = {"kind": "trace_retrieval"}
        elapsed = now - self._started
        rate_seconds = min(_WINDOW_SECONDS, max(1, elapsed))
        return {
            "attempt": self.attempt,
            "updated_at": datetime.now().isoformat(),
            "elapsed_ms": _ms(elapsed),
            "samples": {"completed": samples, "total": self._total},
            "checks": {
                "completed": checks,
                "total": (
                    self._total * sum(item.bindings for item in self._evaluators.values())
                    if self._total is not None
                    else None
                ),
            },
            "recent_throughput": {
                "samples_per_sec": round(sum(s for _, s, _ in recent) / rate_seconds, 2),
                "checks_per_sec": round(sum(c for _, _, c in recent) / rate_seconds, 2),
                "window_seconds": _WINDOW_SECONDS,
            },
            "current_stage": self._stage,
            "stages": {
                "trace_retrieval": {
                    "wall_ms": _ms(wall),
                    "phase1_ms": _ms(phase1),
                    "hydrate_ms": _ms(hydrate),
                    "batch_count": self._batch_count,
                },
                "evaluators": rows,
                "omitted_evaluators": len(evaluators) - len(rows),
            },
            "bottleneck": bottleneck,
        }

    def publish(self, *, force: bool = False) -> None:
        now = perf_counter()
        if not self._owned or self._stage is None:
            return
        if not force and now - self._last_write < self.interval:
            return
        try:
            self._owned = self._write(self._snapshot(now))
        except SQLAlchemyError as exc:
            _log.warning(
                "runner.progress_write_failed", task_uuid=self._task_uuid, error=type(exc).__name__
            )
        finally:
            self._last_write = perf_counter()
