"""One replaceable, best-effort observation per running attempt."""

import time
from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Event, Lock, Thread

from agentlens.domain.task_progress import (
    MAX_TIMINGS,
    WINDOW_SECONDS,
    AttemptProgress,
    EvaluatorTiming,
    Stage,
)
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger

REPORT_SECONDS = 2
_log = get_logger("task_progress")


@dataclass
class _Timing:
    name: str
    mode: str
    work: float = 0
    started: float | None = None


class Progress:
    """Timers cover blocked calls too. Never hold the lock across work or I/O."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._start = self._entered = clock()
        self._lock = Lock()
        self._stage: Stage = "prepare"
        self._times = defaultdict(float)
        self._timings: dict[str, _Timing] = {}
        self._recent: deque[tuple[int, int]] = deque(maxlen=WINDOW_SECONDS)
        self._samples = self._checks = self._skipped = 0
        self._total = self._possible = None
        self._stop = Event()
        self._thread = None

    def stage(self, stage: Stage):
        with self._lock:
            now = self._clock()
            self._times[self._stage] += now - self._entered
            self._stage, self._entered = stage, now

    def selected(self, samples: int, evaluators: int):
        with self._lock:
            self._total, self._possible = samples, samples * evaluators

    def check_done(self, *, skipped=False):
        with self._lock:
            if skipped:
                self._skipped += 1
            else:
                self._checks += 1

    def sample_done(self):
        with self._lock:
            self._samples += 1
            second = int(self._clock() - self._start)
            count = self._recent.pop()[1] if self._recent and self._recent[-1][0] == second else 0
            self._recent.append((second, count + 1))

    def measure(self, diagnoser, execute, *args):
        # Time execution in the pool, not queue time or time waiting on other futures.
        with self._lock:
            timing = self._timings.setdefault(
                diagnoser.uuid, _Timing(diagnoser.name[:128], diagnoser.mode.value)
            )
            started = timing.started = self._clock()
        try:
            return execute(*args)
        finally:
            with self._lock:
                timing.work += self._clock() - started
                if timing.started == started:
                    timing.started = None

    def snapshot(self, attempt: int, sequence: int) -> AttemptProgress:
        with self._lock:
            now = self._clock()
            elapsed = now - self._start
            recent = sum(n for sec, n in self._recent if sec > int(elapsed) - WINDOW_SECONDS)
            times = dict(self._times)
            times[self._stage] = times.get(self._stage, 0) + now - self._entered
            rows = []
            for uuid, timing in self._timings.items():
                active = now - timing.started if timing.started is not None else None
                rows.append(
                    EvaluatorTiming(
                        uuid=uuid,
                        name=timing.name,
                        mode=timing.mode,
                        work_ms=round((timing.work + (active or 0)) * 1000),
                        active_ms=None if active is None else round(active * 1000),
                    )
                )
            rows.sort(key=lambda r: (r.active_ms is None, -(r.active_ms or 0), -r.work_ms, r.uuid))
            return AttemptProgress(
                attempt=attempt,
                sequence=sequence,
                updated_at_ms=time.time_ns() // 1_000_000,
                elapsed_ms=round(elapsed * 1000),
                stage=self._stage,
                stage_ms={key: round(value * 1000) for key, value in times.items()},
                samples_done=self._samples,
                samples_total=self._total,
                recent_samples_per_second=round(recent / max(1, min(elapsed, WINDOW_SECONDS)), 3),
                checks_done=self._checks,
                checks_skipped=self._skipped,
                checks_total=self._possible,
                evaluator_work_ms=sum(r.work_ms for r in rows),
                evaluators=rows[:MAX_TIMINGS],
            )

    def start(self, session_factory, uuid: str, worker: str, attempt: int):
        if session_factory is None:
            return

        def report():
            sequence = 0
            failed = False
            while not self._stop.wait(REPORT_SECONDS):
                sequence += 1
                try:
                    observation = self.snapshot(attempt, sequence)
                    with session_factory() as session:
                        if not TaskTable(session).publish_progress(uuid, worker, observation):
                            return
                    failed = False
                except Exception as exc:  # noqa: BLE001 - never fail or retry an evaluation
                    if not failed:
                        _log.warning(
                            "progress.unavailable", task_uuid=uuid, error=type(exc).__name__
                        )
                    failed = True

        try:
            thread = Thread(target=report, daemon=True, name="task-progress")
            thread.start()
            self._thread = thread
        except RuntimeError:
            _log.warning("progress.unavailable", task_uuid=uuid)

    def close(self):
        self._stop.set()
        if self._thread is not None:
            # A delayed DB write is fenced even if it finishes after the Worker exits.
            self._thread.join(timeout=0.1)
