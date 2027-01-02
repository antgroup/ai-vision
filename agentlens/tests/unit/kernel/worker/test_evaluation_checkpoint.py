"""真实 Runner 和 Task 表，使用本地 SQLite、固定输入及内存遥测。"""

import json
import time
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from sqlalchemy.orm import sessionmaker

from agentlens.domain.enums import TaskStatus
from agentlens.domain.errors import ExternalUnavailable
from agentlens.infra.antcollector import HttpAntcollectorClient, InMemoryAntcollectorClient
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient, SignozQueryError
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.kernel.worker import runner
from agentlens.service import diagnosis_record_store
from agentlens.service.diagnosis_record_store import (
    DiagnosisRecordStore,
    _dedup_latest,
    _dict_from_record,
    _record_from_row,
)
from agentlens.service.execution_snapshot import build_execution_snapshot
from tests.unit.diagnoser.projection_factory import projection_from_dict
from tests.unit.diagnoser.test_rule_identity_v3 import existing, task_inputs


class WorkerLost(BaseException):
    """模拟进程丢失，绕过正常异常处理和终态写入。"""


@pytest.fixture
def world(monkeypatch):
    engine = sa.create_engine("sqlite://")
    with engine.connect() as connection:
        connection.connection.driver_connection.create_function("concat", -1, lambda *v: "".join(v))
    metadata = sa.MetaData()
    table = TaskModel.__table__.to_metadata(metadata)
    table.c.id.type = sa.Integer()
    metadata.create_all(engine)
    session = sessionmaker(engine, expire_on_commit=False)
    data = SimpleNamespace(
        session=session,
        ids=[f"trace-{i:03}" for i in range(1, 101)],
        calls=[],
        commits=[],
        terminal=[],
        interrupt=None,
        changed=None,
    )

    def project(trace):
        n = int(trace.trace_id.split("-")[1])
        if data.interrupt == n:
            raise WorkerLost()
        data.calls.append(n)
        return replace(
            trace,
            projection=projection_from_dict(
                {
                    "runtime_type": "custom-runtime",
                    "timestamp": "2026-12-01T12:00:00",
                    "outcome": {"total_latency_ms": n % 5},
                }
            ),
        )

    monkeypatch.setattr(runner, "project_trace", project)

    class Samples:
        def read_trace_targets(self, *args):
            return list(data.ids), [{"trace_id": k} for k in data.ids]

        def read_trace_spans_batch_range(self, spec, keys, start, end):
            return [
                {"trace_id": k, "span_id": k, "value": "sensitive" if k != data.changed else "new"}
                for k in keys
            ]

    def start(*, sparse=True, budget=3):
        rule = existing("total_latency", version="3.0.0")
        rule.spec["latency_budget_ms"] = budget
        job, dataset = task_inputs(rule)
        dataset.spec["query"] = {"table": "traces", "group_batch_size": 3}
        job.spec["save_badcase_only"] = sparse
        snapshot = build_execution_snapshot(job, dataset, [rule])
        with session.begin() as db:
            db.execute(sa.delete(TaskModel))
            db.add(
                TaskModel(
                    uuid="task",
                    job_uuid="job",
                    worker="one",
                    status="dispatched",
                    scheduled_at=datetime(2026, 12, 1, 12),
                    execution_snapshot=snapshot,
                )
            )
        storage = {}
        data.reader = InMemorySignozClient(storage)
        data.writer = data.sink = InMemoryAntcollectorClient(storage)
        data.calls.clear()
        data.commits.clear()
        data.terminal.clear()

    def run(worker="one", task_uuid="task"):
        with session() as db:
            tasks = TaskTable(db)
            commit = tasks.save_evaluation_checkpoint

            def log_commit(task, worker, checkpoint):
                commit(task, worker, checkpoint)
                data.commits.append(checkpoint["completed"])

            tasks.save_evaluation_checkpoint = log_commit
            runner.Runner(
                task_table=tasks,
                job_table=None,
                dataset_table=None,
                diagnoser_table=None,
                trace_store=Samples(),
                record_store=DiagnosisRecordStore(data.reader, data.writer, table="records"),
                task_stats_store=SimpleNamespace(
                    is_native_window_table=lambda _: False,
                    write_terminal_snapshots=lambda **kw: data.terminal.append(kw),
                ),
                self_uuid=worker,
                session_factory=session,
            )._run_sync(task_uuid)

    def task(task_uuid="task"):
        with session() as db:
            return TaskTable(db).get_by_uuid(task_uuid)

    def rescue():
        with session() as db:
            tasks = TaskTable(db)
            assert tasks.reset_orphaned_by_worker("one") == (1, 0)
            assert tasks.cas_dispatch("task", "two")
        data.interrupt = None

    data.start, data.run, data.task, data.rescue = start, run, task, rescue
    yield data
    engine.dispose()


def logical_records(sink):
    rows = {}
    versions = [_record_from_row(row) for row in sink.records.get("records", [])]
    for latest in _dedup_latest(versions):
        item = _dict_from_record(latest)
        item.pop("diagnosed_at")
        rows[item["uuid"]] = item
    return rows


@pytest.mark.parametrize(
    ("sparse", "budget", "count"), [(False, 3, 100), (True, 3, 20), (True, 5, 0)]
)
def test_replacement_resumes_at_61(world, sparse, budget, count):
    world.start(sparse=sparse, budget=budget)
    world.run()
    baseline = world.task()
    assert baseline.status == TaskStatus.SUCCEEDED, baseline.msg
    records = logical_records(world.sink)
    assert len(records) == count

    world.start(sparse=sparse, budget=budget)
    world.interrupt = 68
    with pytest.raises(WorkerLost):
        world.run()
    assert world.calls == list(range(1, 68))
    assert world.commits == [10, 20, 30, 40, 50, 60]
    assert world.terminal == []
    checkpoint = world.task().evaluation_checkpoint
    assert checkpoint["completed"] == 60
    assert "sensitive" not in json.dumps(checkpoint)
    world.rescue()
    assert world.task().evaluation_checkpoint == checkpoint
    world.run("two")
    completed = world.task()
    assert completed.status == TaskStatus.SUCCEEDED, completed.msg
    assert world.calls[67:] == list(range(61, 101))
    assert world.commits == list(range(10, 101, 10))
    assert completed.stats == baseline.stats == world.terminal[0]["stats"]
    assert len(world.terminal) == 1 and completed.attempt == world.terminal[0]["attempt"] == 2
    assert completed.evaluation_checkpoint is None
    assert logical_records(world.sink) == records
    assert f"saved_records={count}" in completed.msg
    print(
        f"interrupted={world.calls[66]} checkpoint={checkpoint['completed']} "
        f"resumed={world.calls[67]} logical_records={len(records)} stats_equal=True"
    )


def interrupt(world, at=68):
    world.start()
    world.interrupt = at
    with pytest.raises(WorkerLost):
        world.run()
    return world.task()


@pytest.mark.parametrize(
    "change", ["prefix", "suffix", "order", "shorter", "snapshot", "other_task", "corrupt"]
)
def test_mismatch_fails_before_resuming(world, change):
    old = interrupt(world)
    world.rescue()
    if change in ("prefix", "suffix"):
        world.changed = "trace-001" if change == "prefix" else "trace-100"
    elif change == "order":
        world.ids.reverse()
    elif change == "shorter":
        world.ids.pop()
    else:
        with world.session.begin() as db:
            row = db.scalar(sa.select(TaskModel))
            if change == "snapshot":
                revised = deepcopy(row.execution_snapshot)
                revised["job"]["spec"]["save_badcase_only"] = False
                row.execution_snapshot = revised
            elif change == "other_task":
                row.uuid = "different-task"
            else:
                row.evaluation_checkpoint = {**old.evaluation_checkpoint, "completed": 70}
    task_uuid = "different-task" if change == "other_task" else "task"
    world.run("two", task_uuid)
    task = world.task(task_uuid)
    assert task.status == TaskStatus.FAILED and task.evaluation_checkpoint is None
    assert "mismatched evaluation checkpoint" in task.msg and "sensitive" not in task.msg
    assert world.calls == list(range(1, 68))


def test_old_worker_and_old_prefix_cannot_overwrite_progress(world):
    old = interrupt(world, at=38)
    world.rescue()
    world.interrupt = 58
    with pytest.raises(WorkerLost):
        world.run("two")
    current = world.task()
    assert current.attempt == 2 and current.evaluation_checkpoint["completed"] == 50
    with world.session() as db:
        for task, worker in (
            (old, "one"),
            (current, "two"),
            (replace(current, attempt=1), "two"),
            (replace(current, evaluation_checkpoint=old.evaluation_checkpoint), "two"),
        ):
            with pytest.raises(RuntimeError, match="commit rejected"):
                TaskTable(db).save_evaluation_checkpoint(task, worker, old.evaluation_checkpoint)
    assert world.task().evaluation_checkpoint == current.evaluation_checkpoint
    with world.session() as db:
        assert TaskTable(db).reset_orphaned_by_worker("two", max_task_attempts=2) == (0, 1)
    assert world.task().status == TaskStatus.FAILED
    assert world.task().evaluation_checkpoint is None


def test_cancel_discards_progress(world):
    interrupt(world, at=11)
    world.rescue()
    with world.session() as db:
        assert TaskTable(db).cas_cancel("task")
    assert world.task().evaluation_checkpoint is None


def test_record_flush_failure_cannot_advance_progress(world, monkeypatch):
    world.start(sparse=False)
    outcomes = iter([True, False])
    monkeypatch.setattr(world.sink, "force_flush", lambda: next(outcomes))
    world.run()
    assert world.task().status == TaskStatus.FAILED
    assert "flush failed" in world.task().msg
    assert world.commits == [10]
    assert not world.task().stats["source_complete"]
    assert world.task().evaluation_checkpoint is None


def test_failed_checkpoint_rolls_back_before_terminal_write(world):
    world.start()

    def fail_checkpoint(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE agentlens_task SET evaluation_checkpoint="):
            raise RuntimeError("private SQL payload")

    with world.session() as db:
        event_target = db.get_bind()
    sa.event.listen(event_target, "before_cursor_execute", fail_checkpoint)
    try:
        world.run()
    finally:
        sa.event.remove(event_target, "before_cursor_execute", fail_checkpoint)
    task = world.task()
    assert task.status == TaskStatus.FAILED
    assert "commit rejected" in task.msg and "private" not in task.msg
    assert world.commits == [] and task.evaluation_checkpoint is None


def test_skipped_and_partial_final_batch(world, monkeypatch):
    from agentlens.diagnoser.base import PreEvaluateDecision
    from agentlens.diagnoser.executors.rule.builtin.common.total_latency import TotalLatencyExecutor

    monkeypatch.setattr(
        TotalLatencyExecutor,
        "pre_evaluate",
        lambda self, value: PreEvaluateDecision.skip("not_applicable"),
    )
    world.start()
    world.ids = world.ids[:23]
    world.run()
    assert world.task().status == TaskStatus.SUCCEEDED
    assert world.commits == [10, 20] and world.calls == []
    assert world.task().stats["skip_reasons"]["managed"] == {"not_applicable": 23}
    assert not logical_records(world.sink)


def test_loss_after_last_checkpoint_only_finalizes_once(world, monkeypatch):
    world.start()
    finalize = TaskTable.mark_succeeded

    def lose_worker(*args, **kwargs):
        raise WorkerLost()

    monkeypatch.setattr(TaskTable, "mark_succeeded", lose_worker)
    with pytest.raises(WorkerLost):
        world.run()
    assert world.task().evaluation_checkpoint["completed"] == 100
    monkeypatch.setattr(TaskTable, "mark_succeeded", finalize)
    world.rescue()
    world.run("two")
    assert world.calls == list(range(1, 101))
    assert len(world.terminal) == 1
    assert world.task().status == TaskStatus.SUCCEEDED


def test_source_change_during_run_aborts_before_next_batch(world, monkeypatch):
    world.start()
    commit = TaskTable.save_evaluation_checkpoint

    def change_after_commit(*args, **kwargs):
        commit(*args, **kwargs)
        world.changed = "trace-017"

    monkeypatch.setattr(TaskTable, "save_evaluation_checkpoint", change_after_commit)
    world.run()
    assert world.task().status == TaskStatus.FAILED
    assert world.calls == list(range(1, 11)) and world.commits == [10]
    assert "evaluation inputs changed" in world.task().msg


def test_failed_export_successful_flush_replays_unconfirmed_batch(world, monkeypatch):
    world.start(sparse=False)
    exported = []
    flushed = []

    class DropFirstBatch(SpanExporter):
        def export(self, spans):
            dropped = not exported
            exported.extend(span.attributes["uuid"] for span in spans)
            if dropped:
                return SpanExportResult.FAILURE
            for span in spans:
                attributes = dict(span.attributes)
                body = json.loads(attributes.pop("record.body"))
                world.sink.write_span("records", span.name, attributes, body)
            return SpanExportResult.SUCCESS

        def force_flush(self, timeout_millis):
            flushed.append(True)
            return True

    def lose_before_retry(_seconds):
        raise WorkerLost()

    # 数据库 CI 默认禁用 SDK。只在构造本地测试导出器时启用，其他组件仍沿用原环境。
    with monkeypatch.context() as local:
        local.delenv("OTEL_SDK_DISABLED", raising=False)
        world.writer = HttpAntcollectorClient(
            "http://localhost/unused", span_exporter=DropFirstBatch()
        )
    try:
        world.interrupt = 11
        with monkeypatch.context() as patch:
            patch.setattr(
                diagnosis_record_store,
                "time",
                SimpleNamespace(monotonic=time.monotonic, sleep=lose_before_retry),
            )
            with pytest.raises(WorkerLost):
                world.run()
        assert world.calls == list(range(1, 11))
        assert len(exported) == 10 and flushed == [True]
        assert logical_records(world.sink) == {}
        assert world.commits == [] and world.task().evaluation_checkpoint is None
        world.rescue()
        world.run("two")
        assert world.task().status == TaskStatus.SUCCEEDED
        assert world.calls[10:] == list(range(1, 101))
        assert len(logical_records(world.sink)) == 100
        assert exported[:10] == exported[10:20]
        assert world.commits == list(range(10, 101, 10))
    finally:
        world.writer.close()


@pytest.mark.parametrize("fault", ["attempt", "task", "duplicate", "missing"])
def test_partial_delivery_must_match_each_expected_record(world, monkeypatch, fault):
    world.start(sparse=False)
    monkeypatch.setattr(diagnosis_record_store, "_RECORD_VISIBILITY_TIMEOUT_SECONDS", 0)

    def corrupt_one_row():
        rows = world.sink.records["records"]
        if fault == "attempt":
            rows[-1]["attributes.attempt"] = 0
        elif fault == "task":
            rows[-1]["attributes.task_uuid"] = "other"
        elif fault == "duplicate":
            rows[-1] = rows[0]
        else:
            rows.pop()
        return True

    monkeypatch.setattr(world.sink, "force_flush", corrupt_one_row)
    world.run()
    assert world.task().status == TaskStatus.FAILED
    assert "visibility" in world.task().msg
    assert world.commits == [] and world.task().evaluation_checkpoint is None
    assert not world.task().stats["source_complete"]


def test_delayed_visibility_retries_query_without_reexport(world, monkeypatch):
    world.start(sparse=False)
    world.ids = world.ids[:13]
    calls = []
    read = world.reader.query

    def eventual(sql, **kwargs):
        calls.append(sql)
        return [] if len(calls) == 1 else read(sql, **kwargs)

    monkeypatch.setattr(world.reader, "query", eventual)
    monkeypatch.setattr(diagnosis_record_store, "_RECORD_VISIBILITY_POLL_INTERVAL_SECONDS", 0)
    world.run()
    assert world.task().status == TaskStatus.SUCCEEDED and world.commits == [10]
    assert len(calls) == 3 and len(world.sink.records["records"]) == 13


def test_no_records_needs_no_delivery_check(world, monkeypatch):
    world.start(sparse=True, budget=5)
    monkeypatch.setattr(world.sink, "force_flush", lambda: pytest.fail("unexpected flush"))
    monkeypatch.setattr(world.reader, "query", lambda *a, **k: pytest.fail("unexpected read"))
    world.run()
    assert world.commits == list(range(10, 101, 10))
    assert world.task().status == TaskStatus.SUCCEEDED


def test_query_error_stops_before_checkpoint_without_publishing_query(world, monkeypatch):
    world.start(sparse=False)

    def fail(*args, **kwargs):
        raise SignozQueryError("private telemetry")

    monkeypatch.setattr(world.reader, "query", fail)
    world.run()
    assert world.task().status == TaskStatus.FAILED and world.commits == []
    assert "visibility check failed" in world.task().msg and "private" not in world.task().msg


def test_visibility_query_uses_current_tenant_task_attempt_and_id(monkeypatch):
    engine = sa.create_engine("sqlite://")
    dialect = SignozObDialect(org_id="tenant")
    reader = SignozObClient("", engine=engine)
    records = DiagnosisRecordStore(
        reader, InMemoryAntcollectorClient(), table="records", dialect=dialect
    )
    started = datetime.now()
    monkeypatch.setattr(diagnosis_record_store, "_RECORD_VISIBILITY_TIMEOUT_SECONDS", 0)

    def add(org, task, attempt, uuid):
        with engine.begin() as db:
            db.exec_driver_sql(
                "INSERT INTO records VALUES (?, ?, ?, ?)",
                (
                    org,
                    "diagnosis_record",
                    dialect.period_value(started.isoformat()),
                    json.dumps({"task_uuid": task, "attempt": attempt, "uuid": uuid}),
                ),
            )

    def confirm():
        records.confirm_checkpoint_records(
            task_uuid="task", attempt=2, started_at=started, expected={"a", "b"}
        )

    try:
        with engine.begin() as db:
            db.connection.driver_connection.create_function("JSON_UNQUOTE", 1, str)
            db.exec_driver_sql("CREATE TABLE records (org_id, span_name, timestamp, attributes)")
        add("tenant", "task", 2, "a")
        add("tenant", "task", 2, "a")
        add("tenant", "task", 1, "b")
        add("tenant", "other", 2, "b")
        add("other", "task", 2, "b")
        with pytest.raises(ExternalUnavailable, match="visibility timeout"):
            confirm()
        add("tenant", "task", 2, "b")
        confirm()
    finally:
        reader.close()
