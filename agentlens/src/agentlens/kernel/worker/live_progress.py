"""Live progress of one Task attempt: in-memory timers and a bounded publisher.

The Runner only updates counters. A daemon thread turns them into snapshots and writes
them on its own database session, so a slow or failing write cannot reach the evaluation.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock, Thread

from agentlens.diagnoser.base import ApplicabilitySkipped
from agentlens.domain.task_progress import (
    MAX_EVALUATOR_NAME,
    MAX_PROGRESS_EVALUATORS,
    STAGE_ORDER,
    CheckProgress,
    EvaluatorTiming,
    ProgressStage,
    SampleProgress,
    Slowest,
    StageTiming,
    TaskProgress,
    Throughput,
)
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger

PUBLISH_INTERVAL_SEC = 2.0
MAX_RETRY_INTERVAL_SEC = 30.0
WINDOW_SEC = 30.0
# A stage is reported as slow only when it took most of the window, and a single
# evaluator only when it also clearly exceeds the next one.
_DOMINANT_SHARE = 0.5
_EVALUATOR_MARGIN = 1.5
# At most one progress write per process holds a pooled connection, so an unresponsive
# database cannot let progress exhaust the pool that evaluations use.
_WRITE_SLOT = Lock()


@dataclass
class _Evaluator:
    name: str
    mode: str
    completed: int = 0
    skipped: int = 0
    seconds: float = 0.0
    calls: dict[int, float] = field(default_factory=dict)

    def work(self, now: float) -> float:
        return self.seconds + sum(now - started for started in self.calls.values())


@dataclass(frozen=True)
class _Observation:
    at: float
    samples: int
    checks: int
    stages: dict[ProgressStage, float]
    evaluators: dict[str, float]


class LiveProgress:
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = Lock()
        self._stop = Event()
        self._started = self._stage_started = clock()
        self._stage: ProgressStage = "preparing"
        self._stages: dict[ProgressStage, float] = {}
        self._evaluators: dict[str, _Evaluator] = {}
        self._samples = 0
        self._total_samples: int | None = None
        self._sequence = 0
        self._call_id = 0
        self._window = deque([_Observation(self._started, 0, 0, {}, {})])

    def enter(self, stage: ProgressStage) -> None:
        with self._lock:
            now = self._clock()
            self._stages[self._stage] = (
                self._stages.get(self._stage, 0.0) + now - self._stage_started
            )
            self._stage, self._stage_started = stage, now

    def set_evaluators(self, diagnosers) -> None:
        with self._lock:
            self._evaluators = {
                d.uuid: _Evaluator(str(d.name)[:MAX_EVALUATOR_NAME], d.mode.value)
                for d in diagnosers
            }

    def set_total_samples(self, total: int) -> None:
        with self._lock:
            self._total_samples = total

    def sample_done(self) -> None:
        with self._lock:
            self._samples += 1

    def check_resolved(self, diagnoser_uuid: str, *, skipped: bool = False) -> None:
        """Count a check that needed no executor call."""
        with self._lock:
            self._resolve(diagnoser_uuid, skipped)

    def run_check(self, diagnoser_uuid: str, execute, *args):
        """Time one executor call on its pool thread, excluding the wait for a thread."""
        with self._lock:
            evaluator = self._evaluators.get(diagnoser_uuid)
            self._call_id += 1
            call_id = self._call_id
            started = self._clock()
            if evaluator is not None:
                evaluator.calls[call_id] = started
        skipped = False
        try:
            result = execute(*args)
            skipped = isinstance(result, ApplicabilitySkipped)
            return result
        finally:
            with self._lock:
                if evaluator is not None:
                    evaluator.calls.pop(call_id, None)
                    evaluator.seconds += self._clock() - started
                self._resolve(diagnoser_uuid, skipped)

    def _resolve(self, diagnoser_uuid: str, skipped: bool) -> None:
        evaluator = self._evaluators.get(diagnoser_uuid)
        if evaluator is not None:
            evaluator.completed += 1
            evaluator.skipped += int(skipped)

    def snapshot(self, attempt: int) -> TaskProgress:
        with self._lock:
            now = self._clock()
            stage_ms = now - self._stage_started
            stages = dict(self._stages)
            stages[self._stage] = stages.get(self._stage, 0.0) + stage_ms
            work = {uuid: item.work(now) for uuid, item in self._evaluators.items()}
            checks = sum(item.completed for item in self._evaluators.values())
            current = _Observation(now, self._samples, checks, stages, work)
            while len(self._window) > 1 and self._window[1].at <= now - WINDOW_SEC:
                self._window.popleft()
            base = self._window[0]
            self._window.append(current)
            self._sequence += 1
            slowest = _slowest(base, current)
            shown = self._evaluators
            if len(shown) > MAX_PROGRESS_EVALUATORS:
                named = slowest.evaluator_uuid if slowest is not None else None
                top = sorted(work, key=lambda uuid: (uuid == named, work[uuid]), reverse=True)
                keep = set(top[:MAX_PROGRESS_EVALUATORS])
                shown = {uuid: item for uuid, item in shown.items() if uuid in keep}
            total = self._total_samples
            seconds = now - base.at
            per_minute = 60 / seconds if seconds > 0 else 0.0
            return TaskProgress(
                attempt=attempt,
                sequence=self._sequence,
                updated_at=datetime.now(),
                stage=self._stage,
                stage_ms=_ms(stage_ms),
                elapsed_ms=_ms(now - self._started),
                samples=SampleProgress(completed=self._samples, total=total),
                checks=CheckProgress(
                    completed=checks,
                    skipped=sum(item.skipped for item in self._evaluators.values()),
                    total=None if total is None else total * len(self._evaluators),
                ),
                throughput=Throughput(
                    window_ms=_ms(seconds),
                    samples_per_minute=round((self._samples - base.samples) * per_minute, 2),
                    checks_per_minute=round((checks - base.checks) * per_minute, 2),
                ),
                stages=[
                    StageTiming(stage=stage, wall_ms=_ms(stages[stage]))
                    for stage in STAGE_ORDER
                    if stage in stages
                ],
                cumulative_check_ms=_ms(sum(work.values())),
                evaluators=[
                    EvaluatorTiming(
                        uuid=uuid,
                        name=item.name,
                        mode=item.mode,
                        completed=item.completed,
                        skipped=item.skipped,
                        work_ms=_ms(work[uuid]),
                        current_call_ms=(
                            _ms(now - min(item.calls.values())) if item.calls else None
                        ),
                    )
                    for uuid, item in shown.items()
                ],
                evaluator_count=len(self._evaluators),
                slowest=slowest,
            )

    def publish(self, session_factory, task_uuid: str, worker: str, attempt: int) -> Thread | None:
        """Write a snapshot now and then at a fixed interval until close() or lost ownership."""

        def loop() -> None:
            failures = 0
            while not self._stop.is_set():
                try:
                    if _WRITE_SLOT.acquire(timeout=PUBLISH_INTERVAL_SEC):
                        try:
                            payload = self.snapshot(attempt).model_dump(mode="json")
                            with session_factory() as session:
                                if not TaskTable(session).save_live_progress(
                                    task_uuid, worker, attempt, payload
                                ):
                                    return
                        finally:
                            _WRITE_SLOT.release()
                    failures = 0
                except Exception as exc:  # noqa: BLE001
                    failures += 1
                    if failures == 1:
                        get_logger("runner").warning(
                            "runner.progress_unavailable",
                            task_uuid=task_uuid,
                            attempt=attempt,
                            error_type=type(exc).__name__,
                        )
                self._stop.wait(min(PUBLISH_INTERVAL_SEC * 2**failures, MAX_RETRY_INTERVAL_SEC))

        thread = Thread(target=loop, name="task-progress", daemon=True)
        try:
            thread.start()
        except RuntimeError as exc:
            get_logger("runner").warning(
                "runner.progress_unavailable",
                task_uuid=task_uuid,
                attempt=attempt,
                error_type=type(exc).__name__,
            )
            return None
        return thread

    def close(self) -> None:
        # No join: a write already in flight is fenced by status, worker and attempt.
        self._stop.set()


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def _slowest(base: _Observation, current: _Observation) -> Slowest | None:
    seconds = current.at - base.at
    spent = {stage: value - base.stages.get(stage, 0.0) for stage, value in current.stages.items()}
    stage = max(spent, key=lambda key: spent[key])
    # Shares of a window shorter than one interval say nothing about slowness.
    if seconds < PUBLISH_INTERVAL_SEC or spent[stage] < seconds * _DOMINANT_SHARE:
        return None
    if stage == "evaluation":
        work = sorted(
            (
                (value - base.evaluators.get(uuid, 0.0), uuid)
                for uuid, value in current.evaluators.items()
            ),
            reverse=True,
        )
        if (
            work
            and work[0][0] >= spent[stage] * _DOMINANT_SHARE
            and (len(work) == 1 or work[0][0] >= work[1][0] * _EVALUATOR_MARGIN)
        ):
            return Slowest(stage=stage, evaluator_uuid=work[0][1], spent_ms=_ms(work[0][0]))
    return Slowest(stage=stage, evaluator_uuid=None, spent_ms=_ms(spent[stage]))
