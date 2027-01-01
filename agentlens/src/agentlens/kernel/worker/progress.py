"""One coalesced observation per interval, including time spent in blocked calls."""

from collections import defaultdict, deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import copy_context
from datetime import datetime
from threading import Event, Lock, Thread
from time import monotonic

from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.enums import DiagnoserMode
from agentlens.domain.task_progress import EvaluatorTiming, ProgressStage, TaskProgress
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger

PUBLISH_INTERVAL_SECONDS = 2
RECENT_SECONDS = 30


class AttemptProgress:
    def __init__(self) -> None:
        self._lock = Lock()
        self._stop = Event()
        self._started = self._stage_started = monotonic()
        self._stage: ProgressStage = "preparing"
        self._stages: dict[ProgressStage, float] = defaultdict(float)
        self._modes: dict[str, DiagnoserMode] = {}
        self._active: dict[str, list[float]] = defaultdict(list)
        self._work: dict[str, float] = defaultdict(float)
        self._total: int | None = None
        self._total_checks: int | None = None
        self._samples = self._checks = 0
        self._sequence = 0
        # Aggregate completions per second, even for very fast pre-evaluation.
        self._recent: deque[tuple[int, int, int]] = deque(maxlen=RECENT_SECONDS)

    def stage(self, stage: ProgressStage) -> None:
        with self._lock:
            now = monotonic()
            self._stages[self._stage] += now - self._stage_started
            self._stage = stage
            self._stage_started = now

    def selected(self, total: int, diagnosers: Sequence[Diagnoser]) -> None:
        with self._lock:
            self._total = total
            self._total_checks = total * len(diagnosers)
            self._modes = {d.uuid: d.mode for d in diagnosers}

    def _advance(self, samples: int, checks: int, now: float) -> None:
        self._samples += samples
        self._checks += checks
        second = int(now - self._started)
        if self._recent and self._recent[-1][0] == second:
            _, previous_samples, previous_checks = self._recent.pop()
            samples += previous_samples
            checks += previous_checks
        self._recent.append((second, samples, checks))

    def advance(self, *, samples: int = 0, checks: int = 0) -> None:
        with self._lock:
            self._advance(samples, checks, monotonic())

    @contextmanager
    def evaluating(self, uuid: str) -> Iterator[None]:
        # Preserve each invocation, even if a legacy Job repeats the same binding.
        with self._lock:
            started = monotonic()
            self._active[uuid].append(started)
        try:
            yield
        finally:
            with self._lock:
                now = monotonic()
                self._active[uuid].remove(started)
                self._work[uuid] += now - started
                self._advance(0, 1, now)

    def snapshot(self, attempt: int) -> TaskProgress:
        with self._lock:
            now = monotonic()
            elapsed = now - self._started
            window = min(RECENT_SECONDS, max(elapsed, 0.001))
            recent_samples = recent_checks = 0
            for second, samples, checks in self._recent:
                if second > int(elapsed) - RECENT_SECONDS:
                    recent_samples += samples
                    recent_checks += checks
            stages = self._stages.copy()
            stages[self._stage] += now - self._stage_started
            timings = []
            for uuid, mode in self._modes.items():
                active = [now - started for started in self._active[uuid]]
                timings.append(
                    EvaluatorTiming(
                        diagnoser_uuid=uuid,
                        mode=mode,
                        work_ms=round((self._work[uuid] + sum(active)) * 1000),
                        active_ms=round(max(active) * 1000) if active else None,
                    )
                )
            self._sequence += 1
            return TaskProgress(
                attempt=attempt,
                sequence=self._sequence,
                updated_at=datetime.now().astimezone(),
                completed_samples=self._samples,
                total_samples=self._total,
                completed_checks=self._checks,
                total_checks=self._total_checks,
                recent_window_ms=round(window * 1000),
                samples_per_second=round(recent_samples / window, 3),
                checks_per_second=round(recent_checks / window, 3),
                elapsed_ms=round(elapsed * 1000),
                stage=self._stage,
                stage_ms={name: round(seconds * 1000) for name, seconds in stages.items()},
                cumulative_work_ms=sum(t.work_ms for t in timings),
                evaluators=timings,
            )

    def start(self, session_factory, task_uuid: str, worker: str, attempt: int) -> None:
        if session_factory is None:
            return

        log = get_logger("runner")

        def publish() -> None:
            while not self._stop.wait(PUBLISH_INTERVAL_SECONDS):
                try:
                    observation = self.snapshot(attempt)
                    with session_factory() as session:
                        if not TaskTable(session).write_progress(task_uuid, worker, observation):
                            return
                except Exception as exc:
                    # Keep failures outside the Runner transaction and retry on the next tick.
                    log.warning(
                        "runner.progress_unavailable", task_uuid=task_uuid, error=type(exc).__name__
                    )

        try:
            # Carry the native Trace writer authority into the independent session.
            Thread(
                target=copy_context().run, args=(publish,), daemon=True, name="task-progress"
            ).start()
        except RuntimeError as exc:
            log.warning(
                "runner.progress_unavailable", task_uuid=task_uuid, error=type(exc).__name__
            )

    def stop(self) -> None:
        # A blocked observer must not hold up finalization. The SQL fence rejects late writes.
        self._stop.set()
