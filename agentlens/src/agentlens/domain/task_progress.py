"""Live evaluation progress tracking, throughput windowing, and stage/evaluator timings."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, get_args

PROGRESS_SCHEMA_VERSION = 1
DEFAULT_PROGRESS_UPDATE_INTERVAL_SEC = 2.0
DEFAULT_THROUGHPUT_WINDOW_SEC = 30.0

ProgressPhase = Literal[
    "initializing",
    "selecting_traces",
    "pre_evaluating",
    "hydrating_traces",
    "evaluating",
    "completed",
    "failed",
]
StageName = Literal[
    "trace_retrieval",
    "pre_evaluation",
    "trace_projection",
    "evaluator_execution",
    "record_persistence",
]
CheckOutcome = Literal["evaluated", "skipped", "failed"]

STAGE_ORDER: tuple[StageName, ...] = get_args(StageName)


def _elapsed_ms(now_mono: float, started_mono: float) -> float:
    return max(0.0, (now_mono - started_mono) * 1000.0)


def _share(part: float, total: float) -> float:
    return round((part / total) * 100.0, 1) if total > 0 else 0.0


@dataclass
class _StageAcc:
    wall_ms: float = 0.0
    cumulative_ms: float = 0.0
    count: int = 0
    max_ms: float = 0.0
    active_started_mono: float | None = None

    def add(self, elapsed_ms: float, work_ms: float, count: int) -> None:
        self.active_started_mono = None
        self.wall_ms += elapsed_ms
        self.cumulative_ms += work_ms
        self.count += count
        self.max_ms = max(self.max_ms, elapsed_ms)


@dataclass
class _EvaluatorAcc:
    diagnoser_uuid: str
    name: str
    mode: Literal["rule", "llm"]
    model_name: str | None = None
    completed: int = 0
    skipped: int = 0
    failed: int = 0
    timed_count: int = 0
    cumulative_ms: float = 0.0
    max_ms: float = 0.0
    active_starts: dict[int, float] = field(default_factory=dict)

    def add_timing(self, elapsed_ms: float) -> None:
        self.timed_count += 1
        self.cumulative_ms += elapsed_ms
        self.max_ms = max(self.max_ms, elapsed_ms)


def _local_now() -> datetime:
    return datetime.now().astimezone()


class TaskProgressTracker:
    """In-memory live progress and timing accumulator for a single Task attempt."""

    def __init__(
        self,
        *,
        attempt: int,
        min_persist_interval_sec: float = DEFAULT_PROGRESS_UPDATE_INTERVAL_SEC,
        throughput_window_sec: float = DEFAULT_THROUGHPUT_WINDOW_SEC,
        mono_clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = _local_now,
    ) -> None:
        self.attempt = attempt
        self._min_persist_interval_sec = min_persist_interval_sec
        self._throughput_window_sec = throughput_window_sec
        self._mono = mono_clock
        self._wall = wall_clock

        self._started_mono = self._mono()
        self._started_at = self._wall()
        self._last_persisted_mono: float | None = None
        self._sequence = 0
        self._phase: ProgressPhase = "initializing"

        self._samples_total: int | None = None
        self._samples_completed = 0
        self._samples_in_progress = 0
        self._samples_failed = 0
        self._checks: dict[CheckOutcome, int] = {"evaluated": 0, "skipped": 0, "failed": 0}
        self._checks_in_progress = 0

        self._stages = {name: _StageAcc() for name in STAGE_ORDER}
        self._evaluators: dict[str, _EvaluatorAcc] = {}
        self._next_token = 0
        self._throughput_samples: deque[tuple[float, int, int]] = deque(
            [(self._started_mono, 0, 0)]
        )

    @property
    def sequence(self) -> int:
        return self._sequence

    def register_evaluators(self, entries: list[dict[str, Any]]) -> None:
        self._evaluators.clear()
        for entry in entries:
            uuid = str(entry["diagnoser_uuid"])
            if uuid in self._evaluators:
                continue
            model = entry.get("model_name")
            self._evaluators[uuid] = _EvaluatorAcc(
                diagnoser_uuid=uuid,
                name=str(entry.get("name") or uuid),
                mode="llm" if entry.get("mode") == "llm" else "rule",
                model_name=(model.strip() or None) if isinstance(model, str) else None,
            )

    def set_phase(self, phase: ProgressPhase) -> None:
        self._phase = phase

    def set_sample_total(self, total: int) -> None:
        self._samples_total = max(0, int(total))

    def set_samples_in_progress(self, count: int) -> None:
        self._samples_in_progress = max(0, int(count))

    def record_sample_completed(self, *, failed: bool = False) -> None:
        self._samples_completed += 1
        self._samples_failed += int(failed)
        self._samples_in_progress = max(0, self._samples_in_progress - 1)
        self._record_throughput_point()

    def start_stage(self, stage: StageName) -> float:
        now = self._mono()
        self._stages[stage].active_started_mono = now
        return now

    def finish_stage(
        self,
        stage: StageName,
        started_mono: float,
        *,
        count: int = 1,
        cumulative_ms: float | None = None,
    ) -> float:
        elapsed_ms = _elapsed_ms(self._mono(), started_mono)
        work_ms = elapsed_ms if cumulative_ms is None else max(0.0, cumulative_ms)
        self._stages[stage].add(elapsed_ms, work_ms, max(0, int(count)))
        return elapsed_ms

    @contextmanager
    def stage(self, stage: StageName, *, count: int = 1) -> Iterator[None]:
        """Time a block; an exception leaves the stage active for `finish()` to flush."""
        started = self.start_stage(stage)
        yield
        self.finish_stage(stage, started, count=count)

    def start_evaluator_check(self, diagnoser_uuid: str) -> int:
        self._next_token += 1
        self._checks_in_progress += 1
        evaluator = self._evaluators.get(diagnoser_uuid)
        if evaluator is not None:
            evaluator.active_starts[self._next_token] = self._mono()
        return self._next_token

    def finish_evaluator_check(
        self,
        diagnoser_uuid: str,
        token: int,
        *,
        duration_ms: float,
        outcome: CheckOutcome,
    ) -> float:
        """Count a pooled check; `duration_ms` is measured on the worker thread."""
        self._checks_in_progress = max(0, self._checks_in_progress - 1)
        evaluator = self._count_check(diagnoser_uuid, outcome)
        measured_ms = max(0.0, float(duration_ms))
        if evaluator is not None:
            evaluator.active_starts.pop(token, None)
            evaluator.add_timing(measured_ms)
        self._record_throughput_point()
        return measured_ms

    def record_immediate_check(self, diagnoser_uuid: str, *, outcome: CheckOutcome) -> None:
        """Record a check decided without running the evaluator thread pool (e.g. pre-eval)."""
        self._count_check(diagnoser_uuid, outcome)
        self._record_throughput_point()

    def _count_check(self, diagnoser_uuid: str, outcome: CheckOutcome) -> _EvaluatorAcc | None:
        self._checks[outcome] += 1
        evaluator = self._evaluators.get(diagnoser_uuid)
        if evaluator is not None:
            evaluator.completed += 1
            evaluator.skipped += int(outcome == "skipped")
            evaluator.failed += int(outcome == "failed")
        return evaluator

    def _completed_checks(self) -> int:
        return sum(self._checks.values())

    def _record_throughput_point(self, now_mono: float | None = None) -> None:
        now = self._mono() if now_mono is None else now_mono
        self._throughput_samples.append((now, self._samples_completed, self._completed_checks()))
        self._prune_throughput(now)

    def _prune_throughput(self, now_mono: float) -> None:
        cutoff = now_mono - self._throughput_window_sec
        while len(self._throughput_samples) > 1 and self._throughput_samples[1][0] <= cutoff:
            self._throughput_samples.popleft()

    def _compute_throughput(self, now_mono: float) -> dict[str, float]:
        self._prune_throughput(now_mono)
        base_ts, base_samples, base_checks = self._throughput_samples[0]
        elapsed = now_mono - max(base_ts, now_mono - self._throughput_window_sec)
        samples_rate = checks_rate = 0.0
        if elapsed > 0:
            samples_rate = round(max(0, self._samples_completed - base_samples) / elapsed, 2)
            checks_rate = round(max(0, self._completed_checks() - base_checks) / elapsed, 2)
        return {
            "window_sec": round(self._throughput_window_sec, 1),
            "samples_per_sec": samples_rate,
            "checks_per_sec": checks_rate,
        }

    def snapshot_if_due(self, *, force: bool = False) -> dict[str, Any] | None:
        now_mono = self._mono()
        if (
            not force
            and self._last_persisted_mono is not None
            and (now_mono - self._last_persisted_mono) < self._min_persist_interval_sec
        ):
            return None
        return self._emit(now_mono)

    def finish(self, *, status: Literal["completed", "failed"]) -> dict[str, Any]:
        """Close in-flight checks and stages so the terminal snapshot accounts for all time."""
        self._phase = status
        self._samples_in_progress = 0
        self._checks_in_progress = 0
        now_mono = self._mono()
        flushed_eval_ms = 0.0
        for evaluator in self._evaluators.values():
            for started in evaluator.active_starts.values():
                elapsed_ms = _elapsed_ms(now_mono, started)
                evaluator.add_timing(elapsed_ms)
                flushed_eval_ms += elapsed_ms
            evaluator.active_starts.clear()
        for stage_name, acc in self._stages.items():
            if acc.active_started_mono is None:
                continue
            elapsed_ms = _elapsed_ms(now_mono, acc.active_started_mono)
            work_ms = flushed_eval_ms if stage_name == "evaluator_execution" else elapsed_ms
            acc.add(elapsed_ms, work_ms, 1)
        return self._emit(now_mono)

    def _emit(self, now_mono: float) -> dict[str, Any]:
        self._last_persisted_mono = now_mono
        self._sequence += 1
        return self._build_snapshot(now_mono, self._wall())

    def _evaluator_rows(self, now_mono: float) -> tuple[list[dict[str, Any]], float]:
        rows: list[dict[str, Any]] = []
        totals: list[float] = []
        for ev in self._evaluators.values():
            active = [_elapsed_ms(now_mono, started) for started in ev.active_starts.values()]
            total_ms = ev.cumulative_ms + sum(active)
            totals.append(total_ms)
            rows.append(
                {
                    "diagnoser_uuid": ev.diagnoser_uuid,
                    "name": ev.name,
                    "mode": ev.mode,
                    "model_name": ev.model_name,
                    "completed": ev.completed,
                    "skipped": ev.skipped,
                    "failed": ev.failed,
                    "in_progress": len(active),
                    "cumulative_ms": round(total_ms),
                    "avg_ms": round(ev.cumulative_ms / ev.timed_count, 1)
                    if ev.timed_count
                    else 0.0,
                    "max_ms": round(max([ev.max_ms, *active])),
                }
            )
        total_eval_ms = sum(totals)
        for row, total_ms in zip(rows, totals, strict=True):
            row["share_pct"] = _share(total_ms, total_eval_ms)
        return rows, total_eval_ms

    def _stage_rows(
        self, now_mono: float, total_eval_ms: float
    ) -> tuple[list[dict[str, Any]], float]:
        rows: list[dict[str, Any]] = []
        walls: list[float] = []
        total_work_ms = 0.0
        for stage_name, acc in self._stages.items():
            started = acc.active_started_mono
            in_flight_ms = _elapsed_ms(now_mono, started) if started is not None else 0.0
            wall_ms = acc.wall_ms + in_flight_ms
            if stage_name == "evaluator_execution":
                work_ms = total_eval_ms
            else:
                work_ms = acc.cumulative_ms + in_flight_ms
            walls.append(wall_ms)
            total_work_ms += work_ms
            rows.append(
                {
                    "stage": stage_name,
                    "wall_ms": round(wall_ms),
                    "cumulative_ms": round(work_ms),
                    "count": acc.count,
                    "avg_ms": round(acc.cumulative_ms / acc.count, 1) if acc.count else 0.0,
                    "max_ms": round(max(acc.max_ms, in_flight_ms)),
                    "active": started is not None,
                }
            )
        total_wall_ms = sum(walls)
        for row, wall_ms in zip(rows, walls, strict=True):
            row["share_pct"] = _share(wall_ms, total_wall_ms)
        return rows, total_work_ms

    def _build_snapshot(self, now_mono: float, now_wall: datetime) -> dict[str, Any]:
        wall_elapsed_ms = max(0, round((now_mono - self._started_mono) * 1000.0))
        evaluators, total_eval_ms = self._evaluator_rows(now_mono)
        stages, total_work_ms = self._stage_rows(now_mono, total_eval_ms)
        cumulative_work_ms = round(total_work_ms)
        samples_total = self._samples_total
        return {
            "schema_version": PROGRESS_SCHEMA_VERSION,
            "attempt": self.attempt,
            "sequence": self._sequence,
            "phase": self._phase,
            "started_at": self._started_at.isoformat(),
            "updated_at": now_wall.isoformat(),
            "samples": {
                "total": samples_total,
                "completed": self._samples_completed,
                "in_progress": self._samples_in_progress,
                "failed": self._samples_failed,
            },
            "checks": {
                "total": None if samples_total is None else samples_total * len(self._evaluators),
                "completed": self._completed_checks(),
                **self._checks,
                "in_progress": self._checks_in_progress,
            },
            "timing": {
                "wall_elapsed_ms": wall_elapsed_ms,
                "cumulative_work_ms": cumulative_work_ms,
                "parallelism_ratio": (
                    round(cumulative_work_ms / wall_elapsed_ms, 2) if wall_elapsed_ms > 0 else 0.0
                ),
            },
            "throughput": self._compute_throughput(now_mono),
            "stages": stages,
            "evaluators": evaluators,
            "bottleneck": _identify_bottleneck(stages, evaluators),
        }


def _identify_bottleneck(
    stages: list[dict[str, Any]],
    evaluators: list[dict[str, Any]],
) -> dict[str, Any] | None:
    timed_stages = [s for s in stages if s["wall_ms"] > 0]
    if not timed_stages:
        return None
    stage = max(timed_stages, key=lambda s: (s["wall_ms"], s["cumulative_ms"]))
    dominant = {
        "kind": "stage",
        "stage": stage["stage"],
        "diagnoser_uuid": None,
        "label": stage["stage"],
        "mode": None,
        "model_name": None,
        "elapsed_ms": stage["wall_ms"],
        "share_pct": stage["share_pct"],
        "stage_share_pct": stage["share_pct"],
    }
    timed_evaluators = [e for e in evaluators if e["cumulative_ms"] > 0]
    if stage["stage"] != "evaluator_execution" or not timed_evaluators:
        return dominant
    ev = max(timed_evaluators, key=lambda e: (e["cumulative_ms"], e["max_ms"]))
    return {
        **dominant,
        "kind": "evaluator",
        "diagnoser_uuid": ev["diagnoser_uuid"],
        "label": ev["name"],
        "mode": ev["mode"],
        "model_name": ev["model_name"],
        "elapsed_ms": ev["cumulative_ms"],
        "share_pct": ev["share_pct"],
    }
