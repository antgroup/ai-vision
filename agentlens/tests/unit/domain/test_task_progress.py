from datetime import datetime, timedelta

import pytest

from agentlens.domain.enums import TaskStatus
from agentlens.domain.task_progress import PROGRESS_SCHEMA_VERSION, TaskProgressTracker
from agentlens.domain.task_progress_read import normalize_task_progress


class _FakeClock:
    def __init__(self, start_mono: float = 100.0, start_wall: datetime | None = None) -> None:
        self.mono = start_mono
        self.wall = start_wall or datetime(2026, 9, 1, 10, 0, 0)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


def test_samples_vs_checks_and_parallel_cumulative_vs_wall_time():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=2,
        min_persist_interval_sec=1.0,
        throughput_window_sec=30.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    tracker.register_evaluators(
        [
            {"diagnoser_uuid": "dg-rule", "name": "Tool Success", "mode": "rule"},
            {
                "diagnoser_uuid": "dg-llm-fast",
                "name": "Fast Judge",
                "mode": "llm",
                "model_name": "gpt-4o-mini",
            },
            {
                "diagnoser_uuid": "dg-llm-slow",
                "name": "Slow Judge",
                "mode": "llm",
                "model_name": "reasoning-xl",
            },
        ]
    )
    tracker.set_phase("selecting_traces")
    retrieval_t0 = tracker.start_stage("trace_retrieval")
    clock.advance(0.05)
    tracker.finish_stage("trace_retrieval", retrieval_t0, count=1)
    tracker.set_sample_total(10)

    # Simulate 1 trace evaluated by 3 concurrent evaluators in 200 ms wall time
    # while cumulative evaluator work is 10 + 190 + 200 = 400 ms.
    tracker.set_phase("evaluating")
    tracker.set_samples_in_progress(1)
    eval_t0 = tracker.start_stage("evaluator_execution")
    tok_rule = tracker.start_evaluator_check("dg-rule")
    tok_fast = tracker.start_evaluator_check("dg-llm-fast")
    tok_slow = tracker.start_evaluator_check("dg-llm-slow")

    clock.advance(0.20)
    work_ms = 0.0
    work_ms += tracker.finish_evaluator_check(
        "dg-rule", tok_rule, duration_ms=10.0, outcome="evaluated"
    )
    work_ms += tracker.finish_evaluator_check(
        "dg-llm-fast", tok_fast, duration_ms=190.0, outcome="skipped"
    )
    work_ms += tracker.finish_evaluator_check(
        "dg-llm-slow", tok_slow, duration_ms=200.0, outcome="failed"
    )
    tracker.finish_stage("evaluator_execution", eval_t0, count=3, cumulative_ms=work_ms)
    tracker.record_sample_completed(failed=False)

    snap = tracker.snapshot_if_due(force=True)
    assert snap is not None
    assert snap["attempt"] == 2
    assert snap["sequence"] == 1
    assert snap["samples"] == {"total": 10, "completed": 1, "in_progress": 0, "failed": 0}
    assert snap["checks"] == {
        "total": 30,
        "completed": 3,
        "evaluated": 1,
        "skipped": 1,
        "failed": 1,
        "in_progress": 0,
    }
    # Wall elapsed is 250 ms (50 ms retrieval + 200 ms eval), while cumulative work is 450 ms.
    assert snap["timing"]["wall_elapsed_ms"] == 250
    assert snap["timing"]["cumulative_work_ms"] == 450
    assert snap["timing"]["parallelism_ratio"] == 1.8

    stages = {stage["stage"]: stage for stage in snap["stages"]}
    assert stages["trace_retrieval"]["wall_ms"] == 50
    assert stages["trace_retrieval"]["cumulative_ms"] == 50
    assert stages["evaluator_execution"]["wall_ms"] == 200
    assert stages["evaluator_execution"]["cumulative_ms"] == 400
    assert stages["evaluator_execution"]["share_pct"] == 80.0

    assert snap["bottleneck"] == {
        "kind": "evaluator",
        "stage": "evaluator_execution",
        "diagnoser_uuid": "dg-llm-slow",
        "label": "Slow Judge",
        "mode": "llm",
        "model_name": "reasoning-xl",
        "elapsed_ms": 200,
        "share_pct": 50.0,
        "stage_share_pct": 80.0,
    }


def test_sliding_window_throughput_tracks_recent_rate_not_lifetime_average():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=1,
        min_persist_interval_sec=1.0,
        throughput_window_sec=10.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    tracker.register_evaluators([{"diagnoser_uuid": "dg-1", "name": "Rule", "mode": "rule"}])
    tracker.set_sample_total(100)

    # Burst: 20 samples completed in the first 2 seconds (10 samples/sec).
    clock.advance(2.0)
    for _ in range(20):
        tracker.record_immediate_check("dg-1", outcome="evaluated")
        tracker.record_sample_completed()
    fast_snap = tracker.snapshot_if_due(force=True)
    assert fast_snap is not None
    assert fast_snap["throughput"]["samples_per_sec"] == 10.0
    assert fast_snap["throughput"]["checks_per_sec"] == 10.0

    # Slowdown: over the next 20 seconds, only 2 samples complete (1 every 10s).
    clock.advance(10.0)
    tracker.record_immediate_check("dg-1", outcome="evaluated")
    tracker.record_sample_completed()
    clock.advance(10.0)
    tracker.record_immediate_check("dg-1", outcome="evaluated")
    tracker.record_sample_completed()

    slow_snap = tracker.snapshot_if_due(force=True)
    assert slow_snap is not None
    # Recent window (t=12..22) completed 1 sample over 10s -> 0.1 samples/sec.
    assert slow_snap["throughput"]["samples_per_sec"] == pytest.approx(0.1, abs=0.02)
    assert slow_snap["throughput"]["checks_per_sec"] == pytest.approx(0.1, abs=0.02)


def test_rate_limited_snapshot_bounds_persistence_frequency():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=1,
        min_persist_interval_sec=2.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    first = tracker.snapshot_if_due(force=False)
    assert first is not None
    assert first["sequence"] == 1

    # 100 rapid checks within 1.5s produce zero extra snapshots.
    emitted = []
    for _ in range(100):
        clock.advance(0.015)
        snap = tracker.snapshot_if_due(force=False)
        if snap is not None:
            emitted.append(snap)
    assert emitted == []

    # Crossing the 2.0s threshold emits sequence 2.
    clock.advance(0.6)
    second = tracker.snapshot_if_due(force=False)
    assert second is not None
    assert second["sequence"] == 2

    terminal = tracker.finish(status="completed")
    assert terminal["sequence"] == 3
    assert terminal["phase"] == "completed"


def test_normalize_task_progress_enforces_stale_flag_and_attempt_fencing():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=2,
        min_persist_interval_sec=1.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    raw = tracker.snapshot_if_due(force=True)
    assert raw is not None
    assert raw["schema_version"] == PROGRESS_SCHEMA_VERSION

    # Fresh update while running is not stale.
    fresh = normalize_task_progress(
        raw,
        task_status=TaskStatus.RUNNING,
        task_attempt=2,
        stale_after_sec=30.0,
        now=clock.wall + timedelta(seconds=10),
    )
    assert fresh is not None
    assert fresh["stale"] is False
    assert fresh["attempt"] == 2

    # Update older than threshold while running is flagged stale.
    stale = normalize_task_progress(
        raw,
        task_status=TaskStatus.RUNNING,
        task_attempt=2,
        stale_after_sec=30.0,
        now=clock.wall + timedelta(seconds=45),
    )
    assert stale is not None
    assert stale["stale"] is True

    # Terminal tasks are never flagged stale even if updated long ago.
    completed = normalize_task_progress(
        raw,
        task_status=TaskStatus.SUCCEEDED,
        task_attempt=2,
        stale_after_sec=30.0,
        now=clock.wall + timedelta(hours=2),
    )
    assert completed is not None
    assert completed["stale"] is False

    # Stale attempt progress (attempt 2 < task attempt 3) is rejected.
    assert (
        normalize_task_progress(
            raw,
            task_status=TaskStatus.RUNNING,
            task_attempt=3,
            stale_after_sec=30.0,
            now=clock.wall,
        )
        is None
    )

    # Pending and dispatched tasks never expose stale execution progress.
    for queued_status in (TaskStatus.PENDING, TaskStatus.DISPATCHED):
        assert (
            normalize_task_progress(
                raw,
                task_status=queued_status,
                task_attempt=2,
                stale_after_sec=30.0,
                now=clock.wall,
            )
            is None
        )

    # Corrupted / unsupported schema versions are rejected safely.
    assert (
        normalize_task_progress(
            {**raw, "schema_version": 99},
            task_status=TaskStatus.RUNNING,
            task_attempt=2,
        )
        is None
    )


def test_mid_trace_evaluator_cumulative_work_is_monotonic_when_fast_check_finishes_first():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=1,
        min_persist_interval_sec=0.1,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    tracker.register_evaluators(
        [
            {"diagnoser_uuid": "dg-fast", "name": "Fast Rule", "mode": "rule"},
            {"diagnoser_uuid": "dg-slow", "name": "Slow LLM", "mode": "llm", "model_name": "m1"},
        ]
    )
    tracker.set_sample_total(1)
    tracker.set_phase("evaluating")
    stage_t0 = tracker.start_stage("evaluator_execution")
    tok_fast = tracker.start_evaluator_check("dg-fast")
    tok_slow = tracker.start_evaluator_check("dg-slow")

    # Both checks in flight at t+100ms -> cumulative = 200ms.
    clock.advance(0.1)
    snap_both_inflight = tracker.snapshot_if_due(force=True)
    assert snap_both_inflight is not None
    stages_1 = {s["stage"]: s for s in snap_both_inflight["stages"]}
    assert stages_1["evaluator_execution"]["cumulative_ms"] == 200

    # Fast check completes at t+120ms while slow check stays in flight -> cumulative must NOT drop!
    clock.advance(0.02)
    tracker.finish_evaluator_check("dg-fast", tok_fast, duration_ms=120.0, outcome="evaluated")
    snap_mid = tracker.snapshot_if_due(force=True)
    assert snap_mid is not None
    stages_2 = {s["stage"]: s for s in snap_mid["stages"]}
    eval_sum_2 = sum(e["cumulative_ms"] for e in snap_mid["evaluators"])
    assert stages_2["evaluator_execution"]["cumulative_ms"] == eval_sum_2 == 240
    assert (
        stages_2["evaluator_execution"]["cumulative_ms"]
        >= stages_1["evaluator_execution"]["cumulative_ms"]
    )

    # Slow check completes at t+300ms -> cumulative reaches 120 + 300 = 420ms.
    clock.advance(0.18)
    tracker.finish_evaluator_check("dg-slow", tok_slow, duration_ms=300.0, outcome="evaluated")
    tracker.finish_stage("evaluator_execution", stage_t0, count=2, cumulative_ms=420.0)
    snap_done = tracker.snapshot_if_due(force=True)
    assert snap_done is not None
    stages_3 = {s["stage"]: s for s in snap_done["stages"]}
    assert stages_3["evaluator_execution"]["cumulative_ms"] == 420


def test_finish_flushes_in_flight_stage_and_evaluator_timings_on_failure():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=1,
        min_persist_interval_sec=1.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    tracker.register_evaluators(
        [
            {"diagnoser_uuid": "dg-llm", "name": "Stalled Judge", "mode": "llm", "model_name": "m"},
        ]
    )
    tracker.set_phase("evaluating")
    tracker.start_stage("evaluator_execution")
    tracker.start_evaluator_check("dg-llm")
    clock.advance(2.5)

    # Failure interrupts execution without finish_stage / finish_evaluator_check.
    failed = tracker.finish(status="failed")
    assert failed["phase"] == "failed"
    stages = {s["stage"]: s for s in failed["stages"]}
    assert stages["evaluator_execution"]["wall_ms"] == 2500
    assert stages["evaluator_execution"]["cumulative_ms"] == 2500
    assert stages["evaluator_execution"]["count"] == 1
    assert stages["evaluator_execution"]["active"] is False
    assert failed["evaluators"][0]["cumulative_ms"] == 2500
    assert failed["evaluators"][0]["max_ms"] == 2500
    assert failed["evaluators"][0]["in_progress"] == 0
    assert failed["bottleneck"]["kind"] == "evaluator"
    assert failed["bottleneck"]["diagnoser_uuid"] == "dg-llm"


def test_evaluator_completed_and_avg_ms_consistent_across_evaluated_skipped_and_failed():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=1,
        min_persist_interval_sec=1.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    tracker.register_evaluators(
        [{"diagnoser_uuid": "dg-1", "name": "Mixed Check", "mode": "llm", "model_name": "m"}]
    )
    tracker.set_sample_total(4)

    # 1 evaluated (100ms), 2 timed applicability skips (80ms, 90ms), 1 untimed pre-eval skip.
    t1 = tracker.start_evaluator_check("dg-1")
    tracker.finish_evaluator_check("dg-1", t1, duration_ms=100.0, outcome="evaluated")
    t2 = tracker.start_evaluator_check("dg-1")
    tracker.finish_evaluator_check("dg-1", t2, duration_ms=80.0, outcome="skipped")
    t3 = tracker.start_evaluator_check("dg-1")
    tracker.finish_evaluator_check("dg-1", t3, duration_ms=90.0, outcome="skipped")
    tracker.record_immediate_check("dg-1", outcome="skipped")

    snap = tracker.snapshot_if_due(force=True)
    assert snap is not None
    ev = snap["evaluators"][0]
    assert snap["checks"]["completed"] == 4
    assert ev["completed"] == 4
    assert ev["skipped"] == 3
    assert ev["failed"] == 0
    assert ev["cumulative_ms"] == 270
    assert ev["max_ms"] == 100
    # Timed average is (100 + 80 + 90) / 3 = 90.0 ms, strictly <= max_ms (100 ms).
    assert ev["avg_ms"] == 90.0
    assert ev["avg_ms"] <= ev["max_ms"]


def test_sliding_window_throughput_recovers_accurately_after_long_pause():
    clock = _FakeClock()
    tracker = TaskProgressTracker(
        attempt=1,
        min_persist_interval_sec=1.0,
        throughput_window_sec=30.0,
        mono_clock=lambda: clock.mono,
        wall_clock=lambda: clock.wall,
    )
    tracker.register_evaluators([{"diagnoser_uuid": "dg-1", "name": "Rule", "mode": "rule"}])
    tracker.set_sample_total(100)

    # Initial 5 samples at t=1s.
    clock.advance(1.0)
    for _ in range(5):
        tracker.record_immediate_check("dg-1", outcome="evaluated")
        tracker.record_sample_completed()

    # Long stall of 120s (> 30s window), then 15 samples completed over 5s.
    clock.advance(120.0)
    for _ in range(15):
        clock.advance(5.0 / 15.0)
        tracker.record_immediate_check("dg-1", outcome="evaluated")
        tracker.record_sample_completed()

    snap = tracker.snapshot_if_due(force=True)
    assert snap is not None
    # Clamped to the 30s window: 15 samples / 30s = 0.50 samples/s (not 15 / 125s = 0.12).
    assert snap["throughput"]["samples_per_sec"] == pytest.approx(0.5, abs=0.02)
    assert snap["throughput"]["checks_per_sec"] == pytest.approx(0.5, abs=0.02)


def test_default_wall_clock_persists_timezone_aware_iso_timestamps():
    tracker = TaskProgressTracker(attempt=1)
    snap = tracker.snapshot_if_due(force=True)
    assert snap is not None
    parsed_started = datetime.fromisoformat(snap["started_at"])
    parsed_updated = datetime.fromisoformat(snap["updated_at"])
    assert parsed_started.tzinfo is not None
    assert parsed_updated.tzinfo is not None
    normalized = normalize_task_progress(
        snap,
        task_status=TaskStatus.RUNNING,
        task_attempt=1,
        stale_after_sec=60.0,
    )
    assert normalized is not None
    assert normalized["stale"] is False
