import threading
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import asdict, replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from structlog.testing import capture_logs

from agentlens.diagnoser.base import Executor, PreEvaluateDecision, PreEvaluateSpanFields
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.dataset import Dataset
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    JobStatus,
    JobTriggerType,
    Verdict,
)
from agentlens.domain.execution_policy import bounded_diagnosis_execution_policy
from agentlens.domain.job import Job
from agentlens.domain.specialist_policy import canonical_digest
from agentlens.domain.trace_source import NativeTraceSource
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker import runner as runner_module
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.selector import TargetSelectorRegistry
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.execution_snapshot import (
    build_execution_snapshot,
    restore_execution_snapshot,
)
from agentlens.service.task_stats_store import TaskStatsStore, window_identity_stamps

TASK, JOB, DIAG = "task-checkpoint", "job-checkpoint", "dg-checkpoint"
SCHEDULED = datetime(2027, 1, 2, 10, 0, 0)
RECORDS = "agentlens_trace"
SCOPE = {
    "scope_type": "space",
    "space_column": "space_id",
    "space_filter": "s",
    "agent_product_column": "product",
    "agent_product_filter": "test",
}


class _SimulatedCrash(BaseException):
    """Escapes the Runner like a lost Worker: the Task stays RUNNING."""


CONTROL: dict = {}


@pytest.fixture(autouse=True)
def control():
    CONTROL.clear()
    with ExitStack() as stack:
        CONTROL.update(
            stack=stack,
            evaluated=[],
            planned=[],
            crash_on=None,
            good_until=0,
            mixed=False,
            hook=None,
        )
        yield CONTROL


def _n(trace_id: str) -> int:
    return int(trace_id[1:])


def _result(bad: bool) -> DiagnosisResult:
    verdict = Verdict.BAD if bad else Verdict.GOOD
    return DiagnosisResult(
        metrics=[
            Metric(name="quality", verdict=verdict, reason="divisible by three" if bad else "")
        ],
        execution=Execution.succeeded(),
    )


@ExecutorRegistry.register("rule", "checkpoint_mod3")
class _Mod3Executor(Executor):
    def pre_evaluate_span_fields(self):
        if not CONTROL["mixed"]:
            return ()
        return (PreEvaluateSpanFields(name="root", fields=("signal",)),)

    def pre_evaluate(self, value):
        CONTROL["planned"].append(value.target_id)
        n = _n(value.target_id)
        if CONTROL["mixed"] and n % 7 == 0:
            return PreEvaluateDecision.final(_result(True))
        if CONTROL["mixed"] and n % 11 == 0:
            return PreEvaluateDecision.skip("not_applicable")
        return PreEvaluateDecision.continue_evaluation()

    def applicability_skip_reason(self, trace):
        return (
            "missing_required_evidence"
            if CONTROL["mixed"] and _n(trace.trace_id) % 13 == 0
            else None
        )

    def evaluate(self, trace):
        if trace.trace_id == CONTROL["crash_on"]:
            raise _SimulatedCrash(trace.trace_id)
        if CONTROL["hook"]:
            CONTROL["hook"](trace.trace_id)
        CONTROL["evaluated"].append(trace.trace_id)
        n = trace.spans[0]["signal"]
        return _result(n % 3 == 0 and n > CONTROL["good_until"])


def _ids(first: int, last: int) -> list[str]:
    return [f"t{i:03d}" for i in range(first, last + 1)]


def _snapshot(*, save_badcase_only=False, diagnoser_spec=None, multiple=False, quick=False):
    common = dict(gmt_create=SCHEDULED, gmt_modified=SCHEDULED, creator=None, modifier=None)
    diagnoser = Diagnoser(
        uuid=DIAG,
        space_uuid="s",
        agent_uuid="A",
        name="mod3",
        description="",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.RULE,
        version="v1",
        spec=diagnoser_spec or {"executor": "checkpoint_mod3", "metrics": [{"name": "quality"}]},
        **common,
    )
    dataset = Dataset(
        uuid="ds-checkpoint",
        space_uuid="s",
        agent_uuid="A",
        name="ds",
        description="",
        type=DatasetType.SIGNOZ,
        spec={
            **SCOPE,
            "runtime_type": "custom-runtime",
            "query": {"table": "trace", "where": "`agent_uuid` = 'A'", "time_offset": ""},
        },
        **common,
    )
    job = Job(
        uuid=JOB,
        space_uuid="s",
        agent_uuid="A",
        name="job",
        description="",
        trigger_type=JobTriggerType.MANUAL,
        schedule_cron=None,
        status=JobStatus.ENABLED,
        dataset_uuid=dataset.uuid,
        diagnoser_uuids=[DIAG],
        spec={"save_badcase_only": save_badcase_only},
        **common,
    )
    diagnosers = [diagnoser]
    if multiple:
        diagnosers.append(
            replace(
                diagnoser,
                uuid="dg-always",
                spec={"executor": "test_fixed", "metrics": [{"name": "other"}]},
            )
        )
        job.diagnoser_uuids.append("dg-always")
    policy = None
    if quick:
        policy = bounded_diagnosis_execution_policy(_ids(1, 10))
        dataset.spec["trace_selection"] = {
            "mode": "explicit",
            "trace_ids": policy["fixed_trace_ids"],
        }
    return build_execution_snapshot(job, dataset, diagnosers, execution_policy=policy)


class World:
    def __init__(self, count=100, *, max_task_attempts=2, **snapshot_options):
        self.engine = sa.create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        CONTROL["stack"].callback(self.engine.dispose)
        metadata = sa.MetaData()
        table = TaskModel.__table__.to_metadata(metadata)
        table.c.id.type = sa.Integer()
        metadata.create_all(self.engine)
        self.sf = sessionmaker(self.engine)
        self.store = defaultdict(list)
        self.signoz = InMemorySignozClient(self.store)
        self.antcollector = InMemoryAntcollectorClient(self.store)
        self.max_task_attempts = max_task_attempts
        self.seed(_ids(1, count))
        self.insert_task(TASK, _snapshot(**snapshot_options))

    def seed(self, trace_ids):
        self.signoz.seed(
            "trace",
            [
                {
                    "trace_id": tid,
                    "agent_uuid": "A",
                    "name": "root",
                    "signal": _n(tid),
                    "space_id": "s",
                    "product": "test",
                    **window_identity_stamps("s", "A", SCOPE),
                }
                for tid in trace_ids
            ],
        )

    def insert_task(self, uuid, snapshot, worker="worker-1", **fields):
        with self.sf() as session:
            session.add(
                TaskModel(
                    uuid=uuid,
                    job_uuid=JOB,
                    status="dispatched",
                    worker=worker,
                    scheduled_at=SCHEDULED,
                    attempt=0,
                    msg="",
                    execution_snapshot=snapshot,
                    gmt_create=SCHEDULED,
                    gmt_modified=SCHEDULED,
                    **fields,
                )
            )
            session.commit()

    def stats_store(self):
        return TaskStatsStore(self.signoz, self.antcollector, table=RECORDS, service_token="test")

    def runner(self, worker="worker-1", *, legacy=False):
        runner = Runner(
            task_table=TaskTable(CONTROL["stack"].enter_context(self.sf())),
            job_table=None,
            dataset_table=None,
            diagnoser_table=None,
            trace_store=TraceStore(self.signoz),
            record_store=DiagnosisRecordStore(self.signoz, self.antcollector, table=RECORDS),
            task_stats_store=self.stats_store(),
            self_uuid=worker,
            session_factory=None if legacy else self.sf,
        )
        write_terminal_stats = runner._write_terminal_stats

        def capture(*, acc, **kwargs):
            self.terminal_acc = {
                "check_examples": {k: v.model_dump() for k, v in acc.check_examples.items()},
                "observed_window_ids": acc.observed_window_ids,
                "owner_stats": acc.owner_stats,
            }
            return write_terminal_stats(acc=acc, **kwargs)

        runner._write_terminal_stats = capture
        return runner

    def row(self, uuid=TASK):
        with self.sf() as session:
            return session.scalar(sa.select(TaskModel).where(TaskModel.uuid == uuid))

    def update(self, uuid=TASK, **values):
        with self.sf() as session:
            session.execute(sa.update(TaskModel).where(TaskModel.uuid == uuid).values(**values))
            session.commit()

    def rescue(self, alive=("worker-2",), redispatch_to="worker-2", uuid=TASK):
        with self.sf() as session:
            tasks = TaskTable(session)
            RescueLoop(
                task_table=tasks,
                heartbeat_table=SimpleNamespace(
                    list_alive=lambda _: [SimpleNamespace(uuid=w) for w in alive]
                ),
                dispatch_timeout_sec=600,
                alive_threshold_sec=60,
                max_task_attempts=self.max_task_attempts,
            )._rescue_running_dead_worker()
            assert self.row(uuid).status == "pending"
            assert self.row(uuid).task_checkpoint is not None
            assert tasks.cas_dispatch(uuid, redispatch_to)

    def records(self, uuid=TASK):
        store = DiagnosisRecordStore(self.signoz, self.antcollector, table=RECORDS)
        return sorted(
            (
                {k: v for k, v in asdict(r).items() if k != "diagnosed_at"}
                for r in store.query_records(JOB, task_uuid=uuid)
            ),
            key=lambda r: (r["target_id"], r["diagnoser_uuid"]),
        )

    def terminal_stats(self, uuid=TASK):
        snapshots = self.stats_store().query_succeeded(job_uuid=JOB, task_uuid=uuid)
        return [(s.attempt, s.stats, s.check_examples, s.window_checks) for s in snapshots]

    def outcome(self, uuid=TASK):
        row = self.row(uuid)
        saved = next(line for line in row.msg.splitlines() if "saved_records=" in line)
        return {
            "stats": row.stats,
            "saved": saved.rsplit("saved_records=", 1)[1],
            "records": self.records(uuid),
            "terminal": [snapshot[1:] for snapshot in self.terminal_stats(uuid)],
            "acc": self.terminal_acc,
        }


def _spy(runner):
    events = []
    commit, flush = runner._checkpoints.commit, runner.records.flush

    def spy_commit(task_uuid, worker, attempt, payload):
        events.append(("commit", payload["completed"], payload["saved_records"]))
        return commit(task_uuid, worker, attempt, payload)

    def spy_flush(*args, **kwargs):
        events.append(("flush",))
        return flush(*args, **kwargs)

    runner._checkpoints.commit = spy_commit
    runner.records.flush = spy_flush
    return events


def _baseline(**kwargs):
    outcomes = []
    for legacy in (True, False):
        world = World(**kwargs)
        world.runner(legacy=legacy)._run_sync(TASK)
        assert world.row().status == "succeeded"
        outcomes.append(world.outcome())
    assert outcomes[0] == outcomes[1]
    CONTROL["evaluated"].clear()
    return outcomes[0]


def _crash_then_resume(world, crash_on="t068", runner=None):
    CONTROL["crash_on"] = crash_on
    first = runner or world.runner("worker-1")
    with pytest.raises(_SimulatedCrash):
        first._run_sync(TASK)
    attempt1 = list(CONTROL["evaluated"])
    CONTROL.update(crash_on=None, evaluated=[])
    world.rescue()
    with capture_logs() as logs:
        world.runner("worker-2")._run_sync(TASK)
    return attempt1, list(CONTROL["evaluated"]), logs


@pytest.mark.parametrize("multiple", [False, True])
def test_resume_after_sample_67_reuses_first_60_and_matches_uninterrupted_run(
    monkeypatch, multiple
):
    baseline = _baseline(multiple=multiple)
    assert len(baseline["records"]) == (200 if multiple else 100)
    world = World(multiple=multiple)
    CONTROL["crash_on"] = "t068"
    first = world.runner("worker-1")
    events = _spy(first)
    with pytest.raises(_SimulatedCrash):
        first._run_sync(TASK)

    assert CONTROL["evaluated"] == _ids(1, 67)
    row = world.row()
    assert (row.status, row.attempt) == ("running", 1)
    assert row.task_checkpoint["completed"] == 60
    assert row.task_checkpoint["owner"]["attempt"] == 1
    assert row.task_checkpoint["last_target_id"] == "t060"
    commits = [e for e in events if e[0] == "commit"]
    assert [c[1] for c in commits] == [10, 20, 30, 40, 50, 60]
    assert all(events[events.index(c) - 1] == ("flush",) for c in commits)

    CONTROL.update(crash_on=None, evaluated=[], planned=[])
    world.rescue()
    project = MagicMock(wraps=runner_module.project_trace)
    construct = MagicMock(wraps=runner_module.Trace)
    monkeypatch.setattr(runner_module, "project_trace", project)
    monkeypatch.setattr(runner_module, "Trace", construct)
    with capture_logs() as logs:
        world.runner("worker-2")._run_sync(TASK)

    assert CONTROL["planned"] == _ids(61, 100)
    assert [call.kwargs["trace_id"] for call in construct.call_args_list] == _ids(61, 100)
    assert [call.args[0].trace_id for call in project.call_args_list] == _ids(61, 100)
    assert CONTROL["evaluated"] == _ids(61, 100)
    resumed = [e for e in logs if e["event"] == "runner.checkpoint_resumed"]
    assert resumed and resumed[0]["resume_offset"] == 60
    row = world.row()
    assert (row.status, row.attempt, row.task_checkpoint) == ("succeeded", 2, None)
    assert world.outcome() == baseline
    assert [attempt for attempt, *_ in world.terminal_stats()] == [2]
    assert world.terminal_acc["check_examples"][""]["evaluated"]


def test_crash_between_flush_and_commit_at_70_resumes_at_61():
    baseline = _baseline()
    world = World()
    first = world.runner("worker-1")
    commit = first._checkpoints.commit

    def crash_at_70(task_uuid, worker, attempt, payload):
        if payload["completed"] == 70:
            raise _SimulatedCrash("commit")
        return commit(task_uuid, worker, attempt, payload)

    first._checkpoints.commit = crash_at_70
    with pytest.raises(_SimulatedCrash):
        first._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(1, 70)
    assert world.row().task_checkpoint["completed"] == 60

    CONTROL["evaluated"] = []
    world.rescue()
    world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(61, 100)
    assert world.outcome() == baseline


def test_checkpoints_count_samples_not_saved_records():
    CONTROL["good_until"] = 60
    baseline = _baseline(save_badcase_only=True)
    world = World(save_badcase_only=True)
    CONTROL["crash_on"] = "t068"
    first = world.runner("worker-1")
    events = _spy(first)
    with pytest.raises(_SimulatedCrash):
        first._run_sync(TASK)
    assert [e[1:] for e in events if e[0] == "commit"] == [(n, 0) for n in range(10, 70, 10)]

    CONTROL.update(crash_on=None, evaluated=[])
    world.rescue()
    world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(61, 100)
    assert world.outcome() == baseline


def test_mixed_pre_evaluate_skip_and_missing_source_match_baseline(monkeypatch):
    CONTROL["mixed"] = True
    monkeypatch.setattr(TaskStatsStore, "is_native_window_table", lambda self, table: True)
    monkeypatch.setattr(TaskStatsStore, "_window_ids", lambda self, ids, stamps: ids)
    read = TraceStore.read_trace_spans_batch_range

    def drop_t050(self, spec, trace_ids, start, end):
        return [r for r in read(self, spec, trace_ids, start, end) if r["trace_id"] != "t050"]

    monkeypatch.setattr(TraceStore, "read_trace_spans_batch_range", drop_t050)
    baseline = _baseline()
    stats = baseline["stats"]
    assert stats["source"]["invalid"] == 1 and stats["skip_reasons"][DIAG]
    assert stats["diagnosers"][DIAG]["quality"]["skipped"] > 0
    checks = baseline["terminal"][0][2]
    assert checks.skipped[0].trace_id == "t011"
    assert checks.evaluated[0].trace_id == "t001"

    world = World()
    _, attempt2, _ = _crash_then_resume(world)
    assert attempt2 and attempt2[0] > "t060"
    assert world.outcome() == baseline


def test_checkpoint_copied_from_another_task_is_rejected():
    baseline = _baseline()
    world = World()
    CONTROL["crash_on"] = "t068"
    with pytest.raises(_SimulatedCrash):
        world.runner("worker-1")._run_sync(TASK)
    CONTROL.update(crash_on=None, evaluated=[])
    world.insert_task(
        "task-b", _snapshot(), worker="worker-2", task_checkpoint=world.row().task_checkpoint
    )

    with capture_logs() as logs:
        world.runner("worker-2")._run_sync("task-b")

    assert CONTROL["evaluated"] == _ids(1, 100)
    assert {"event": "runner.checkpoint_rejected", "reason": "task"}.items() <= next(
        e for e in logs if e["event"] == "runner.checkpoint_rejected"
    ).items()
    assert world.row("task-b").stats == baseline["stats"]


@pytest.mark.parametrize("change", ["add", "remove"])
def test_input_drift_restarts_and_matches_fresh_run_on_new_input(change):
    world = World()
    CONTROL["crash_on"] = "t068"
    with pytest.raises(_SimulatedCrash):
        world.runner("worker-1")._run_sync(TASK)
    if change == "add":
        world.seed(["t101"])
        fresh = World(101)
    else:
        world.store["trace"].pop()
        fresh = World(99)
    CONTROL["crash_on"] = None
    fresh.runner()._run_sync(TASK)

    CONTROL["evaluated"] = []
    world.rescue()
    with capture_logs() as logs:
        world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"][0] == "t001"
    assert [e["reason"] for e in logs if e["event"] == "runner.checkpoint_rejected"] == ["input"]
    assert world.row().stats == fresh.row().stats


def test_changed_frozen_configuration_restarts_from_first_sample():
    world = World()
    CONTROL["crash_on"] = "t068"
    with pytest.raises(_SimulatedCrash):
        world.runner("worker-1")._run_sync(TASK)
    changed = _snapshot(
        diagnoser_spec={
            "executor": "checkpoint_mod3",
            "metrics": [{"name": "quality"}],
            "weight": 2,
        }
    )
    world.update(execution_snapshot=changed)

    CONTROL.update(crash_on=None, evaluated=[])
    world.rescue()
    with capture_logs() as logs:
        world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(1, 100)
    assert [e["reason"] for e in logs if e["event"] == "runner.checkpoint_rejected"] == ["snapshot"]
    assert world.row().status == "succeeded"


@pytest.mark.parametrize("flush_failed", [False, True])
def test_stale_worker_stops_at_next_boundary_without_touching_newer_attempt(flush_failed):
    baseline = _baseline()
    world = World()
    paused, release = threading.Event(), threading.Event()

    def barrier(trace_id):
        if trace_id == "t061" and not paused.is_set():
            paused.set()
            assert release.wait(30)

    CONTROL["hook"] = barrier
    zombie = world.runner("worker-1")
    zombie.tasks.mark_failed = MagicMock(side_effect=AssertionError("stale attempt failed Task"))
    thread = threading.Thread(target=zombie._run_sync, args=(TASK,))
    with capture_logs() as logs:
        thread.start()
        assert paused.wait(30)
        world.rescue()
        world.runner("worker-2")._run_sync(TASK)
        newer = world.row()
        assert (newer.status, newer.attempt) == ("succeeded", 2)

        CONTROL["evaluated"] = []
        if flush_failed:
            zombie.records.flush = MagicMock(return_value=False)
        release.set()
        thread.join(30)
    assert not thread.is_alive()
    assert CONTROL["evaluated"] == _ids(61, 70)
    stale = [e for e in logs if e["event"] == "runner.checkpoint_stale_discard"]
    assert [(e["attempt"], e["completed"]) for e in stale] == [(1, 70)]
    zombie.tasks.mark_failed.assert_not_called()
    row = world.row()
    assert (row.status, row.attempt, row.task_checkpoint) == ("succeeded", 2, None)
    assert world.outcome() == baseline


def test_attempt_limit_is_unchanged_and_failure_clears_checkpoint():
    world = World(max_task_attempts=2)
    CONTROL["crash_on"] = "t068"
    with pytest.raises(_SimulatedCrash):
        world.runner("worker-1")._run_sync(TASK)
    CONTROL["crash_on"] = "t086"
    world.rescue()
    with pytest.raises(_SimulatedCrash):
        world.runner("worker-2")._run_sync(TASK)
    assert world.row().task_checkpoint["completed"] == 80

    with world.sf() as session:
        RescueLoop(
            task_table=TaskTable(session),
            heartbeat_table=SimpleNamespace(list_alive=lambda _: []),
            dispatch_timeout_sec=600,
            alive_threshold_sec=60,
            max_task_attempts=2,
        )._rescue_running_dead_worker()
        assert not TaskTable(session).cas_dispatch(TASK, "worker-3")
    row = world.row()
    assert (row.status, row.attempt, row.task_checkpoint) == ("failed", 2, None)


@pytest.mark.parametrize("raises", [False, True])
def test_later_flush_cannot_advance_past_lost_records(raises):
    baseline = _baseline()
    world = World()
    first = world.runner("worker-1")
    flush, calls = world.antcollector.force_flush, []

    def flaky_flush(*args, **kwargs):
        calls.append(1)
        if len(calls) == 6:
            del world.store[RECORDS][50:60]
            if raises:
                raise TimeoutError
            return False
        return flush(*args, **kwargs)

    world.antcollector.force_flush = flaky_flush
    CONTROL["crash_on"] = "t078"
    with capture_logs() as logs:
        with pytest.raises(_SimulatedCrash):
            first._run_sync(TASK)
    assert world.row().task_checkpoint["completed"] == 50
    assert world.antcollector.force_flush()
    assert CONTROL["evaluated"] == _ids(1, 77)
    skipped = [e for e in logs if e["event"] == "runner.checkpoint_skipped"]
    assert [(e["completed"], e["reason"]) for e in skipped] == [(60, "flush_failed")]

    CONTROL.update(crash_on=None, evaluated=[])
    world.rescue()
    world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(51, 100)
    assert world.outcome() == baseline


def test_quick_run_never_checkpoints():
    world = World(10, quick=True)
    runner = world.runner()
    runner._checkpoints = MagicMock()
    with capture_logs() as logs:
        runner._run_sync(TASK)
    assert runner._checkpoints.method_calls == []
    assert [e["batch"] for e in logs if e["event"] == "runner.phase2_batch"] == ["1/1"]
    assert world.row().status == "succeeded"


@pytest.mark.parametrize("kind", ["legacy", "llm", "local", "sandbox", "selector"])
def test_ineligible_runs_keep_legacy_batches_and_never_use_store(monkeypatch, kind):
    world = World(101)
    runner = world.runner()
    runner._checkpoints = MagicMock()
    snapshot = world.row().execution_snapshot
    if kind == "legacy":
        job, dataset, (diagnoser,) = restore_execution_snapshot(snapshot)
        runner.jobs = SimpleNamespace(get_by_uuid=lambda _: job)
        runner.datasets = SimpleNamespace(get_by_uuid=lambda _: dataset)
        runner.diagnosers = SimpleNamespace(get_by_uuid=lambda _: diagnoser)
        world.update(execution_snapshot=None)
    elif kind == "selector":
        snapshot["dataset"]["spec"]["selector"] = {"type": "all"}
        world.update(execution_snapshot=snapshot)
        selection = SimpleNamespace(
            selected_target_ids=_ids(1, 101),
            target_metadata={},
            stats={
                "type": "all",
                "status": "complete",
                "scanned_targets": 101,
                "selected_targets": 101,
                "rejected_targets": 0,
                "invalid_targets": 0,
                "unresolved_targets": 0,
                "scanned_users": 0,
                "selected_users": 0,
                "rejected_users": 0,
                "unresolved_users": 0,
                "total_batches": 1,
                "failed_batches": 0,
            },
        )
        selector = SimpleNamespace(
            selector_type="all", required_fields=lambda: (), select=lambda *_: selection
        )
        monkeypatch.setattr(TargetSelectorRegistry, "create", lambda *_: selector)
    else:
        prepare = runner._prepare_executors

        def prepare_external(*args, **kwargs):
            prepared = prepare(*args, **kwargs)
            d = prepared[0]["diagnoser"]
            if kind == "llm":
                d.mode = DiagnoserMode.LLM
            else:
                d.type = DiagnoserType.CUSTOM
                d.spec["sandbox"] = {"mode": kind}
            return prepared

        runner._prepare_executors = prepare_external
    with capture_logs() as logs:
        runner._run_sync(TASK)
    assert world.row().status == "succeeded"
    assert not runner._checkpoints.method_calls
    assert [e["trace_ids"] for e in logs if e["event"] == "runner.phase2_batch"] == [100, 1]


@pytest.mark.parametrize("count", [10, 100, 105])
def test_crash_before_terminal_cas_reuses_every_full_interval(count):
    baseline = _baseline(count=count)
    world = World(count)
    first = world.runner()
    first.tasks.mark_succeeded = MagicMock(side_effect=_SimulatedCrash())
    with pytest.raises(_SimulatedCrash):
        first._run_sync(TASK)
    completed = count // 10 * 10
    assert world.row().task_checkpoint["completed"] == completed
    CONTROL.update(planned=[], evaluated=[])
    world.rescue()
    world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["planned"] == CONTROL["evaluated"] == _ids(completed + 1, count)
    assert world.outcome() == baseline


@pytest.mark.parametrize("change", ["correct", "late_span", "expired_record"])
def test_prefix_revalidated_even_with_unchanged_phase1(monkeypatch, change):
    world = World(31)
    CONTROL["crash_on"] = "t028"
    with pytest.raises(_SimulatedCrash):
        world.runner()._run_sync(TASK)
    if change == "expired_record":
        world.store[RECORDS].pop(0)
    else:
        read = TraceStore.read_trace_spans_batch_range

        def changed(self, spec, ids, start, end):
            rows = read(self, spec, ids, start, end)
            if "t001" in ids:
                if change == "correct":
                    rows[0] = {**rows[0], "signal": 3}
                else:
                    rows.append({**rows[0], "name": "child"})
            return rows

        monkeypatch.setattr(TraceStore, "read_trace_spans_batch_range", changed)
    CONTROL.update(crash_on=None)
    baseline = _baseline(count=31)
    world.rescue()
    with capture_logs() as logs:
        world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(1, 31)
    reason = "records" if change == "expired_record" else "input"
    assert [e["reason"] for e in logs if e["event"] == "runner.checkpoint_rejected"] == [reason]
    assert world.outcome() == baseline


def test_native_source_reuse_rejects_the_previous_incarnation():
    world = World(0)
    ids = [f"a{i:031d}" for i in range(1, 22)]
    world.seed(ids)
    sources = {tid: NativeTraceSource("org", "s", "A", tid, "first") for tid in ids}
    deletion = MagicMock()
    deletion.sources.resolve.return_value = sources
    first = world.runner()
    first.trace_deletion = deletion
    CONTROL["crash_on"] = ids[14]
    with pytest.raises(_SimulatedCrash):
        first._run_sync(TASK)
    assert asdict(sources[ids[0]]) in world.row().task_checkpoint["acc"]["native_trace_sources"]
    sources[ids[0]] = replace(sources[ids[0]], source_id="second")
    CONTROL.update(crash_on=None, evaluated=[])
    world.rescue()
    second = world.runner("worker-2")
    second.trace_deletion = deletion
    with capture_logs() as logs:
        second._run_sync(TASK)
    assert [e["reason"] for e in logs if e["event"] == "runner.checkpoint_rejected"] == ["input"]
    assert CONTROL["evaluated"] == ids


@pytest.mark.parametrize("defect", ["missing", "owner", "future", "count", "metrics"])
def test_corrupt_state_restarts_and_is_replaced(defect):
    world = World(31)
    CONTROL["crash_on"] = "t028"
    with pytest.raises(_SimulatedCrash):
        world.runner()._run_sync(TASK)
    checkpoint = world.row().task_checkpoint
    if defect == "missing":
        del checkpoint["acc"]["observed_window_ids"]
    elif defect == "owner":
        checkpoint["owner"] = None
    elif defect == "future":
        checkpoint["owner"]["attempt"] = 3
    elif defect == "count":
        checkpoint["saved_records"] = 999
    else:
        checkpoint["acc"]["stats"]["diagnosers"] = {}
    world.update(task_checkpoint=checkpoint)
    world.rescue()
    CONTROL.update(crash_on="t012", evaluated=[])
    with pytest.raises(_SimulatedCrash):
        world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(1, 11)
    replaced = world.row().task_checkpoint
    assert replaced["owner"]["attempt"] == 2 and replaced["completed"] == 10


def test_rejected_same_owner_checkpoint_cannot_strand_current_attempt():
    world = World(31)
    CONTROL["crash_on"] = "t028"
    with pytest.raises(_SimulatedCrash):
        world.runner()._run_sync(TASK)
    checkpoint = world.row().task_checkpoint
    checkpoint["owner"] = {"worker": "worker-2", "attempt": 2}
    del checkpoint["digest"]
    checkpoint["digest"] = canonical_digest(checkpoint)
    world.update(task_checkpoint=checkpoint)
    world.rescue()
    CONTROL.update(crash_on=None, evaluated=[])
    world.runner("worker-2")._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(1, 31)
    assert world.row().status == "succeeded"


@pytest.mark.parametrize("flush_failed", [False, True])
def test_snapshot_changed_mid_run_fails_the_still_owned_attempt(flush_failed):
    world = World(31)
    if flush_failed:
        world.antcollector.force_flush = MagicMock(return_value=False)

    def change(tid):
        if tid == "t005":
            world.update(execution_snapshot=_snapshot(save_badcase_only=True))

    CONTROL["hook"] = change
    world.runner()._run_sync(TASK)
    assert CONTROL["evaluated"] == _ids(1, 10)
    assert world.row().status == "failed"
    assert world.row().task_checkpoint is None


def test_resume_keeps_consecutive_failure_count_before_next_evaluation():
    world = World(12)

    def fail(tid):
        if tid in {"t009", "t010"}:
            raise ValueError("fixture failure")

    CONTROL.update(hook=fail, crash_on="t011")
    with pytest.raises(_SimulatedCrash):
        world.runner()._run_sync(TASK)
    world.rescue()
    second = world.runner("worker-2")
    open_at_two = []
    CONTROL.update(
        crash_on=None,
        hook=lambda _: open_at_two.append(second._active_acc.is_circuit_open(DIAG, 2)),
    )
    second._run_sync(TASK)
    assert open_at_two == [True, False]
    assert world.row().stats["diagnosers"][DIAG]["quality"]["failed"] == 2


@pytest.mark.parametrize("operation", ["load", "commit"])
def test_transient_checkpoint_error_allows_later_commits(operation):
    world = World(31)
    runner = world.runner()
    original = getattr(runner._checkpoints, operation)

    def fail_once(*args):
        setattr(runner._checkpoints, operation, original)
        raise sa.exc.OperationalError("private SQL", {}, Exception())

    setattr(runner._checkpoints, operation, fail_once)
    CONTROL["crash_on"] = "t028"
    with capture_logs() as logs, pytest.raises(_SimulatedCrash):
        runner._run_sync(TASK)
    assert [e["reason"] for e in logs if e["event"] == "runner.checkpoint_skipped"] == [
        operation + "_failed"
    ]
    assert "private SQL" not in str(logs)
    assert world.row().task_checkpoint["completed"] == 20
