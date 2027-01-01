"""Per-attempt live progress tracker: rate-limited single writer, fail-open, non-scoring."""

import functools
import itertools
import threading
import time
from collections import deque
from contextvars import copy_context
from datetime import datetime

from agentlens.domain.live_progress import (
    MAX_EVALUATORS,
    MAX_PAYLOAD_BYTES,
    SCHEMA_VERSION,
    STAGES,
    diagnose_bottleneck,
    encoded_size,
)
from agentlens.logging import get_logger

THROUGHPUT_WINDOW_SEC = 30
_MIN_STALE_AFTER_MS = 15_000
_CHECK_OUTCOMES = ("evaluated", "pre_evaluated", "skipped", "failed")


class NullProgress:
    def enter(self, stage):
        pass

    def set_samples(self, *, scanned=None, total=None):
        pass

    def set_evaluators(self, diagnosers):
        pass

    def add_hydrated(self, n):
        pass

    def record_check(self, diagnoser_uuid, outcome):
        pass

    def sample_done(self):
        pass

    def timed(self, diagnoser_uuid, fn, *args):
        return functools.partial(fn, *args)

    def final_snapshot(self):
        return None

    def close(self):
        pass


def _fail_open(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self._log.warning(
                "runner.progress_hook_failed",
                task_uuid=self._task_uuid,
                attempt=self._attempt,
                hook=method.__name__,
                error_type=type(exc).__name__,
            )
            return None

    return wrapper


def _rounded_partition(values: list[float]) -> list[int]:
    """Round each part so the parts still sum to the rounded total."""
    out, cumulative, emitted = [], 0.0, 0
    for value in values:
        cumulative += value
        out.append(round(cumulative) - emitted)
        emitted += out[-1]
    return out


class _Evaluator:
    def __init__(self, diagnoser):
        self.uuid = str(diagnoser.uuid)
        self.name = str(diagnoser.name)[:128]
        self.mode = str(getattr(diagnoser.mode, "value", diagnoser.mode))
        self.counts = dict.fromkeys(_CHECK_OUTCOMES, 0)
        self.in_flight: dict[int, float] = {}
        self.calls = 0
        self.work_ms = 0.0
        self.max_ms = 0.0
        self.critical_count = 0
        self.critical_ms = 0.0


class TaskProgressTracker:
    def __init__(
        self,
        *,
        store,
        task_uuid: str,
        worker: str,
        attempt: int,
        flush_interval_sec: float = 1.0,
        heartbeat_sec: float = 5.0,
        clock=time.monotonic,
        wall_clock=datetime.now,
        start_thread: bool = True,
    ) -> None:
        self._store = store
        self._task_uuid = task_uuid
        self._worker = worker
        self._attempt = attempt
        self._flush_interval = flush_interval_sec
        self._heartbeat = heartbeat_sec
        self._stale_after_ms = max(round(3 * heartbeat_sec * 1000), _MIN_STALE_AFTER_MS)
        self._clock = clock
        self._wall_clock = wall_clock
        self._log = get_logger("runner")
        self._lock = threading.Lock()
        self._tokens = itertools.count()

        self._start = clock()
        self._started_at = wall_clock()
        self._stage = "prepare"
        self._segment_start = self._start
        self._stages = dict.fromkeys(STAGES, 0.0)
        self._samples = {"scanned": None, "total": None, "hydrated": 0, "completed": 0}
        self._checks = dict.fromkeys(_CHECK_OUTCOMES, 0)
        self._evaluators: dict[str, _Evaluator] = {}
        self._diagnoser_count = 0
        self._queued: dict[int, float] = {}
        self._evaluation_work_ms = 0.0
        self._queue_wait_ms = 0.0
        self._sample_works: dict[str, float] = {}
        self._sample_eval_mark = 0.0
        self._buckets: deque[list] = deque()

        self._seq = 0
        self._dirty = True
        self._last_flush: float | None = None
        self._stop = threading.Event()
        self._thread = None
        if start_thread:
            self._start_writer()

    @_fail_open
    def _start_writer(self) -> None:
        thread = threading.Thread(
            target=copy_context().run,
            args=(self._loop,),
            name=f"progress-{self._task_uuid}",
            daemon=True,
        )
        thread.start()
        self._thread = thread

    # runner thread
    @_fail_open
    def enter(self, stage: str) -> None:
        if stage not in self._stages:
            raise ValueError(f"unknown progress stage {stage!r}")
        with self._lock:
            now = self._clock()
            self._stages[self._stage] += (now - self._segment_start) * 1000
            self._stage, self._segment_start = stage, now
            self._dirty = True

    @_fail_open
    def set_samples(self, *, scanned: int | None = None, total: int | None = None) -> None:
        with self._lock:
            if scanned is not None:
                self._samples["scanned"] = scanned
            if total is not None:
                self._samples["total"] = total
            self._dirty = True

    @_fail_open
    def set_evaluators(self, diagnosers) -> None:
        with self._lock:
            diagnosers = list(diagnosers)
            self._diagnoser_count = len(diagnosers)
            self._evaluators = {str(d.uuid): _Evaluator(d) for d in diagnosers}
            self._dirty = True

    @_fail_open
    def add_hydrated(self, n: int) -> None:
        with self._lock:
            self._samples["hydrated"] += n
            self._dirty = True

    @_fail_open
    def record_check(self, diagnoser_uuid: str, outcome: str) -> None:
        if outcome not in self._checks:
            raise ValueError(f"unknown check outcome {outcome!r}")
        with self._lock:
            self._checks[outcome] += 1
            evaluator = self._evaluators.get(diagnoser_uuid)
            if evaluator is not None:
                evaluator.counts[outcome] += 1
            self._count_completion(checks=1)
            self._dirty = True

    @_fail_open
    def sample_done(self) -> None:
        with self._lock:
            now = self._clock()
            evaluation_ms = self._stage_ms("evaluation", now)
            sample_eval_ms = evaluation_ms - self._sample_eval_mark
            self._sample_eval_mark = evaluation_ms
            if self._sample_works:
                uuid = max(self._sample_works, key=self._sample_works.__getitem__)
                evaluator = self._evaluators.get(uuid)
                if evaluator is not None:
                    evaluator.critical_count += 1
                    evaluator.critical_ms += min(self._sample_works[uuid], sample_eval_ms)
                self._sample_works = {}
            self._samples["completed"] += 1
            self._count_completion(samples=1)
            self._dirty = True

    # diagnosis-pool threads
    def timed(self, diagnoser_uuid: str, fn, *args):
        submitted = self._clock()
        token = next(self._tokens)
        with self._lock:
            self._queued[token] = submitted

        def run():
            started = self._clock()
            self._call_started(diagnoser_uuid, token, submitted, started)
            try:
                return fn(*args)
            finally:
                self._call_finished(diagnoser_uuid, token, started, self._clock())

        return run

    @_fail_open
    def _call_started(self, uuid, token, submitted, started) -> None:
        with self._lock:
            del self._queued[token]
            self._queue_wait_ms += (started - submitted) * 1000
            evaluator = self._evaluators.get(uuid)
            if evaluator is not None:
                evaluator.in_flight[token] = started
            self._dirty = True

    @_fail_open
    def _call_finished(self, uuid, token, started, ended) -> None:
        work_ms = (ended - started) * 1000
        with self._lock:
            self._evaluation_work_ms += work_ms
            self._sample_works[uuid] = max(self._sample_works.get(uuid, 0.0), work_ms)
            evaluator = self._evaluators.get(uuid)
            if evaluator is not None:
                evaluator.in_flight.pop(token, None)
                evaluator.calls += 1
                evaluator.work_ms += work_ms
                evaluator.max_ms = max(evaluator.max_ms, work_ms)
            self._dirty = True

    # lifecycle
    def _loop(self) -> None:
        while not self._stop.wait(self._flush_interval):
            self.flush_if_due()

    @_fail_open
    def flush_if_due(self) -> None:
        with self._lock:
            if self._stop.is_set():
                return
            now = self._clock()
            if self._last_flush is not None:
                since = now - self._last_flush
                if not (
                    (self._dirty and since >= self._flush_interval) or since >= self._heartbeat
                ):
                    return
            payload = self._snapshot(now, is_final=False)
            self._dirty = False
            self._last_flush = now
        error_type = None
        try:
            result = self._store.write(self._task_uuid, self._worker, self._attempt, payload)
        except Exception as exc:  # noqa: BLE001
            result, error_type = None, type(exc).__name__
        with self._lock:
            if result is True:
                self._seq = payload["seq"]
            elif result is False:
                self._stop.set()
            else:
                self._dirty = True
        if result is False:
            self._log.info(
                "runner.progress_fenced_out", task_uuid=self._task_uuid, attempt=self._attempt
            )
        elif result is not True:
            self._log.warning(
                "runner.progress_write_failed",
                task_uuid=self._task_uuid,
                attempt=self._attempt,
                error_type=error_type,
            )

    @_fail_open
    def final_snapshot(self) -> dict | None:
        self.enter("finalizing")
        self.close()
        with self._lock:
            return self._snapshot(self._clock(), is_final=True)

    def close(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    # helpers; callers hold the lock
    def _stage_ms(self, stage: str, now: float) -> float:
        active = (now - self._segment_start) * 1000 if stage == self._stage else 0.0
        return self._stages[stage] + active

    def _count_completion(self, *, samples: int = 0, checks: int = 0) -> None:
        now = self._clock()
        second = int(now)
        if self._buckets and self._buckets[-1][0] == second:
            self._buckets[-1][1] += samples
            self._buckets[-1][2] += checks
        else:
            self._buckets.append([second, samples, checks])
        self._prune_buckets(now)

    def _prune_buckets(self, now: float) -> None:
        while self._buckets and self._buckets[0][0] <= now - THROUGHPUT_WINDOW_SEC:
            self._buckets.popleft()

    def _throughput(self, now: float) -> dict:
        rates = {"samples_per_min": None, "checks_per_min": None}
        if self._samples["completed"] or any(self._checks.values()):
            self._prune_buckets(now)
            span = max(1.0, min(THROUGHPUT_WINDOW_SEC, now - self._start))
            rates = {
                "samples_per_min": round(sum(b[1] for b in self._buckets) * 60 / span, 1),
                "checks_per_min": round(sum(b[2] for b in self._buckets) * 60 / span, 1),
            }
        return {"window_sec": THROUGHPUT_WINDOW_SEC, **rates}

    def _snapshot(self, now: float, *, is_final: bool) -> dict:
        stage_values = _rounded_partition([self._stage_ms(stage, now) for stage in STAGES])
        stages_ms = dict(zip(STAGES, stage_values, strict=True))
        wall_ms = sum(stage_values)
        evaluators = []
        evaluation_work_ms = self._evaluation_work_ms
        longest_ms = 0
        leader = None
        for e in self._evaluators.values():
            active = [(now - start) * 1000 for start in e.in_flight.values()]
            active_ms = sum(active)
            evaluation_work_ms += active_ms
            row = {
                "diagnoser_uuid": e.uuid,
                "name": e.name,
                "mode": e.mode,
                "completed": sum(e.counts.values()),
                **e.counts,
                "in_flight": len(e.in_flight),
                "in_flight_max_ms": round(max(active, default=0)),
                "work_ms": round(e.work_ms + active_ms),
                "avg_ms": round(e.work_ms / e.calls, 1) if e.calls else None,
                "max_ms": round(e.max_ms),
                "critical_count": e.critical_count,
                "critical_ms": round(e.critical_ms),
            }
            evaluators.append(row)
            work_ms = max(self._sample_works.get(e.uuid, 0), row["in_flight_max_ms"])
            if work_ms > longest_ms:
                longest_ms, leader = work_ms, row
            elif work_ms == longest_ms:
                leader = None
        # Credit the unfinished sample only in this view. sample_done commits it once.
        if leader is not None:
            leader["critical_ms"] += round(longest_ms)
        evaluators.sort(key=lambda e: (-e["work_ms"], e["diagnoser_uuid"]))
        total = self._samples["total"]
        evaluation_work_ms = round(evaluation_work_ms)
        queue_ms = self._queue_wait_ms + sum((now - t) * 1000 for t in self._queued.values())
        payload = {
            "schema_version": SCHEMA_VERSION,
            "attempt": self._attempt,
            "seq": self._seq + 1,
            "is_final": is_final,
            "started_at": self._started_at.isoformat(timespec="seconds"),
            "updated_at": self._wall_clock().isoformat(timespec="seconds"),
            "stale_after_ms": self._stale_after_ms,
            "active_stage": self._stage,
            "active_stage_elapsed_ms": round((now - self._segment_start) * 1000),
            "samples": dict(self._samples),
            "checks": {
                "diagnosers": self._diagnoser_count,
                "planned": None if total is None else total * self._diagnoser_count,
                "completed": sum(self._checks.values()),
                **self._checks,
                "in_flight": sum(e["in_flight"] for e in evaluators),
            },
            "throughput": self._throughput(now),
            "timings": {
                "wall_ms": wall_ms,
                "stages_ms": stages_ms,
                "evaluation_work_ms": evaluation_work_ms,
                "queue_wait_ms": round(queue_ms),
                "parallelism": round(evaluation_work_ms / max(stages_ms["evaluation"], 1), 2),
            },
            "evaluators": evaluators[:MAX_EVALUATORS],
            "evaluators_truncated": len(evaluators) > MAX_EVALUATORS,
            "bottleneck": diagnose_bottleneck(stages_ms, evaluators, wall_ms),
        }
        size = encoded_size(payload)
        while size > MAX_PAYLOAD_BYTES and payload["evaluators"]:
            size -= encoded_size(payload["evaluators"].pop()) + 1
            payload["evaluators_truncated"] = True
        return payload
