import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from agentlens.diagnoser.base import ApplicabilitySkipped, Executor
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.dataset import Dataset
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    TaskStatus,
    Verdict,
)
from agentlens.domain.live_progress import STAGES, LiveProgress, diagnose_bottleneck
from agentlens.kernel.worker.progress import NullProgress, TaskProgressTracker
from agentlens.kernel.worker.runner import Runner, _EvaluationTarget, _RunAcc
from agentlens.service.datasource.trace import Trace
from tests.unit.diagnoser.projection_factory import trace_from_dict

FORBIDDEN_KEYS = {"good", "bad", "score", "verdict", "trace_id", "spans", "prompt"}


class _Clock:
    def __init__(self, t=0.0):
        self.t = t

    def __call__(self):
        return self.t


class _WallClock:
    def __init__(self, clock):
        self._clock = clock

    def __call__(self):
        return datetime(2026, 12, 31, 10, 0, 0) + timedelta(seconds=self._clock.t)


class _Store:
    def __init__(self, results=()):
        self.writes = []
        self._results = list(results)
        self._lock = threading.Lock()

    def write(self, task_uuid, worker, attempt, payload):
        with self._lock:
            self.writes.append(copy.deepcopy(payload))
            result = self._results.pop(0) if self._results else True
        if isinstance(result, Exception):
            raise result
        return result


class _ObservingStore(_Store):
    def __init__(self):
        super().__init__()
        self.observed = threading.Event()

    def write(self, task_uuid, worker, attempt, payload):
        super().write(task_uuid, worker, attempt, payload)
        if payload["active_stage_elapsed_ms"] >= 1100:
            self.observed.set()
        return True


class _Log:
    def __init__(self):
        self.events = []

    def info(self, event, **fields):
        self.events.append(event)

    warning = info


def _tracker(store=None, clock=None, **kwargs):
    clock = clock or _Clock()
    return TaskProgressTracker(
        store=store or _Store(),
        task_uuid="task-1",
        worker="worker-1",
        attempt=1,
        clock=clock,
        wall_clock=_WallClock(clock) if isinstance(clock, _Clock) else datetime.now,
        start_thread=False,
        **kwargs,
    )


def _diagnoser(uuid, mode=DiagnoserMode.RULE, **spec):
    return Diagnoser(
        uuid=uuid,
        space_uuid="s",
        agent_uuid="",
        name={"dg-llm-slow": "Hallucination Judge"}.get(uuid, uuid),
        description="",
        type=DiagnoserType.BUILTIN,
        mode=mode,
        spec={"executor": uuid, "name": uuid, "metrics": [{"name": "quality"}], **spec},
        version="v1",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )


def _good():
    return DiagnosisResult(
        metrics=[Metric(name="quality", verdict=Verdict.GOOD)],
        execution=Execution.succeeded(),
    )


def _project(trace):
    return trace.with_projection(
        trace_from_dict(
            {
                "trace_id": trace.trace_id,
                "runtime_type": "codex",
                "timestamp": "2026-12-31T10:00:00",
                "user_query": "q",
                "agent_output": "a",
                "outcome": {"total_latency_ms": 0},
            }
        ).projection
    )


def _keys(value):
    if isinstance(value, dict):
        for key, child in value.items():
            yield key
            yield from _keys(child)
    elif isinstance(value, list):
        for child in value:
            yield from _keys(child)


class _DelayedExecutor(Executor):
    delays: dict = {}

    def evaluate(self, trace):
        if delay := self.delays.get(self.spec["name"]):
            if trace.trace_id == "trace-0":
                assert delay.wait(timeout=5)
            time.sleep(0.005)
        return _good()


@pytest.fixture
def delayed_executors(monkeypatch):
    monkeypatch.setattr(
        ExecutorRegistry, "create", staticmethod(lambda _mode, _name, spec: _DelayedExecutor(spec))
    )
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner.resolve_executor_name",
        lambda _type, _mode, spec: spec["executor"],
    )
    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", _project)
    _DelayedExecutor.delays.clear()
    return _DelayedExecutor.delays


class _StrictTasks:
    def __init__(self, task):
        self.task = task
        self.succeeded = []
        self.failed = []

    def get_by_uuid(self, _uuid):
        return self.task

    def cas_start_running(self, _uuid, worker):
        return True

    def mark_succeeded(self, uuid, worker, attempt, msg_append="", stats=None, live_progress=None):
        self.succeeded.append({"stats": stats})
        self.task.stats = stats
        return True

    def mark_failed(self, uuid, worker, attempt, msg_append="", stats=None, live_progress=None):
        self.failed.append({"stats": stats})
        return True


class _ProgressTasks(_StrictTasks):
    def mark_succeeded(self, uuid, worker, attempt, msg_append="", stats=None, live_progress=None):
        self.succeeded.append({"stats": stats, "live_progress": live_progress})
        self.task.stats = stats
        return True

    def mark_failed(self, uuid, worker, attempt, msg_append="", stats=None, live_progress=None):
        self.failed.append({"stats": stats, "live_progress": live_progress})
        return True


class _Traces:
    def __init__(self, count, hydrate_delay=None, fail_targets=False):
        self.ids = [f"trace-{index}" for index in range(count)]
        self.hydrate_delay = hydrate_delay
        self.fail_targets = fail_targets

    def read_trace_targets(self, _spec, _fields, _span_names):
        if self.fail_targets:
            raise RuntimeError("trace store unavailable")
        return list(self.ids), []

    def read_trace_spans_batch_range(self, _spec, values, _start, _end):
        if self.hydrate_delay:
            assert self.hydrate_delay.wait(timeout=5)
        return [
            {"trace_id": value, "start_time_unix_nano": "2026-12-31T10:00:00"} for value in values
        ]


def _run(tasks_cls, traces, diagnosers, **runner_kwargs):
    task = SimpleNamespace(
        uuid="task-1",
        attempt=1,
        stats={},
        status=TaskStatus.RUNNING,
        scheduled_at=datetime(2026, 12, 31, 11, 0, 0),
    )
    tasks = tasks_cls(task)
    runner = Runner(
        task_table=tasks,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=traces,
        record_store=SimpleNamespace(write_record=lambda record, **_kwargs: None),
        self_uuid="worker-1",
        **runner_kwargs,
    )
    dataset = SimpleNamespace(
        spec={},
        query_spec=lambda: {"group_batch_size": 5, "group_time_window_min": 10, "time_offset": ""},
    )
    spec = SimpleNamespace(
        table="trace",
        where="",
        time_range="1h",
        start_time="2026-12-31 10:00:00",
        end_time="2026-12-31 11:00:00",
        limit=100,
    )
    # Good verdicts are not persisted, so host CPU load cannot dominate the injected delays.
    runner._run_signoz(
        task,
        SimpleNamespace(uuid="job-1", spec={"save_badcase_only": True}),
        dataset,
        diagnosers,
        spec,
        "custom-runtime",
    )
    return tasks


def _three_diagnosers():
    return [
        _diagnoser("dg-rule-fast"),
        _diagnoser("dg-llm-fast", DiagnoserMode.LLM),
        _diagnoser("dg-llm-slow", DiagnoserMode.LLM),
    ]


def test_live_progress_identifies_slow_retrieval_vs_slow_judge_on_identical_inputs(
    delayed_executors,
):
    finals, stats = {}, {}
    baseline = _run(_StrictTasks, _Traces(20), _three_diagnosers())
    for name in ("slow_retrieval", "slow_judge"):
        store = _ObservingStore()
        traces = _Traces(20)
        if name == "slow_retrieval":
            traces.hydrate_delay = store.observed
        else:
            delayed_executors["dg-llm-slow"] = store.observed
        tasks = _run(
            _ProgressTasks,
            traces,
            _three_diagnosers(),
            progress_store=store,
            progress_flush_interval_sec=0.2,
            progress_heartbeat_sec=1.0,
        )
        assert store.observed.is_set()
        live = next(w for w in store.writes if w["active_stage_elapsed_ms"] >= 1100)
        assert live["samples"]["completed"] == 0
        assert live["checks"]["diagnosers"] == 3
        if name == "slow_retrieval":
            assert live["bottleneck"]["kind"] == "trace_retrieval"
            assert live["active_stage"] == live["bottleneck"]["stage"] == "trace_hydration"
            assert live["samples"]["hydrated"] == live["checks"]["completed"] == 0
        else:
            assert live["bottleneck"]["kind"] == "evaluator"
            assert live["bottleneck"]["diagnoser_uuid"] == "dg-llm-slow"
            assert live["checks"]["completed"] == 2
            assert live["checks"]["in_flight"] == 1
            assert live["evaluators"][0]["work_ms"] >= 1000
            assert live["timings"]["evaluation_work_ms"] >= 1000
        (succeeded,) = tasks.succeeded
        finals[name], stats[name] = succeeded["live_progress"], succeeded["stats"]
        assert all(not write["is_final"] for write in store.writes)

    assert stats["slow_retrieval"] == stats["slow_judge"] == baseline.task.stats
    for final in finals.values():
        LiveProgress.parse(final)
        assert final["is_final"] is True
        assert final["active_stage"] == "finalizing"
        assert final["samples"]["completed"] == final["samples"]["total"] == 20
        assert final["samples"]["hydrated"] == 20
        assert final["checks"]["planned"] == final["checks"]["completed"] == 60
        assert final["checks"]["evaluated"] == 60
        assert not FORBIDDEN_KEYS & set(_keys(final))

    retrieval = finals["slow_retrieval"]["bottleneck"]
    assert retrieval["kind"] == "trace_retrieval"
    assert retrieval["stage"] == "trace_hydration"

    judge = finals["slow_judge"]["bottleneck"]
    assert judge["kind"] == "evaluator"
    assert judge["diagnoser_uuid"] == "dg-llm-slow"
    assert judge["diagnoser_name"] == "Hallucination Judge"
    slow = next(
        e for e in finals["slow_judge"]["evaluators"] if e["diagnoser_uuid"] == "dg-llm-slow"
    )
    assert slow["critical_count"] >= 18
    assert slow["critical_ms"] <= finals["slow_judge"]["timings"]["stages_ms"]["evaluation"]
    assert slow["mode"] == "llm"


def _stages(**values):
    return {stage: values.get(stage, 0) for stage in STAGES}


def _evaluator(uuid, critical_ms):
    return {"diagnoser_uuid": uuid, "name": uuid.upper(), "critical_ms": critical_ms}


@pytest.mark.parametrize(
    ("stages", "evaluators", "wall", "expected"),
    [
        (_stages(evaluation=900), [_evaluator("a", 900)], 900, {"kind": "none"}),
        (
            _stages(trace_discovery=300, evaluation=300, record_write=300, projection=100),
            [],
            1000,
            {"kind": "none"},
        ),
        (
            _stages(trace_discovery=1200, trace_hydration=300, evaluation=500),
            [],
            2000,
            {"kind": "trace_retrieval", "stage": "trace_discovery", "stage_share_pct": 60.0},
        ),
        (
            _stages(trace_discovery=200, trace_hydration=1300, evaluation=500),
            [],
            2000,
            {"kind": "trace_retrieval", "stage": "trace_hydration"},
        ),
        (
            _stages(evaluation=1800),
            [_evaluator("only", 1500)],
            2000,
            {"kind": "evaluator", "diagnoser_uuid": "only", "diagnoser_name": "ONLY"},
        ),
        (
            _stages(evaluation=1800),
            [_evaluator("a", 1260), _evaluator("b", 300)],
            2000,
            {"kind": "evaluator", "diagnoser_uuid": "a", "evaluator_share_pct": 70.0},
        ),
        (
            _stages(evaluation=1800),
            [_evaluator("a", 400), _evaluator("b", 300), _evaluator("c", 300)],
            2000,
            {"kind": "evaluation_balanced", "stage": "evaluation", "diagnoser_uuid": None},
        ),
        (
            _stages(target_selection=1500, evaluation=500),
            [],
            2000,
            {"kind": "target_selection", "stage": "target_selection"},
        ),
        (
            _stages(projection=1500, evaluation=500),
            [],
            2000,
            {"kind": "projection", "stage": "projection"},
        ),
    ],
)
def test_diagnose_bottleneck_rules(stages, evaluators, wall, expected):
    result = diagnose_bottleneck(stages, evaluators, wall)
    assert set(result) == {
        "kind",
        "stage",
        "stage_share_pct",
        "diagnoser_uuid",
        "diagnoser_name",
        "evaluator_share_pct",
    }
    assert {key: result[key] for key in expected} == expected


def test_throughput_window_uses_recent_completions_and_decays():
    clock = _Clock(-1)
    store = _Store()
    tracker = _tracker(store, clock)
    tracker.set_evaluators([_diagnoser("dg-a")])
    tracker.flush_if_due()
    assert store.writes[-1]["throughput"] == {
        "window_sec": 30,
        "samples_per_min": None,
        "checks_per_min": None,
    }
    for second in range(11):
        clock.t = second
        for _ in range(3):
            tracker.record_check("dg-a", "evaluated")
        tracker.sample_done()
    tracker.flush_if_due()
    assert store.writes[-1]["throughput"]["samples_per_min"] == 60.0
    assert store.writes[-1]["throughput"]["checks_per_min"] == 180.0
    clock.t = 50
    tracker.flush_if_due()
    assert store.writes[-1]["throughput"]["samples_per_min"] == 0.0
    assert store.writes[-1]["throughput"]["checks_per_min"] == 0.0


def test_slow_first_completion_and_pool_wait_are_not_attributed_to_the_judge():
    clock, store = _Clock(), _Store()
    tracker = _tracker(store, clock)
    tracker.set_evaluators([_diagnoser("dg-a")])
    tracker.enter("evaluation")
    call = tracker.timed("dg-a", lambda: setattr(clock, "t", 45.01))
    clock.t = 45
    tracker.flush_if_due()
    queued = store.writes[-1]
    assert queued["timings"]["queue_wait_ms"] == 45_000
    assert queued["timings"]["evaluation_work_ms"] == 0
    call()
    tracker.record_check("dg-a", "evaluated")
    tracker.sample_done()
    final = tracker.final_snapshot()
    assert final["throughput"]["samples_per_min"] == 2
    assert final["throughput"]["checks_per_min"] == 2
    assert final["timings"]["evaluation_work_ms"] == 10
    assert final["bottleneck"]["diagnoser_uuid"] is None


def test_byte_limit_preserves_aggregate_progress_for_long_evaluator_names():
    store = _Store()
    tracker = _tracker(store)
    tracker.set_evaluators(
        SimpleNamespace(uuid=f"dg-{i}", name="测" * 100, mode="llm") for i in range(64)
    )
    tracker.set_samples(total=100)
    tracker.flush_if_due()
    for payload in (store.writes[0], tracker.final_snapshot()):
        LiveProgress.parse(payload)
        assert payload["evaluators_truncated"]
        assert 0 < len(payload["evaluators"]) < 64
        assert payload["checks"]["planned"] == 6400


def test_partial_hydration_and_repeated_diagnoser_bindings(delayed_executors):
    traces = _Traces(3)
    traces.read_trace_spans_batch_range = lambda *_: [{"trace_id": "trace-1"}] * 2
    judge = _diagnoser("dg-a")
    tasks = _run(_ProgressTasks, traces, [judge, judge], progress_store=_Store())
    final = tasks.succeeded[0]["live_progress"]
    assert final["samples"]["hydrated"] == 1
    assert tasks.task.stats["source"]["invalid"] == 2
    assert final["checks"]["planned"] == final["checks"]["completed"] == 6
    assert final["checks"]["failed"] == 4


def test_writer_start_failure_keeps_evaluation_and_terminal_stats(monkeypatch, delayed_executors):
    start = threading.Thread.start

    def refuse_writer(thread):
        if thread.name.startswith("progress-"):
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", refuse_writer)
    tasks = _run(_ProgressTasks, _Traces(1), [_diagnoser("dg-a")], progress_store=_Store())
    assert tasks.task.stats["source"]["total"] == 1
    assert tasks.succeeded[0]["live_progress"]["checks"]["completed"] == 1


def test_writer_shutdown_does_not_inflate_record_time(monkeypatch):
    clock = _Clock()
    tracker = _tracker(clock=clock)
    tracker.enter("record_write")
    clock.t = 0.2
    monkeypatch.setattr(tracker, "close", lambda: setattr(clock, "t", 1.4))
    final = tracker.final_snapshot()
    assert final["timings"]["stages_ms"]["record_write"] == 200
    assert final["bottleneck"]["kind"] == "none"


class _SkipExecutor(Executor):
    def evaluate(self, trace):
        raise ApplicabilitySkipped("not_applicable")


class _BrokenExecutor(Executor):
    def evaluate(self, trace):
        raise RuntimeError("boom")


class _GoodExecutor(Executor):
    def evaluate(self, trace):
        return _good()


def _runner(**kwargs):
    return Runner(
        task_table=None,
        job_table=None,
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=SimpleNamespace(write_record=lambda record, **_kwargs: None),
        self_uuid="worker-1",
        **kwargs,
    )


def _target(trace_id, **kwargs):
    trace = Trace(trace_id=trace_id, runtime_type="custom-runtime", spans=[{"trace_id": trace_id}])
    return _EvaluationTarget(trace=trace, **kwargs)


def test_samples_vs_checks_breakdown(monkeypatch):
    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", _project)
    a, b, c = (_diagnoser(uuid) for uuid in ("dg-a", "dg-b", "dg-c"))
    prepared = [
        {"diagnoser": a, "executor": _SkipExecutor({})},
        {"diagnoser": b, "executor": _BrokenExecutor({})},
        {"diagnoser": c, "executor": _GoodExecutor({})},
    ]
    store = _Store()
    tracker = _tracker(store, clock=time.monotonic)
    tracker.set_evaluators([a, b, c])
    tracker.set_samples(total=4)
    runner = _runner()
    runner._progress = tracker
    runner._evaluate_all(
        SimpleNamespace(uuid="task-1", attempt=1),
        SimpleNamespace(uuid="job-1", spec={"save_badcase_only": False}),
        [a, b, c],
        [
            _target(
                "trace-1",
                pre_evaluate_results={"dg-a": _good()},
                skipped_diagnosers={"dg-c": "test_input_invalid"},
                evaluate_diagnoser_uuids={"dg-b"},
            ),
            _target("trace-2", evaluate_diagnoser_uuids={"dg-a", "dg-b", "dg-c"}),
            _target("trace-3", source_missing=True, evaluate_diagnoser_uuids={"dg-a", "dg-b"}),
            _target(
                "trace-4",
                pre_evaluate_results={"dg-a": _good(), "dg-b": _good(), "dg-c": _good()},
                evaluate_diagnoser_uuids=set(),
            ),
        ],
        acc=_RunAcc(),
        prepared=prepared,
    )
    final = tracker.final_snapshot()

    # trace-3: dg-c was neither evaluated nor settled earlier, so it reports missing_result.
    assert final["checks"] == {
        "diagnosers": 3,
        "planned": 12,
        "completed": 12,
        "evaluated": 1,
        "pre_evaluated": 4,
        "skipped": 2,
        "failed": 5,
        "in_flight": 0,
    }
    assert final["samples"]["completed"] == 4
    by_uuid = {e["diagnoser_uuid"]: e for e in final["evaluators"]}
    assert (by_uuid["dg-b"]["failed"], by_uuid["dg-b"]["pre_evaluated"]) == (3, 1)
    # The executor exception still records its timed call; source-missing checks are untimed.
    assert by_uuid["dg-b"]["avg_ms"] is not None
    assert by_uuid["dg-a"]["skipped"] == 1 and by_uuid["dg-c"]["skipped"] == 1


@pytest.mark.parametrize("workers", [8, 1])
def test_wall_time_partition_and_cumulative_work(monkeypatch, workers):
    monkeypatch.setattr("agentlens.kernel.worker.runner.project_trace", _project)
    if workers == 1:
        pool = ThreadPoolExecutor(max_workers=1)
        monkeypatch.setattr("agentlens.kernel.worker.runner._DIAGNOSIS_POOL", pool)

    class _Sleep(Executor):
        def evaluate(self, trace):
            time.sleep(0.08)
            return _good()

    diagnosers = [_diagnoser(f"dg-{index}") for index in range(3)]
    tracker = _tracker(clock=time.monotonic)
    tracker.set_evaluators(diagnosers)
    tracker.set_samples(total=5)
    runner = _runner()
    runner._progress = tracker
    runner._evaluate_all(
        SimpleNamespace(uuid="task-1", attempt=1),
        SimpleNamespace(uuid="job-1", spec={"save_badcase_only": False}),
        diagnosers,
        [_target(f"trace-{index}") for index in range(5)],
        acc=_RunAcc(),
        prepared=[{"diagnoser": d, "executor": _Sleep({})} for d in diagnosers],
    )
    final = tracker.final_snapshot()
    timings = final["timings"]

    assert sum(timings["stages_ms"].values()) == timings["wall_ms"]
    # Queue wait on a saturated pool never inflates the evaluator's own work time.
    for e in final["evaluators"]:
        assert 5 * 75 <= e["work_ms"] <= 5 * 150
    if workers == 8:
        # Nominally 3x; sleep overshoot on loaded CI hosts keeps the bound conservative.
        assert timings["parallelism"] > 1.5
        assert timings["evaluation_work_ms"] > 1.5 * timings["stages_ms"]["evaluation"]
    else:
        pool.shutdown()
        assert timings["queue_wait_ms"] > 5 * 80
        assert timings["parallelism"] <= 1.1


def test_heartbeat_keeps_progress_fresh_during_one_blocking_call():
    clock = _Clock()
    store = _Store()
    tracker = _tracker(store, clock, flush_interval_sec=1.0, heartbeat_sec=5.0)
    tracker.enter("evaluation")
    for second in range(13):
        clock.t = second
        tracker.flush_if_due()
    assert [w["active_stage_elapsed_ms"] for w in store.writes] == [0, 5000, 10000]
    assert [w["updated_at"] for w in store.writes] == [
        "2026-12-31T10:00:00",
        "2026-12-31T10:00:05",
        "2026-12-31T10:00:10",
    ]
    assert [w["seq"] for w in store.writes] == [1, 2, 3]
    assert store.writes[-1]["stale_after_ms"] == 15000


def test_flush_rate_is_bounded():
    clock = _Clock()
    store = _Store()
    tracker = _tracker(store, clock)
    tracker.set_evaluators([_diagnoser("dg-a")])
    for step in range(41):
        clock.t = step * 0.05
        if clock.t <= 0.3:
            for _ in range(300 // 7):
                tracker.record_check("dg-a", "evaluated")
            tracker.enter(STAGES[step % len(STAGES)])
        tracker.flush_if_due()
    assert 1 <= len(store.writes) <= 3


def test_flusher_thread_stops_writing_after_close():
    store = _Store()
    tracker = TaskProgressTracker(
        store=store,
        task_uuid="task-1",
        worker="worker-1",
        attempt=1,
        flush_interval_sec=0.05,
        heartbeat_sec=1.0,
    )
    for _ in range(4):
        tracker.record_check("dg-a", "evaluated")
        time.sleep(0.06)
    tracker.close()
    assert not tracker._thread.is_alive()
    count = len(store.writes)
    assert count >= 1
    time.sleep(0.15)
    assert len(store.writes) == count


def test_fenced_out_writer_stops():
    clock = _Clock()
    store = _Store(results=[False])
    tracker = _tracker(store, clock)
    tracker._log = log = _Log()
    for second in range(10):
        clock.t = second
        tracker.record_check("dg-a", "evaluated")
        tracker.flush_if_due()
    assert len(store.writes) == 1
    assert log.events == ["runner.progress_fenced_out"]


def test_store_errors_are_retried_without_failing_evaluation(delayed_executors):
    clock = _Clock()
    store = _Store(results=[RuntimeError("db down"), TimeoutError(), True])
    tracker = _tracker(store, clock)
    tracker._log = log = _Log()
    for second in range(3):
        clock.t = second
        tracker.flush_if_due()
    assert [w["seq"] for w in store.writes] == [1, 1, 1]
    assert log.events == ["runner.progress_write_failed"] * 2

    tasks = _run(
        _ProgressTasks,
        _Traces(3),
        [_diagnoser("dg-a")],
        progress_store=SimpleNamespace(write=lambda *_args: 1 / 0),
        progress_flush_interval_sec=0.2,
    )
    assert tasks.succeeded[0]["live_progress"]["checks"]["completed"] == 3


def test_null_progress_keeps_existing_call_sites(delayed_executors):
    tasks = _run(_StrictTasks, _Traces(2), [_diagnoser("dg-a")])
    assert len(tasks.succeeded) == 1

    tasks = _StrictTasks(
        SimpleNamespace(uuid="task-1", job_uuid="job-1", attempt=1, execution_snapshot=None)
    )
    Runner(
        task_table=tasks,
        job_table=SimpleNamespace(get_by_uuid=lambda _uuid: None),
        dataset_table=None,
        diagnoser_table=None,
        trace_store=None,
        record_store=None,
        self_uuid="worker-1",
    )._run_admitted("task-1")
    assert len(tasks.failed) == 1


def test_failed_attempt_publishes_interrupted_snapshot_with_terminal_fence(
    delayed_executors, monkeypatch
):
    tasks = _ProgressTasks(
        SimpleNamespace(
            uuid="task-1",
            job_uuid="job-1",
            attempt=1,
            stats={},
            status=TaskStatus.RUNNING,
            scheduled_at=datetime(2026, 12, 31, 11, 0, 0),
            execution_snapshot=None,
        )
    )
    dataset = Dataset(
        uuid="ds-1",
        space_uuid="s",
        agent_uuid="",
        name="ds",
        description="",
        type=DatasetType.SIGNOZ,
        spec={"runtime_type": "custom-runtime", "query": {"table": "trace", "time_offset": ""}},
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner.validate_current_managed_definitions", lambda _d: None
    )
    monkeypatch.setattr(
        "agentlens.kernel.worker.runner._validate_specialist_runtime", lambda *_a: None
    )
    runner = Runner(
        task_table=tasks,
        job_table=SimpleNamespace(
            get_by_uuid=lambda _uuid: SimpleNamespace(
                uuid="job-1", dataset_uuid="ds-1", diagnoser_uuids=["dg-a"], space_uuid=""
            )
        ),
        dataset_table=SimpleNamespace(get_by_uuid=lambda _uuid: dataset),
        diagnoser_table=SimpleNamespace(get_by_uuid=lambda _uuid: _diagnoser("dg-a")),
        trace_store=_Traces(2, fail_targets=True),
        record_store=None,
        self_uuid="worker-1",
        progress_store=_Store(),
    )
    runner._run_admitted("task-1")
    (failed,) = tasks.failed
    snapshot = failed["live_progress"]
    assert snapshot["is_final"] is True
    assert snapshot["active_stage"] == "finalizing"
    assert snapshot["timings"]["stages_ms"]["trace_discovery"] >= 0
    assert snapshot["samples"]["total"] is None and snapshot["checks"]["planned"] is None
    assert snapshot["checks"]["diagnosers"] == 1
    assert isinstance(runner._progress, NullProgress)
