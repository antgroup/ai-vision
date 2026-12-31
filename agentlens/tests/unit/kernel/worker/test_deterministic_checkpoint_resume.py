import json
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    event,
    update,
)
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.base import Executor, PreEvaluateDecision
from agentlens.diagnoser.registry import ExecutorRegistry
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    JobStatus,
    JobTriggerType,
    TaskStatus,
    Verdict,
)
from agentlens.domain.execution_policy import bounded_core_execution_policy
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import JobModel, TaskCheckpointModel, TaskModel
from agentlens.infra.ob.tables.task_checkpoint_table import TaskCheckpointTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.kernel.worker.runner import Runner, _RunAcc
from agentlens.service import diagnosis_record_store
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.execution_snapshot import build_execution_snapshot
from agentlens.service.quick_runs import MANAGED_BY
from agentlens.service.trace_run_history import trace_run_history
from agentlens.web.schemas.diagnosis_record import record_detail_out

TASK = "task"
NOW = datetime(2026, 12, 30, 12)
EXPIRED = datetime(2000, 1, 1)
KEYS = [f"{n:032x}" for n in range(1, 101)]


class WorkerLost(BaseException):
    """Interrupt without taking Runner's explicitly failed terminal path."""


class Traces(TraceStore):
    def __init__(self, client):
        super().__init__(client)
        self.hydrated = []
        self.lightweight = []
        self.explicit = []
        self.legacy_reads = 0

    def read_trace_target_rows(self, spec, keys, fields, span_names):
        self.lightweight.extend(keys)
        return super().read_trace_target_rows(spec, keys, fields, span_names)

    def read_trace_spans_batch_range(self, spec, trace_ids, start_time, end_time):
        self.hydrated.extend(trace_ids)
        return super().read_trace_spans_batch_range(spec, trace_ids, start_time, end_time)

    def read_trace_targets(self, spec, fields, span_names):
        self.legacy_reads += 1
        return super().read_trace_targets(spec, fields, span_names)

    def read_explicit_trace_rows(self, dataset_spec, trace_ids):
        self.explicit.extend(trace_ids)
        return [row for row in self.client._tables["traces"] if row["trace_id"] in trace_ids]


@pytest.fixture
def sessions(tmp_path, request):
    if getattr(request, "param", "sqlite") == "seekdb-or-oceanbase":
        session = request.getfixturevalue("session")
        yield sessionmaker(session.get_bind())
        return
    # SQLite exercises real serialization and independent transaction boundaries.
    # Its autoincrement syntax requires an INTEGER primary key.
    engine = create_engine(f"sqlite:///{tmp_path / 'tasks.db'}")

    @event.listens_for(engine, "connect")
    def add_concat(connection, _):
        connection.create_function("concat", -1, lambda *parts: "".join(parts))

    metadata = MetaData()
    for model in (JobModel, TaskModel, TaskCheckpointModel):
        table = model.__table__.to_metadata(metadata)
        table.c.id.type = Integer()
    metadata.create_all(engine)
    yield sessionmaker(engine)
    engine.dispose()


def seed(sessions, snapshot):
    with sessions.begin() as session:
        session.add(
            TaskModel(
                uuid=TASK,
                job_uuid="job",
                worker="worker-1",
                status="dispatched",
                scheduled_at=NOW,
                execution_snapshot=snapshot,
            )
        )


def snapshot(*, explicit=None):
    scope = {"space_uuid": "space", "agent_uuid": "agent"}
    dataset = SimpleNamespace(
        uuid="dataset",
        name="Dataset",
        type=DatasetType.SIGNOZ,
        spec={"runtime_type": "codex", "query": {"table": "traces"}},
        **scope,
    )
    dataset.query_spec = lambda: dataset.spec["query"]
    if explicit is not None:
        dataset.spec["trace_selection"] = {"mode": "explicit", "trace_ids": explicit}
    job = SimpleNamespace(
        uuid="job",
        name="Job",
        dataset_uuid="dataset",
        diagnoser_uuids=["rule"],
        spec={"save_badcase_only": True},
        status=JobStatus.ENABLED,
        trigger_type=JobTriggerType.MANUAL,
        **scope,
    )
    rule = SimpleNamespace(
        uuid="rule",
        name="Rule",
        description="",
        type=DiagnoserType.BUILTIN,
        mode=DiagnoserMode.RULE,
        version="1",
        spec={"executor": "test_checkpoint_rule", "metrics": [{"name": "quality"}]},
        **scope,
    )
    policy = bounded_core_execution_policy(explicit) if explicit is not None else None
    return build_execution_snapshot(job, dataset, [rule], execution_policy=policy)


class Evaluation:
    def __init__(self, sessions, monkeypatch):
        self.sessions = sessions
        self.reads = InMemorySignozClient()
        self.telemetry = InMemoryAntcollectorClient(self.reads._tables)
        self.records = DiagnosisRecordStore(self.reads, self.telemetry, table="diagnoses")
        self.checkpoints = TaskCheckpointTable(sessions, retention_days=30)
        self.committed = []
        self.confirmed = []
        self.evaluated = []
        self.snapshots = []
        self.stop_at = None
        self.sparse = False

        self.reads.seed(
            "traces",
            [{"trace_id": key, "name": "fixture", "period": "2026-12-30 10:30"} for key in KEYS],
        )
        persisted = self.checkpoints.save_checkpoint
        confirm = self.records.confirm_checkpoint_records

        def save(*args, **kwargs):
            assert sum(self.confirmed) == kwargs["saved_records"]
            assert persisted(*args, **kwargs)
            self.committed.append((kwargs["completed_count"], kwargs["saved_records"]))
            return True

        def confirm_records(uuids, **kwargs):
            confirm(uuids, **kwargs)
            self.confirmed.append(len(uuids))

        monkeypatch.setattr(self.checkpoints, "save_checkpoint", save)
        monkeypatch.setattr(self.records, "confirm_checkpoint_records", confirm_records)

        class Rule(Executor):
            deterministic = True

            def pre_evaluate(_, value):
                n = int(value.target_id, 16)
                if self.sparse and n == 1:
                    return PreEvaluateDecision.skip("not_applicable")
                if self.sparse and n == 2:
                    return PreEvaluateDecision.final(result(Verdict.GOOD))
                return PreEvaluateDecision.continue_evaluation()

            def evaluate(_, trace):
                n = int(trace.trace_id, 16)
                if n == self.stop_at:
                    raise WorkerLost()
                self.evaluated.append(n)
                return result(Verdict.BAD if n > 20 and n % 2 else Verdict.GOOD)

        def result(verdict):
            return DiagnosisResult(
                metrics=[Metric(name="quality", verdict=verdict, reason="Fixture verdict")],
                execution=Execution.succeeded(),
            )

        monkeypatch.setitem(ExecutorRegistry._registry, ("rule", "test_checkpoint_rule"), Rule)
        self.rule = Rule

    def run(self, worker, *, interval=10, expect_loss=False):
        self.traces = Traces(self.reads)
        with self.sessions() as session:
            runner = Runner(
                task_table=TaskTable(session),
                job_table=None,
                dataset_table=None,
                diagnoser_table=None,
                trace_store=self.traces,
                record_store=self.records,
                task_stats_store=SimpleNamespace(
                    write_terminal_snapshots=lambda **kw: self.snapshots.append(kw),
                    is_native_window_table=lambda _: False,
                ),
                self_uuid=worker,
                session_factory=self.sessions,
                checkpoint_interval=interval,
            )
            runner._checkpoints = self.checkpoints
            if expect_loss:
                with pytest.raises(WorkerLost):
                    runner._run_sync(TASK)
            else:
                runner._run_sync(TASK)
            return runner.tasks.get_by_uuid(TASK)

    def rescue(self):
        with self.sessions() as session:
            tasks = TaskTable(session)
            tasks.reset_orphaned_by_worker("worker-1", max_task_attempts=2)
            assert tasks.cas_dispatch(TASK, "worker-2")

    def logical_records(self):
        logical = {}
        for key in KEYS:
            for record in self.records.query_trace_records(
                job_uuid="job", task_uuid=TASK, trace_id=key
            ):
                fields = asdict(record)
                fields.pop("diagnosed_at")
                logical[record.uuid] = fields
        return logical


@pytest.mark.parametrize("sessions", ["sqlite", "seekdb-or-oceanbase"], indirect=True)
def test_resume_sample_61_after_worker_loss_at_67(sessions, monkeypatch):
    evaluation = Evaluation(sessions, monkeypatch)
    frozen = snapshot()
    seed(sessions, frozen)
    evaluation.stop_at = 68
    first = evaluation.run("worker-1", expect_loss=True)
    assert first.status == TaskStatus.RUNNING
    assert evaluation.evaluated == list(range(1, 68))
    assert [count for count, _ in evaluation.committed] == [10, 20, 30, 40, 50, 60]
    assert evaluation.checkpoints.load_checkpoint(TASK).completed_count == 60
    assert len(evaluation.telemetry.records["diagnoses"]) == 24

    evaluation.rescue()
    evaluation.stop_at = None
    evaluation.evaluated.clear()
    resumed = evaluation.run("worker-2", interval=7)
    assert resumed.attempt == 2
    assert resumed.status == TaskStatus.SUCCEEDED
    assert resumed.msg.endswith("saved_records=40")
    assert evaluation.evaluated == list(range(61, 101))
    assert evaluation.traces.lightweight == evaluation.traces.hydrated == KEYS[60:]
    assert [count for count, _ in evaluation.committed[6:]] == [70, 80, 90, 100]
    assert evaluation.checkpoints.load_checkpoint(TASK) is None
    assert len(evaluation.telemetry.records["diagnoses"]) == 44
    actual_records = evaluation.logical_records()
    assert len(actual_records) == 40
    assert {
        row["attributes.target_id"]
        for row in evaluation.telemetry.records["diagnoses"]
        if row["attributes.attempt"] == 2
    } == {key for i, key in enumerate(KEYS, 1) if i > 60 and i % 2}

    with sessions.begin() as session:
        session.delete(session.query(TaskModel).one())
    baseline = Evaluation(sessions, monkeypatch)
    seed(sessions, frozen)
    uninterrupted = baseline.run("worker-1")
    assert uninterrupted.status == TaskStatus.SUCCEEDED
    assert resumed.stats == uninterrupted.stats
    assert actual_records == baseline.logical_records()
    actual_terminal = evaluation.snapshots[0]
    expected_terminal = baseline.snapshots[0]
    assert actual_terminal.pop("attempt") == 2
    assert expected_terminal.pop("attempt") == 1
    assert actual_terminal == expected_terminal


def test_sparse_batches_commit_without_records_and_restore_skips(sessions, monkeypatch):
    evaluation = Evaluation(sessions, monkeypatch)
    evaluation.sparse = True
    seed(sessions, snapshot())
    evaluation.stop_at = 21
    evaluation.run("worker-1", expect_loss=True)
    assert evaluation.committed == [(10, 0), (20, 0)]
    checkpoint = evaluation.checkpoints.load_checkpoint(TASK)
    assert checkpoint.accumulator["stats"]["skip_reasons"] == {"rule": {"not_applicable": 1}}
    assert checkpoint.accumulator["stats"]["source"]["total"] == 100
    evaluation.rescue()
    evaluation.stop_at = None
    assert evaluation.run("worker-2").status == TaskStatus.SUCCEEDED
    examples = evaluation.snapshots[0]["check_examples"][""]
    assert examples.skipped[0].trace_id == KEYS[0]
    assert examples.evaluated[0].trace_id == KEYS[1]


def test_accumulator_restores_source_owner_selector_and_circuit_state(sessions, monkeypatch):
    Evaluation(sessions, monkeypatch)
    frozen = snapshot()
    acc = _RunAcc(owner_enabled=True, business_time=NOW, execution_snapshot=frozen)
    acc.record_source("total", 20)
    acc.record_source("invalid")
    acc.record_source("projection_failed")
    acc.set_selector(
        {
            "type": "test",
            "status": "partial",
            "scanned_targets": 22,
            "selected_targets": 20,
            "rejected_targets": 0,
            "invalid_targets": 0,
            "unresolved_targets": 2,
            "scanned_users": 2,
            "selected_users": 1,
            "rejected_users": 0,
            "unresolved_users": 1,
            "total_batches": 2,
            "failed_batches": 1,
        }
    )
    acc.record(
        DiagnosisResult(
            metrics=[Metric(name="quality", verdict=Verdict.FAILED, reason="Fixture failure")],
            execution=Execution.failed("fixture_failure", "Fixture failure"),
        ),
        "rule",
        owner_id="owner",
    )
    acc.record_skip(
        "rule",
        ["quality"],
        owner_id="owner",
        reason="not_applicable",
        trace_id=KEYS[0],
        phase="pre_evaluate",
    )
    acc.observed_window_ids = {KEYS[0]}

    restored = _RunAcc(owner_enabled=True, business_time=NOW, execution_snapshot=frozen)
    restored.restore_checkpoint(json.loads(json.dumps(acc.checkpoint_state())), 20)
    assert restored.checkpoint_state() == acc.checkpoint_state()
    assert restored.is_circuit_open("rule", 1)
    assert restored.owner_stats["owner"]["source_complete"] is False
    assert restored.check_examples["owner"].skipped[0].trace_id == KEYS[0]


def test_explicit_resume_only_reads_uncommitted_ids_in_frozen_order(sessions, monkeypatch):
    evaluation = Evaluation(sessions, monkeypatch)
    explicit = [KEYS[n - 1] for n in [9, 2, 5, 4, 3]]
    seed(sessions, snapshot(explicit=explicit))
    evaluation.stop_at = 4
    evaluation.run("worker-1", interval=2, expect_loss=True)
    assert evaluation.committed == [(2, 0)]
    evaluation.rescue()
    evaluation.stop_at = None
    evaluation.evaluated.clear()
    assert evaluation.run("worker-2").status == TaskStatus.SUCCEEDED
    assert evaluation.traces.explicit == explicit[2:]
    assert evaluation.evaluated == [5, 4, 3]


def test_explicit_resume_preserves_trace_history_after_checkpoint_deletion(sessions, monkeypatch):
    evaluation = Evaluation(sessions, monkeypatch)
    keys = [KEYS[i - 1] for i in (21, 1, 23, 2)]
    frozen = snapshot(explicit=keys)
    frozen["job"]["spec"]["save_badcase_only"] = False
    frozen["dataset"]["spec"].update(
        space_column="space_id",
        space_filter="space",
        username_column="owner",
        username="user",
        agent_product_column="product",
        agent_product_filter="agent",
    )
    receipt = {
        "receipt_uuid": "receipt",
        "task_uuid": TASK,
        "job_uuid": "job",
        "dataset_uuid": "dataset",
    }
    with sessions.begin() as session:
        session.add(
            JobModel(
                uuid="job",
                space_uuid="space",
                agent_uuid="agent",
                name="Job",
                dataset_uuid="dataset",
                trigger_type="manual",
                status="enabled",
                spec={"managed_by": MANAGED_BY, "quick_receipt": receipt},
            )
        )
    receipt |= {"trace_ids": keys, "dataset_spec": frozen["dataset"]["spec"]}

    seed(sessions, frozen)
    evaluation.stop_at = 23
    evaluation.run("worker-1", interval=2, expect_loss=True)
    assert evaluation.committed == [(2, 2)]
    evaluation.rescue()
    evaluation.evaluated.clear()
    evaluation.stop_at = None
    assert evaluation.run("worker-2").status == TaskStatus.SUCCEEDED
    assert evaluation.evaluated == [23, 2]
    assert evaluation.checkpoints.load_checkpoint(TASK) is None
    rows = evaluation.telemetry.records["diagnoses"]
    assert [row["attributes.attempt"] for row in rows] == [1, 1, 2, 2]

    # Execute the real windowed record query using the actual rows written by both workers.
    engine = create_engine("sqlite://")
    table = Table(
        "diagnoses",
        MetaData(),
        *(Column(key, Integer if key == "attributes.attempt" else String) for key in rows[0]),
        Column("space_id", String),
    )
    table.create(engine)
    records = DiagnosisRecordStore(SignozObClient("", engine=engine), None, table=table.name)

    def replace_records(rows):
        with engine.begin() as connection:
            connection.execute(delete(table))
            connection.execute(table.insert(), [row | {"space_id": "space"} for row in rows])

    def history():
        with sessions() as session:
            return [
                trace_run_history(
                    session,
                    records,
                    record_detail=record_detail_out,
                    space_uuid="space",
                    agent_uuid="agent",
                    trace_id=key,
                    receipts=[receipt],
                )[TASK]
                for key in keys
            ]

    # Give the stale tail record a separate UUID so the exact attempt check, rather
    # than logical UUID deduplication, is what rejects it.
    stale = deepcopy(rows[2])
    body = json.loads(stale["attributes.record.body"])
    body.update(uuid="uncommitted", attempt=1)
    stale.update(
        {
            "attributes.uuid": body["uuid"],
            "attributes.attempt": 1,
            "attributes.record.body": json.dumps(body),
        }
    )
    replace_records([*rows[:2], rows[3], stale])
    assert history()[2]["checks"][0] == {
        "diagnoser_uuid": "rule",
        "name": "Rule",
        "outcome": "unknown",
        "record_uuid": None,
    }
    replace_records([*rows, stale])
    recovered_history = history()
    assert [item["checks"][0]["outcome"] for item in recovered_history] == [
        "bad",
        "good",
        "bad",
        "good",
    ]
    for key, item in zip(keys, recovered_history, strict=True):
        assert item["status"] == "succeeded"
        detail = records.get_record(item["checks"][0]["record_uuid"])
        assert detail.target_id == key
        assert detail.verdict.value == item["checks"][0]["outcome"]

    # A provenance map whose digest no longer binds the authorized order cannot
    # supply an attempt for any check.
    with sessions.begin() as session:
        task = session.query(TaskModel).one()
        assert task.verified_prefix_attempts["attempts"] == [1, 1]
        task.verified_prefix_attempts = task.verified_prefix_attempts | {"inputs_digest": "0" * 64}
    assert all(item["checks"][0]["outcome"] == "unknown" for item in history())

    with sessions.begin() as session:
        session.execute(delete(TaskModel).where(TaskModel.uuid == TASK))
    baseline = Evaluation(sessions, monkeypatch)
    seed(sessions, frozen)
    assert baseline.run("worker-1", interval=2).status == TaskStatus.SUCCEEDED
    replace_records(baseline.telemetry.records["diagnoses"])
    assert recovered_history == history()
    engine.dispose()


def test_explicit_checkpoint_without_attempt_provenance_replays_full_selection(
    sessions, monkeypatch
):
    evaluation = Evaluation(sessions, monkeypatch)
    keys = KEYS[:4]
    frozen = snapshot(explicit=keys)
    frozen["job"]["spec"]["save_badcase_only"] = False
    seed(sessions, frozen)
    evaluation.stop_at = 3
    evaluation.run("worker-1", interval=2, expect_loss=True)
    with sessions.begin() as session:
        checkpoint = session.query(TaskCheckpointModel).one()
        state = dict(checkpoint.accumulator)
        del state["input_attempts"]
        checkpoint.accumulator = state

    evaluation.rescue()
    evaluation.evaluated.clear()
    evaluation.stop_at = None
    assert evaluation.run("worker-2").status == TaskStatus.SUCCEEDED
    assert evaluation.evaluated == [1, 2, 3, 4]
    assert evaluation.traces.explicit == keys
    assert evaluation.checkpoints.load_checkpoint(TASK) is None
    with sessions() as session:
        assert session.query(TaskModel).one().verified_prefix_attempts is None


def test_batch_does_not_commit_when_records_are_missing(sessions, monkeypatch):
    evaluation = Evaluation(sessions, monkeypatch)
    seed(sessions, snapshot(explicit=KEYS[20:30]))
    monkeypatch.setattr(diagnosis_record_store, "_RECORD_VISIBILITY_TIMEOUT_SECONDS", 0)
    # The writer accepts and flushes the queued records without making
    # any corresponding records visible for the current attempt.
    monkeypatch.setattr(evaluation.telemetry, "write_span", lambda *args, **kwargs: None)
    task = evaluation.run("worker-1")
    assert task.status == TaskStatus.FAILED
    assert "checkpoint diagnosis records are not visible" in task.msg
    assert evaluation.committed == []
    assert evaluation.checkpoints.load_checkpoint(TASK) is None


@pytest.mark.parametrize(
    ("field", "replacement", "reason"),
    [
        ("task_uuid", "different-task", "Task identity mismatch"),
        ("inputs_digest", "0" * 64, "ordered inputs mismatch"),
        ("snapshot_digest", "0" * 64, "frozen execution snapshot mismatch"),
        ("expires_at", EXPIRED, "expired"),
        ("completed_count", -1, "invalid progress"),
        ("completed_count", 101, "invalid progress"),
    ],
)
def test_invalid_checkpoint_rejected_before_processing_samples(
    sessions, monkeypatch, field, replacement, reason
):
    evaluation = Evaluation(sessions, monkeypatch)
    seed(sessions, snapshot())
    evaluation.stop_at = 11
    evaluation.run("worker-1", expect_loss=True)
    durable = evaluation.checkpoints.load_checkpoint(TASK)
    setattr(durable, field, replacement)
    monkeypatch.setattr(evaluation.checkpoints, "load_checkpoint", lambda _: durable)
    evaluation.rescue()
    evaluation.evaluated.clear()
    task = evaluation.run("worker-2")
    assert task.status == TaskStatus.FAILED
    assert f"deterministic checkpoint rejected: {reason}" in task.msg
    assert evaluation.evaluated == evaluation.traces.lightweight == evaluation.traces.hydrated == []


@pytest.mark.parametrize("change", ["input", "order", "snapshot"])
def test_changed_execution_is_rejected(sessions, monkeypatch, change):
    evaluation = Evaluation(sessions, monkeypatch)
    seed(sessions, snapshot())
    evaluation.stop_at = 11
    evaluation.run("worker-1", expect_loss=True)
    if change == "snapshot":
        changed = deepcopy(snapshot())
        changed["job"]["spec"]["save_badcase_only"] = False
        with sessions.begin() as session:
            session.execute(update(TaskModel).values(execution_snapshot=changed))
    else:
        changed = KEYS[1:] if change == "input" else list(reversed(KEYS))
        monkeypatch.setattr(Traces, "read_trace_target_ids", lambda *args: changed)
    evaluation.rescue()
    evaluation.evaluated.clear()
    task = evaluation.run("worker-2")
    assert task.status == TaskStatus.FAILED
    assert "checkpoint rejected" in task.msg
    assert evaluation.evaluated == evaluation.traces.lightweight == []


@pytest.mark.parametrize("mode", [DiagnoserMode.LLM, DiagnoserMode.RULE])
def test_only_opted_in_rule_mode_uses_checkpoints(sessions, monkeypatch, mode):
    evaluation = Evaluation(sessions, monkeypatch)
    frozen = snapshot()
    frozen["diagnosers"][0]["mode"] = mode.value
    if mode == DiagnoserMode.RULE:
        evaluation.rule.deterministic = False
    # Stub credential resolution/transport for the LLM path. Even an executor
    # marked deterministic must remain ineligible when used in LLM mode.
    monkeypatch.setitem(
        ExecutorRegistry._registry, (mode.value, "test_checkpoint_rule"), evaluation.rule
    )
    monkeypatch.setattr(Runner, "_runtime_spec", lambda _, diagnoser: diagnoser.spec)
    seed(sessions, frozen)
    assert evaluation.run("worker-1").status == TaskStatus.SUCCEEDED
    assert evaluation.evaluated == list(range(1, 101))
    assert evaluation.traces.legacy_reads == 1
    assert evaluation.committed == evaluation.confirmed == []
    assert evaluation.checkpoints.load_checkpoint(TASK) is None


@pytest.mark.parametrize("sessions", ["sqlite", "seekdb-or-oceanbase"], indirect=True)
def test_repository_fences_writes_and_reclaims_checkpoints(sessions):
    seed(sessions, {})
    store = TaskCheckpointTable(sessions, retention_days=30)
    with sessions() as session:
        tasks = TaskTable(session)
        assert tasks.cas_start_running(TASK, "worker-1")

        def save(worker, attempt, count):
            return store.save_checkpoint(
                TASK,
                worker_uuid=worker,
                attempt=attempt,
                completed_count=count,
                checkpoint_interval=10,
                inputs_digest="1" * 64,
                snapshot_digest="2" * 64,
                saved_records=0,
                accumulator={},
            )

        assert save("worker-1", 1, 10)
        first = store.load_checkpoint(TASK)
        assert first.expires_at - first.updated_at == timedelta(days=30)
        assert not save("stranger", 1, 20)
        assert not save("worker-1", 1, 10)
        tasks.reset_orphaned_by_worker("worker-1", max_task_attempts=2)
        assert not save("worker-1", 1, 20)
        assert tasks.cas_dispatch(TASK, "worker-2")
        assert tasks.cas_start_running(TASK, "worker-2")
        assert not save("worker-2", 2, 0)
        assert save("worker-2", 2, 20)
        assert not save("worker-1", 1, 30)
        assert not save("worker-1", 2, 30)
        assert not tasks.mark_failed(TASK, "worker-1", 1)
        newest = store.load_checkpoint(TASK)
        assert (newest.completed_count, newest.worker_uuid, newest.attempt) == (20, "worker-2", 2)
        assert newest.created_at == first.created_at
        assert store.cleanup_expired_checkpoints(batch_size=1) == 0
        with sessions.begin() as expiry:
            expiry.execute(update(TaskCheckpointModel).values(expires_at=EXPIRED))
        assert store.cleanup_expired_checkpoints(batch_size=1) == 1
        assert store.load_checkpoint(TASK) is None
        assert save("worker-2", 2, 30)
        tasks.reset_orphaned_by_worker("worker-2", max_task_attempts=2)
        assert tasks.get_by_uuid(TASK).status == TaskStatus.FAILED
        assert store.cleanup_expired_checkpoints(batch_size=1) == 1
        assert store.load_checkpoint(TASK) is None
