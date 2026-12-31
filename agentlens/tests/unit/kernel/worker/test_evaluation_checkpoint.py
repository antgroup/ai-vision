"""Resume deterministic evaluations after a Worker is lost.

Tasks live in a SQLite file so that separate Worker processes share them. Telemetry goes
through the production OTLP client and batch processor into a local JSON Lines file that
stands in for the collector and the telemetry store.
"""

import asyncio
import json
import multiprocessing
import signal
import time
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from sqlalchemy import create_engine, event, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.base import ApplicabilitySkipped, Executor, ExecutorFailure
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
    ModelConnectionStatus,
    TaskStatus,
    Verdict,
)
from agentlens.domain.execution_policy import bounded_diagnosis_execution_policy
from agentlens.domain.job import Job
from agentlens.infra.antcollector import HttpAntcollectorClient
from agentlens.infra.ob.models import Base, TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnoser_retirement import RetirementStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.execution_snapshot import build_execution_snapshot
from agentlens.service.task_stats_store import TaskStatsStore

TABLE = "agentlens_trace"
TASK = "task-1"
SCHEDULED_AT = datetime(2026, 12, 31, 12, 0, 0)
AUDIT = {"gmt_create": None, "gmt_modified": None, "creator": None, "modifier": None}
EVALUATED: list[int] = []
BEFORE_SAMPLE = SimpleNamespace(call=None)


class WorkerLost(BaseException):
    """Leaves the Runner without any terminal write, like a dead process."""


def sample(trace_id: str) -> int:
    return int(trace_id.removeprefix("trace-"))


def trace_ids(count: int) -> list[str]:
    return [f"trace-{number:03d}" for number in range(1, count + 1)]


@ExecutorRegistry.register("rule", "test_checkpoint_mixed")
class MixedRule(Executor):
    """Good, bad, failed and skipped outcomes that depend only on the sample."""

    def evaluate(self, trace) -> DiagnosisResult:
        number = sample(trace.trace_id)
        if BEFORE_SAMPLE.call is not None:
            BEFORE_SAMPLE.call(number)
        EVALUATED.append(number)
        if number % 7 == 0:
            raise ApplicabilitySkipped("not_applicable")
        if number % 11 == 0:
            raise ExecutorFailure("fixture_failure", f"sample {number} failed")
        bad = number % 5 == 0 and self.spec.get("prompt_version") != "all_good"
        return DiagnosisResult(
            metrics=[
                Metric(
                    name="quality",
                    verdict=Verdict.BAD if bad else Verdict.GOOD,
                    reason=f"sample {number}",
                )
            ],
            execution=Execution.succeeded(),
        )


class FileExporter(SpanExporter):
    def __init__(self, path, lose_batches=0):
        self.path = path
        self.lose_batches = lose_batches

    def export(self, spans):
        if self.lose_batches > 0:
            self.lose_batches -= 1
            return SpanExportResult.FAILURE
        with self.path.open("a") as output:
            for span in spans:
                started = datetime.fromtimestamp(span.start_time / 1e9).isoformat()
                row = {f"attributes.{key}": value for key, value in span.attributes.items()}
                row |= {"name": span.name, "period": started, "end_time_unix_nano": started}
                output.write(json.dumps(row) + "\n")
        return SpanExportResult.SUCCESS

    def force_flush(self, timeout_millis=30_000):
        return True


class Telemetry(InMemorySignozClient):
    """Source Traces plus every record exported to the file by any process."""

    def __init__(self, path, traces):
        super().__init__(defaultdict(list))
        self.path = path
        self.traces = traces

    def query(self, sql, **kwargs):
        lines = self.path.read_text().splitlines() if self.path.exists() else []
        self._tables[TABLE] = [json.loads(line) for line in lines]
        self._tables["trace"] = [
            {"trace_id": key, "agent_uuid": "A", "name": "turn"} for key in self.traces
        ]
        return super().query(sql, **kwargs)


def database(path):
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def add_concat(connection, _record):
        connection.create_function("concat", -1, lambda *parts: "".join(map(str, parts)))

    return engine


def definition(**overrides) -> Diagnoser:
    fields = {
        "uuid": "diagnoser-1",
        "type": DiagnoserType.BUILTIN,
        "mode": DiagnoserMode.RULE,
        "spec": {"executor": "test_checkpoint_mixed", "metrics": [{"name": "quality"}]},
    }
    return Diagnoser(
        **(fields | overrides),
        space_uuid="s",
        agent_uuid="A",
        name="checkpoint rule",
        description="",
        version="v1",
        **AUDIT,
    )


class World:
    def __init__(
        self,
        path,
        count=100,
        *,
        diagnosers=None,
        badcase_only=False,
        lose_batches=0,
        explicit=False,
    ):
        path.mkdir()
        self.path = path
        self.traces = trace_ids(count)
        self.lose_batches = lose_batches
        self.engine = database(path / "tasks.db")
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        Base.metadata.create_all(self.engine)
        diagnosers = diagnosers or [definition()]
        dataset = Dataset(
            uuid="dataset-1",
            space_uuid="s",
            agent_uuid="A",
            name="dataset",
            description="",
            type=DatasetType.SIGNOZ,
            spec={
                "runtime_type": "custom-runtime",
                "query": {"table": "trace", "where": "`agent_uuid` = 'A'"},
            },
            **AUDIT,
        )
        policy = None
        if explicit:
            dataset.spec["trace_selection"] = {"mode": "explicit", "trace_ids": self.traces}
            policy = bounded_diagnosis_execution_policy(self.traces)
        job = Job(
            uuid="job-1",
            space_uuid="s",
            agent_uuid="A",
            name="job",
            description="",
            trigger_type=JobTriggerType.MANUAL,
            schedule_cron=None,
            status=JobStatus.ENABLED,
            dataset_uuid=dataset.uuid,
            diagnoser_uuids=[d.uuid for d in diagnosers],
            spec={"save_badcase_only": badcase_only},
            **AUDIT,
        )
        connection = SimpleNamespace(
            uuid="connection-1",
            space_uuid="s",
            endpoint="https://example.test/v1",
            model_name="fixture",
            api_key="fixture",
            status=ModelConnectionStatus.AVAILABLE,
        )
        snapshot = build_execution_snapshot(
            job,
            dataset,
            diagnosers,
            model_connections={connection.uuid: connection},
            execution_policy=policy,
        )
        with self.sessions() as session:
            # SQLite only generates INTEGER keys, not the BIGINT keys of the shared schema.
            session.add(
                TaskModel(
                    id=1,
                    uuid=TASK,
                    job_uuid=job.uuid,
                    status=TaskStatus.PENDING.value,
                    scheduled_at=SCHEDULED_AT,
                    execution_snapshot=snapshot,
                )
            )
            session.commit()

    def run(self, worker):
        """Dispatch the pending Task and run it to its end or until the Worker is lost."""
        with self.sessions() as session:
            assert TaskTable(session).cas_dispatch(TASK, worker)
        EVALUATED.clear()
        run_worker(self.path, self.traces, worker, lose_batches=self.lose_batches)
        return list(EVALUATED)

    def lose_worker_after(self, completed, worker="worker-1"):
        def stop(number):
            if number > completed:
                raise WorkerLost

        BEFORE_SAMPLE.call = stop
        try:
            with pytest.raises(WorkerLost):
                self.run(worker)
        finally:
            BEFORE_SAMPLE.call = None

    def rescue(self, max_task_attempts=2):
        with self.sessions() as session:
            RescueLoop(
                task_table=TaskTable(session),
                # The liveness query needs MySQL date functions; no Worker is alive here.
                heartbeat_table=SimpleNamespace(list_alive=lambda _threshold: []),
                dispatch_timeout_sec=300,
                alive_threshold_sec=120,
                max_task_attempts=max_task_attempts,
            )._tick_sync()

    def task(self):
        with self.sessions() as session:
            return TaskTable(session).get_by_uuid(TASK)

    def checkpoint(self):
        with self.sessions() as session:
            return TaskTable(session).get_evaluation_checkpoint(TASK)

    def edit(self, **values):
        with self.sessions() as session:
            session.execute(update(TaskModel).where(TaskModel.uuid == TASK).values(**values))
            session.commit()

    def rows(self, name):
        rows = Telemetry(self.path / "telemetry.jsonl", []).query(f"SELECT * FROM `{TABLE}`")
        return [row for row in rows if row["name"] == name]

    def records(self):
        """Logical records as the product reads them, without execution timestamps."""
        reader = Telemetry(self.path / "telemetry.jsonl", self.traces)
        found = DiagnosisRecordStore(reader, None, table=TABLE).query_records(
            "job-1", task_uuid=TASK
        )
        assert len({record.uuid for record in found}) == len(found)
        return sorted(
            ({**asdict(record), "diagnosed_at": None} for record in found),
            key=lambda record: record["target_id"],
        )

    def published_stats(self):
        return [
            json.loads(row["attributes.record.body"])["stats"] for row in self.rows("task_stats")
        ]

    def outcome(self):
        task = self.task()
        return task.status, task.stats, self.published_stats(), self.records()


def run_worker(path, traces, worker, *, lose_batches=0):
    engine = database(path / "tasks.db")
    sessions = sessionmaker(engine, expire_on_commit=False)
    reader = Telemetry(path / "telemetry.jsonl", traces)
    writer = HttpAntcollectorClient(
        otlp_endpoint="http://collector.invalid",
        span_exporter=FileExporter(path / "telemetry.jsonl", lose_batches),
    )
    try:
        with sessions() as session:
            runner = Runner(
                task_table=TaskTable(session),
                job_table=None,
                dataset_table=None,
                diagnoser_table=None,
                trace_store=TraceStore(reader),
                record_store=DiagnosisRecordStore(reader, writer, table=TABLE),
                task_stats_store=TaskStatsStore(reader, writer, table=TABLE),
                self_uuid=worker,
            )
            asyncio.run(runner.run(TASK))
    finally:
        writer.close()
        engine.dispose()


def _process_worker(path, traces, marker):
    """Entry point of a Worker process that stalls once ``marker`` samples are complete."""

    def stall(number):
        if number > marker:
            (path / "stalled").touch()
            time.sleep(600)

    BEFORE_SAMPLE.call = stall
    run_worker(path, traces, "worker-1")


@pytest.fixture
def world(tmp_path, monkeypatch):
    # A disabled SDK exports nothing, so no record could be confirmed.
    monkeypatch.delenv("OTEL_SDK_DISABLED", raising=False)
    worlds = []

    def make(**kwargs):
        worlds.append(World(tmp_path / f"world-{len(worlds)}", **kwargs))
        return worlds[-1]

    yield make
    for made in worlds:
        made.engine.dispose()


@pytest.fixture
def no_visibility_wait(monkeypatch):
    monkeypatch.setitem(
        DiagnosisRecordStore.wait_unconfirmed.__kwdefaults__, "visibility_timeout_seconds", 0
    )


def test_killed_worker_process_resumes_at_sample_61(world):
    reference = world()
    assert reference.run("worker-0") == list(range(1, 101))

    interrupted = world()
    with interrupted.sessions() as session:
        assert TaskTable(session).cas_dispatch(TASK, "worker-1")
    process = multiprocessing.get_context("spawn").Process(
        target=_process_worker, args=(interrupted.path, interrupted.traces, 67)
    )
    process.start()
    try:
        deadline = time.monotonic() + 120
        while not (interrupted.path / "stalled").exists():
            assert process.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        process.kill()
        process.join()
    assert process.exitcode == -signal.SIGKILL
    assert (interrupted.task().status, interrupted.task().attempt) == (TaskStatus.RUNNING, 1)
    assert interrupted.checkpoint()["completed"] == 60

    interrupted.rescue()
    assert interrupted.run("worker-2") == list(range(61, 101))

    assert interrupted.task().attempt == 2
    assert interrupted.outcome() == reference.outcome()
    assert len(interrupted.published_stats()) == 1
    assert (
        interrupted.task().msg.splitlines()[-1].split("] ")[1]
        == (reference.task().msg.splitlines()[-1].split("] ")[1])
    )


@pytest.mark.parametrize("bad_samples", [True, False])
def test_sparse_records_do_not_change_checkpoints_or_totals(world, bad_samples):
    rule = definition()
    rule.spec["prompt_version"] = "some_bad" if bad_samples else "all_good"
    reference = world(diagnosers=[rule], badcase_only=True)
    interrupted = world(diagnosers=[rule], badcase_only=True)
    reference.run("worker-0")

    interrupted.lose_worker_after(67)
    assert interrupted.checkpoint()["completed"] == 60
    interrupted.rescue()
    assert interrupted.run("worker-2")[0] == 61

    assert interrupted.outcome() == reference.outcome()
    assert bool(interrupted.records()) == bad_samples
    # Sample 65 was exported by both attempts and is still one logical record.
    versions = [
        row["attributes.attempt"]
        for row in interrupted.rows("diagnosis_record")
        if row["attributes.target_id"] == "trace-065"
    ]
    assert versions == ([1, 2] if bad_samples else [])


def test_checkpoint_is_committed_after_every_ten_samples(world, monkeypatch):
    committed = []
    save = TaskTable.save_evaluation_checkpoint

    def observe(self, uuid, worker, attempt, checkpoint):
        saved = save(self, uuid, worker, attempt, checkpoint)
        committed.append((len(EVALUATED), checkpoint["completed"]))
        return saved

    monkeypatch.setattr(TaskTable, "save_evaluation_checkpoint", observe)
    target = world(count=95)
    target.run("worker-1")

    assert committed == [(count, count) for count in range(10, 91, 10)]
    assert target.task().status == TaskStatus.SUCCEEDED


def test_worker_lost_after_the_last_checkpoint_only_finishes_the_task(world, monkeypatch):
    reference = world(count=20)
    reference.run("worker-0")
    interrupted = world(count=20)

    def lose(*_args, **_kwargs):
        raise WorkerLost

    with monkeypatch.context() as patch:
        patch.setattr(TaskTable, "mark_succeeded", lose)
        with pytest.raises(WorkerLost):
            interrupted.run("worker-1")
    interrupted.rescue()

    assert interrupted.run("worker-2") == []
    assert interrupted.outcome() == reference.outcome()


def test_explicit_selection_is_evaluated_again_in_full(world, monkeypatch):
    """Trace history reads an explicit selection's records from the final attempt only."""

    def read(self, _spec, _trace_ids):
        return self.client.query("SELECT * FROM `trace`")

    def lose(*_args, **_kwargs):
        raise WorkerLost

    monkeypatch.setattr(TraceStore, "read_explicit_trace_rows", read)
    target = world(count=10, explicit=True)
    with monkeypatch.context() as patch:
        patch.setattr(TaskTable, "mark_succeeded", lose)
        with pytest.raises(WorkerLost):
            target.run("worker-1")
    target.rescue()

    assert target.run("worker-2") == list(range(1, 11))
    final = [r for r in target.rows("diagnosis_record") if r["attributes.attempt"] == 2]
    assert {r["attributes.uuid"] for r in final} == {r["uuid"] for r in target.records()}
    assert len(final) == 9


def test_custom_rule_circuit_breaker_continues_across_attempts(world, monkeypatch):
    """Failures 8-10 precede the checkpoint, so the breaker opens after sample 12."""
    code = (
        "def evaluate(trace):\n"
        "    if trace['trace_id'] >= 'trace-008':\n"
        "        raise ValueError('fixture')\n"
        "    return {'metrics': [{'name': 'quality', 'verdict': 'good'}]}\n"
    )
    rule = definition(
        type=DiagnoserType.CUSTOM, spec={"code": code, "metrics": [{"name": "quality"}]}
    )
    write = DiagnosisRecordStore.write_record
    reference = world(count=20, diagnosers=[rule])
    reference.run("worker-0")
    interrupted = world(count=20, diagnosers=[rule])

    def lose(self, record, **kwargs):
        if sample(record.target_id) == 12:
            raise WorkerLost
        return write(self, record, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(DiagnosisRecordStore, "write_record", lose)
        with pytest.raises(WorkerLost):
            interrupted.run("worker-1")
    interrupted.rescue()
    interrupted.run("worker-2")

    def codes(target):
        return [record["execution"]["code"] for record in target.records()]

    assert codes(interrupted) == codes(reference)
    assert codes(reference)[11:13] == ["rule_runtime_error", "circuit_breaker_open"]
    assert interrupted.task().stats == reference.task().stats


@pytest.mark.parametrize("mismatch", ["task", "inputs", "configuration", "format"])
def test_mismatched_checkpoint_is_rejected_and_evaluation_restarts(world, mismatch):
    target, reference = world(count=30), world(count=30)
    target.lose_worker_after(25)
    target.rescue()
    stored = target.checkpoint()
    assert stored["completed"] == 20
    if mismatch == "task":
        target.edit(evaluation_checkpoint={**stored, "task_uuid": "another-task"})
    elif mismatch == "format":
        target.edit(evaluation_checkpoint={**stored, "schema_version": 2})
    elif mismatch == "inputs":
        # A Trace that sorts after the completed prefix still changes the input set.
        for changed in (target, reference):
            changed.traces = [*changed.traces, "trace-031"]
    else:
        snapshot = target.task().execution_snapshot
        snapshot["job"]["spec"]["save_badcase_only"] = True
        for changed in (target, reference):
            changed.edit(execution_snapshot=snapshot)
    reference.run("worker-0")

    first = []
    BEFORE_SAMPLE.call = lambda _number: first or first.append(target.checkpoint() or "deleted")
    try:
        evaluated = target.run("worker-2")
    finally:
        BEFORE_SAMPLE.call = None

    assert first == ["deleted"]
    assert evaluated == [sample(key) for key in target.traces]
    if mismatch == "configuration":
        # Records the first attempt wrote under the other policy stay in telemetry.
        assert target.task().stats == reference.task().stats
    else:
        assert target.outcome() == reference.outcome()


def test_stale_worker_cannot_overwrite_newer_progress(world):
    """Worker 1 stalls long enough to be rescued, then continues beside its replacement."""
    target = world(count=60)
    newer = {}

    def replace(number):
        if number != 25:
            return
        target.rescue()
        with target.sessions() as session:
            tasks = TaskTable(session)
            assert tasks.cas_dispatch(TASK, "worker-2")
            assert tasks.cas_start_running(TASK, "worker-2")
            newer.update(target.checkpoint(), attempt=2, completed=40)
            assert tasks.save_evaluation_checkpoint(TASK, "worker-2", 2, newer)

    BEFORE_SAMPLE.call = replace
    try:
        evaluated = target.run("worker-1")
    finally:
        BEFORE_SAMPLE.call = None

    assert evaluated == list(range(1, 31))
    assert target.checkpoint() == newer
    task = target.task()
    assert (task.status, task.worker, task.attempt) == (TaskStatus.RUNNING, "worker-2", 2)
    assert target.published_stats() == []


@pytest.mark.parametrize(
    "owner",
    [
        {"worker": "worker-2"},
        {"attempt": 2},
        {"status": "pending"},
        {"status": "succeeded"},
    ],
)
def test_checkpoint_write_requires_the_running_attempt(world, owner):
    target = world(count=20)
    target.lose_worker_after(12)
    stored = target.checkpoint()
    target.edit(**owner)
    with target.sessions() as session:
        tasks = TaskTable(session)
        assert not tasks.save_evaluation_checkpoint(
            TASK, "worker-1", 1, {**stored, "completed": 20}
        )
        assert not tasks.save_evaluation_checkpoint(TASK, "worker-1", 1, None)
    assert target.checkpoint() == stored


def test_records_lost_behind_a_successful_flush_stay_replayable(world, no_visibility_wait):
    target = world(count=30, lose_batches=1)
    target.lose_worker_after(13)
    assert target.checkpoint() is None

    target.lose_batches = 0
    target.rescue()
    assert target.run("worker-2") == list(range(1, 31))
    assert len(target.records()) == 30 - 4


def test_unreadable_records_do_not_fail_or_stall_the_task(world, monkeypatch, no_visibility_wait):
    waits = []
    wait = DiagnosisRecordStore.wait_unconfirmed

    def observe(self, uuids, **kwargs):
        waits.append(len(uuids))
        return wait(self, uuids, **kwargs)

    monkeypatch.setattr(DiagnosisRecordStore, "wait_unconfirmed", observe)
    target = world(count=100, lose_batches=1000)
    target.run("worker-1")
    assert target.task().status == TaskStatus.SUCCEEDED
    assert len(waits) == 3


def test_checkpoint_storage_failure_does_not_fail_the_task(world, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OperationalError("UPDATE", {}, Exception("connection lost"))

    reference, target = world(count=20), world(count=20)
    reference.run("worker-0")
    monkeypatch.setattr(TaskTable, "save_evaluation_checkpoint", fail)
    target.run("worker-1")
    assert target.outcome() == reference.outcome()


@pytest.mark.parametrize("mixed", [False, True])
def test_model_judged_tasks_keep_restarting_from_the_first_sample(world, monkeypatch, mixed):
    judge = definition(
        uuid="diagnoser-2",
        type=DiagnoserType.CUSTOM,
        mode=DiagnoserMode.LLM,
        spec={
            "prompt": "Judge ${user_query}",
            "metrics": [{"name": "quality"}],
            "model_connection_uuid": "connection-1",
        },
    )
    create = ExecutorRegistry.create
    monkeypatch.setattr(
        ExecutorRegistry,
        "create",
        staticmethod(
            lambda mode, name, spec: MixedRule(spec) if mode == "llm" else create(mode, name, spec)
        ),
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("checkpoint storage used for a model-judged Task")

    monkeypatch.setattr(TaskTable, "save_evaluation_checkpoint", forbidden)
    target = world(count=30, diagnosers=[definition(), judge] if mixed else [judge])
    target.lose_worker_after(25)
    assert target.checkpoint() is None
    target.rescue()
    assert sorted(set(target.run("worker-2"))) == list(range(1, 31))
    assert target.task().status == TaskStatus.SUCCEEDED


def test_attempt_limit_still_ends_the_task_and_expires_its_checkpoint(world):
    target = world(count=40)
    target.lose_worker_after(15)
    target.rescue()
    assert target.task().status == TaskStatus.PENDING
    target.lose_worker_after(35, worker="worker-2")
    assert target.checkpoint()["attempt"] == 2
    target.rescue()

    assert (target.task().status, target.task().attempt) == (TaskStatus.FAILED, 2)
    with target.engine.connect() as connection:
        stored = connection.scalar(
            select(TaskModel.uuid).where(TaskModel.evaluation_checkpoint.is_(None))
        )
    assert stored == TASK


@pytest.mark.parametrize("ending", ["succeeded", "failed", "canceled", "restart", "dispatch"])
def test_terminal_transition_expires_the_checkpoint(world, ending):
    target = world(count=20)
    target.lose_worker_after(15)
    assert target.checkpoint() is not None
    with target.sessions() as session:
        tasks = TaskTable(session)
        if ending == "succeeded":
            assert tasks.mark_succeeded(TASK, "worker-1", 1)
        elif ending == "failed":
            assert tasks.mark_failed(TASK, "worker-1", 1)
        elif ending == "restart":
            assert tasks.reset_orphaned_by_worker("worker-1", max_task_attempts=1) == (0, 1)
    if ending == "canceled":
        target.rescue()
        with target.sessions() as session:
            assert TaskTable(session).cas_cancel(TASK)
    elif ending == "dispatch":
        target.edit(status="dispatched", gmt_modified=SCHEDULED_AT.replace(year=2020))
        target.rescue(max_task_attempts=1)
    assert target.task().status in {
        TaskStatus.SUCCEEDED,
        TaskStatus.FAILED,
        TaskStatus.CANCELED,
    }
    assert target.checkpoint() is None


def test_checkpoint_progress_does_not_change_retirement_task_identity(world):
    target = world(count=20)
    store = RetirementStore(target.sessions, environment_sha256="0" * 64)
    before = store.pool_census()
    target.edit(evaluation_checkpoint={"completed": 10}, gmt_modified=target.task().gmt_modified)
    assert store.pool_census() == before
