"""Thread-safe, rate-limited live evaluation progress and slow-stage attribution."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PROGRESS_SCHEMA_VERSION = 1
DEFAULT_MIN_UPDATE_INTERVAL_SEC = 2.0
DEFAULT_THROUGHPUT_WINDOW_SEC = 30.0
_STAGES = ("retrieval", "pre_evaluate", "projection", "evaluate")


@dataclass
class _EvaluatorTiming:
    name: str
    completed_checks: int = 0
    cumulative_ms: float = 0.0
    in_flight: int = 0
    oldest_active_start: float | None = None


class TaskProgressTracker:
    """Tracks live samples, checks, wall vs cumulative parallel stage work, and bottlenecks.

    Live progress is strictly separate from terminal ``TaskStats`` and never affects quality
    scoring.
    """

    def __init__(
        self,
        *,
        task_uuid: str,
        worker_uuid: str,
        attempt: int,
        total_samples: int = 0,
        total_checks: int = 0,
        min_interval_sec: float = DEFAULT_MIN_UPDATE_INTERVAL_SEC,
        throughput_window_sec: float = DEFAULT_THROUGHPUT_WINDOW_SEC,
        clock: Callable[[], float] = time.monotonic,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.task_uuid = task_uuid
        self.worker_uuid = worker_uuid
        self.attempt = int(attempt)
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.throughput_window_sec = max(0.1, float(throughput_window_sec))
        self._clock = clock
        self._now_fn = now_fn
        self._lock = threading.Lock()
        self._started_at = clock()
        self._last_emit_at: float | None = None
        self._sequence = 0
        self._total_samples = max(0, int(total_samples))
        self._completed_samples = 0
        self._total_checks = max(0, int(total_checks))
        self._completed_checks = 0
        self._sample_times: deque[float] = deque()
        self._stage_ms: dict[str, float] = dict.fromkeys(_STAGES, 0.0)
        self._active_stage: str | None = None
        self._active_stage_started: float | None = None
        self._active_stage_count: dict[str, int] = dict.fromkeys(_STAGES, 0)
        self._evaluators: dict[str, _EvaluatorTiming] = {}

    def set_totals(self, *, total_samples: int, total_checks: int) -> None:
        with self._lock:
            self._total_samples = max(0, int(total_samples))
            self._total_checks = max(0, int(total_checks))

    def begin_stage(self, stage: str) -> float:
        now = self._clock()
        with self._lock:
            self._stage_ms.setdefault(stage, 0.0)
            self._active_stage_count[stage] = self._active_stage_count.get(stage, 0) + 1
            self._active_stage = stage
            self._active_stage_started = now
        return now

    def end_stage(self, stage: str, started_at: float) -> None:
        now = self._clock()
        elapsed_ms = max(0.0, (now - started_at) * 1000.0)
        with self._lock:
            self._stage_ms[stage] = self._stage_ms.get(stage, 0.0) + elapsed_ms
            remaining = max(0, self._active_stage_count.get(stage, 0) - 1)
            self._active_stage_count[stage] = remaining
            if self._active_stage == stage and remaining == 0:
                self._active_stage = None
                self._active_stage_started = None

    def begin_check(self, diagnoser_uuid: str, name: str) -> float:
        now = self._clock()
        with self._lock:
            entry = self._evaluators.get(diagnoser_uuid)
            if entry is None:
                entry = _EvaluatorTiming(name=name)
                self._evaluators[diagnoser_uuid] = entry
            entry.in_flight += 1
            if entry.oldest_active_start is None:
                entry.oldest_active_start = now
            self._active_stage_count["evaluate"] = self._active_stage_count.get("evaluate", 0) + 1
            self._active_stage = "evaluate"
            if self._active_stage_started is None:
                self._active_stage_started = now
        return now

    def end_check(self, diagnoser_uuid: str, started_at: float) -> None:
        now = self._clock()
        elapsed_ms = max(0.0, (now - started_at) * 1000.0)
        with self._lock:
            entry = self._evaluators.get(diagnoser_uuid)
            if entry is not None:
                entry.in_flight = max(0, entry.in_flight - 1)
                entry.cumulative_ms += elapsed_ms
                entry.completed_checks += 1
                entry.oldest_active_start = now if entry.in_flight > 0 else None
            self._stage_ms["evaluate"] = self._stage_ms.get("evaluate", 0.0) + elapsed_ms
            self._completed_checks += 1
            remaining = max(0, self._active_stage_count.get("evaluate", 0) - 1)
            self._active_stage_count["evaluate"] = remaining
            if self._active_stage == "evaluate" and remaining == 0:
                self._active_stage = None
                self._active_stage_started = None

    def record_skipped_check(self, diagnoser_uuid: str, name: str) -> None:
        with self._lock:
            entry = self._evaluators.get(diagnoser_uuid)
            if entry is None:
                entry = _EvaluatorTiming(name=name)
                self._evaluators[diagnoser_uuid] = entry
            entry.completed_checks += 1
            self._completed_checks += 1

    def complete_sample(self) -> None:
        now = self._clock()
        with self._lock:
            self._completed_samples += 1
            self._sample_times.append(now)
            cutoff = now - self.throughput_window_sec
            while self._sample_times and self._sample_times[0] < cutoff:
                self._sample_times.popleft()

    def should_emit(self, *, force: bool = False) -> bool:
        now = self._clock()
        with self._lock:
            if force or self._last_emit_at is None:
                return True
            return (now - self._last_emit_at) >= self.min_interval_sec

    def _compute_bottleneck_locked(self, now: float) -> dict[str, Any] | None:
        # Include active in-flight wait so blocked retrieval or slow judge shows up immediately.
        active_candidates: list[dict[str, Any]] = []
        for stage, count in self._active_stage_count.items():
            if count > 0 and stage != "evaluate":
                started = self._active_stage_started if self._active_stage == stage else now
                dur = max(0.0, (now - (started or now)) * 1000.0) + self._stage_ms.get(stage, 0.0)
                active_candidates.append(
                    {
                        "kind": "stage",
                        "id": stage,
                        "label": stage,
                        "duration_ms": round(dur),
                        "in_flight": count,
                    }
                )
        for uuid, entry in self._evaluators.items():
            if entry.in_flight > 0:
                inflight_ms = (
                    max(0.0, (now - entry.oldest_active_start) * 1000.0)
                    if entry.oldest_active_start is not None
                    else 0.0
                )
                active_candidates.append(
                    {
                        "kind": "evaluator",
                        "id": uuid,
                        "label": entry.name,
                        "duration_ms": round(entry.cumulative_ms + inflight_ms),
                        "in_flight": entry.in_flight,
                    }
                )
        if active_candidates:
            return max(active_candidates, key=lambda item: item["duration_ms"])

        stage_totals = dict(self._stage_ms)
        total_work = sum(stage_totals.values())
        if total_work <= 0:
            return None
        top_stage, top_stage_ms = max(stage_totals.items(), key=lambda pair: pair[1])
        if top_stage == "evaluate" and self._evaluators:
            top_uuid, top_entry = max(
                self._evaluators.items(), key=lambda pair: pair[1].cumulative_ms
            )
            if top_entry.cumulative_ms > 0:
                return {
                    "kind": "evaluator",
                    "id": top_uuid,
                    "label": top_entry.name,
                    "duration_ms": round(top_entry.cumulative_ms),
                    "in_flight": 0,
                }
        return {
            "kind": "stage",
            "id": top_stage,
            "label": top_stage,
            "duration_ms": round(top_stage_ms),
            "in_flight": 0,
        }

    def snapshot(self, *, force: bool = False) -> dict[str, Any] | None:
        now = self._clock()
        with self._lock:
            if not force and self._last_emit_at is not None:
                if (now - self._last_emit_at) < self.min_interval_sec:
                    return None
            self._last_emit_at = now
            self._sequence += 1
            cutoff = now - self.throughput_window_sec
            while self._sample_times and self._sample_times[0] < cutoff:
                self._sample_times.popleft()
            wall_ms = max(0.0, (now - self._started_at) * 1000.0)
            window_sec = max(0.001, min(self.throughput_window_sec, wall_ms / 1000.0))
            throughput = round(len(self._sample_times) / window_sec, 3) if wall_ms > 0 else 0.0
            stage_work = {k: round(v) for k, v in self._stage_ms.items()}
            if (
                self._active_stage is not None
                and self._active_stage != "evaluate"
                and self._active_stage_started is not None
            ):
                stage_work[self._active_stage] = round(
                    self._stage_ms.get(self._active_stage, 0.0)
                    + max(0.0, (now - self._active_stage_started) * 1000.0)
                )
            active_eval_ms = sum(
                max(0.0, (now - e.oldest_active_start) * 1000.0)
                for e in self._evaluators.values()
                if e.oldest_active_start is not None
            )
            if active_eval_ms > 0:
                stage_work["evaluate"] = round(self._stage_ms.get("evaluate", 0.0) + active_eval_ms)
            evaluators = {
                uuid: {
                    "name": entry.name,
                    "completed_checks": entry.completed_checks,
                    "cumulative_ms": round(
                        entry.cumulative_ms
                        + (
                            max(0.0, (now - entry.oldest_active_start) * 1000.0)
                            if entry.oldest_active_start is not None
                            else 0.0
                        )
                    ),
                    "in_flight": entry.in_flight,
                }
                for uuid, entry in self._evaluators.items()
            }
            return {
                "schema_version": PROGRESS_SCHEMA_VERSION,
                "worker_uuid": self.worker_uuid,
                "attempt": self.attempt,
                "sequence": self._sequence,
                "updated_at": self._now_fn().isoformat(),
                "samples": {
                    "completed": self._completed_samples,
                    "total": self._total_samples,
                },
                "checks": {
                    "completed": self._completed_checks,
                    "total": self._total_checks,
                },
                "wall_elapsed_ms": round(wall_ms),
                "cumulative_work_ms": sum(stage_work.values()),
                "throughput_samples_per_sec": throughput,
                "active_stage": self._active_stage,
                "stages": stage_work,
                "evaluators": evaluators,
                "bottleneck": self._compute_bottleneck_locked(now),
            }
