"""Exercise the HTTP Worker with real Task transactions and synthetic Trace/OTLP stores."""

import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta
from threading import Event

import pytest
from httpx import ASGITransport, AsyncClient
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agentlens.diagnoser.base import PreEvaluateDecision
from agentlens.diagnoser.executors.rule.builtin.common.tool_success import ToolSuccessExecutor
from agentlens.diagnoser.executors.rule.builtin.common.total_latency import TotalLatencyExecutor
from agentlens.domain.diagnosis_record import DiagnosisResult, Execution, Metric
from agentlens.domain.enums import DiagnoserMode, DiagnoserType, TaskStatus, Verdict
from agentlens.infra.antcollector.client import HttpAntcollectorClient, InMemoryAntcollectorClient
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.heartbeat_table import HeartbeatTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.dialect import FlatColumnDialect
from agentlens.kernel.master.rescue_loop import RescueLoop
from agentlens.kernel.worker.checkpoint import deterministic_rules
from agentlens.kernel.worker.runner import _RunAcc
from agentlens.service.datasource.signoz import TraceStore
from agentlens.web import deps
from agentlens.web.routes import internal
from tests.unit.diagnoser.test_rule_identity_v3 import existing, task_inputs


def _seed(session, source, save_badcase_only, size=100):
    latency = existing("total_latency", version="3.0.0", uuid="latency", name="Latency")
    latency.spec["latency_budget_ms"] = 50
    tools = existing("tool_success", version="3.0.0", uuid="tools", name="Tools")
    job, dataset = task_inputs(latency)
    job.diagnoser_uuids.append(tools.uuid)
    job.spec["save_badcase_only"] = save_badcase_only
    dataset.spec.update(
        runtime_type="langchain",
        scope_type="space",
        space_column="space_id",
        space_filter=job.space_uuid,
        agent_product_column="agent_product",
        agent_product_filter="product",
        query={"table": "samples", "limit": 120, "group_batch_size": 7},
    )
    DiagnoserTable(session).insert(latency)
    DiagnoserTable(session).insert(tools)
    DatasetTable(session).insert(dataset)
    JobTable(session).insert(job)
    start = int((datetime.now() - timedelta(hours=2)).timestamp()) * 10**9
    source.seed(
        "samples",
        [
            {
                "space_id": job.space_uuid,
                "agent_product": "product",
                "trace_id": f"t{i:03}",
                "span_id": "root",
                "name": "AGENT",
                "start_time_unix_nano": start + i * 10**9,
                "end_time_unix_nano": start + i * 10**9 + (100 if i % 13 == 0 else 15) * 10**6,
                "attributes.aivision.request.input": "private synthetic input",
            }
            for i in range(1, size + 1)
        ],
    )
    return job


async def _trigger(client, job):
    response = await client.post(f"/api/v1/job/{job.uuid}/trigger")
    assert response.status_code == 202, response.text
    return response.json()["task_uuid"]


async def _execute(client, session, task_id, worker):
    with pytest.MonkeyPatch.context() as env:
        env.setenv("AGENTLENS_HOSTNAME", worker)
        deps.get_settings.cache_clear()
        assert TaskTable(session).cas_dispatch(task_id, deps.get_settings().instance_uuid)
        response = await client.post(
            "/internal/execute", json={"task_uuid": task_id, "fenced_token": 1}
        )
        assert response.status_code == 202
        await internal.drain_execute_tasks()
        deps.get_settings.cache_clear()
    session.expire_all()
    return TaskTable(session).get_by_uuid(task_id)


def _progress(session, task_id):
    return session.scalar(select(TaskModel.evaluation_checkpoint).where(TaskModel.uuid == task_id))


def _outputs(source, task_id):
    records, totals = [], []
    for row in source._tables[deps.get_settings().diagnosis_record_table]:
        if row["attributes.task_uuid"] != task_id:
            continue
        body = json.loads(row["attributes.record.body"])
        if row["name"] == "diagnosis_record":
            # Compare every business field across two distinct Task identities.
            for key in ("uuid", "task_uuid", "diagnosed_at", "attempt"):
                del body[key]
            records.append(body)
        else:
            assert row["name"] == "task_stats"
            assert body["status"] == "succeeded"
            totals.append(body["stats"])
    return records, totals


@pytest.fixture
async def worker_client(app, api_token):
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker",
        headers={"x-antmonitor-token": api_token},
    ) as client:
        yield client


def _interrupt(monkeypatch, after):
    completed = []
    real_skip = _RunAcc.record_skip

    def interrupt_after_last_rule(self, diagnoser_uuid, *args, **kwargs):
        code = real_skip(self, diagnoser_uuid, *args, **kwargs)
        if diagnoser_uuid == "tools":
            completed.append(kwargs["trace_id"])
            if len(completed) == after:
                raise asyncio.CancelledError
        return code

    monkeypatch.setattr(_RunAcc, "record_skip", interrupt_after_last_rule)
    return completed


@pytest.mark.parametrize("sparse", [False, True])
async def test_rescue_resumes_after_sixty_completed_inputs(
    worker_client, session, engine, signoz_inmem, monkeypatch, sparse
):
    job = _seed(session, signoz_inmem, sparse)
    reference = await _trigger(worker_client, job)
    clean = await _execute(worker_client, session, reference, "reference")
    assert clean.status == TaskStatus.SUCCEEDED, clean.msg
    records, totals = _outputs(signoz_inmem, reference)
    assert len(records) == (7 if sparse else 100)
    assert totals == [clean.stats]
    assert clean.stats["diagnosers"]["tools"]["tool_success_rate"]["skipped"] == 100

    task_id = await _trigger(worker_client, job)
    completed = _interrupt(monkeypatch, after=67)
    committed = []
    fence = TaskTable.fence_evaluation_batch

    def read_committed(table, task, worker, *, checkpoint=None):
        result = fence(table, task, worker, checkpoint=checkpoint)
        if checkpoint is not None:
            with Session(engine) as reader:
                durable = _progress(reader, task_id)
                committed.append(
                    (durable["attempt"], durable["completed"], durable["saved_records"])
                )
        return result

    monkeypatch.setattr(TaskTable, "fence_evaluation_batch", read_committed)
    interrupted = await _execute(worker_client, session, task_id, "lost")
    assert interrupted.status == TaskStatus.RUNNING, interrupted.msg
    assert interrupted.worker == "lost/127.0.0.1"
    assert completed == [f"t{i:03}" for i in range(1, 68)]
    assert interrupted.stats is None
    prefix, published = _outputs(signoz_inmem, task_id)
    assert prefix == [r for r in records if r["target_id"] <= "t060"]
    assert published == []
    checkpoint = _progress(session, task_id)
    assert checkpoint["completed"] == 60
    assert checkpoint["saved_records"] == len(prefix)
    assert "private synthetic input" not in json.dumps(checkpoint)
    response = await worker_client.get(f"/api/v1/task/{task_id}")
    assert response.status_code == 200
    assert response.json()["stats"] is None
    assert "checkpoint" not in response.text
    await RescueLoop(
        task_table=TaskTable(session),
        heartbeat_table=HeartbeatTable(session),
        dispatch_timeout_sec=60,
        alive_threshold_sec=30,
    ).tick()
    assert _progress(session, task_id) == checkpoint
    resumed = await _execute(worker_client, session, task_id, "replacement")
    assert resumed.status == TaskStatus.SUCCEEDED, resumed.msg
    assert resumed.attempt == 2
    assert resumed.worker == "replacement/127.0.0.1"
    assert completed[67:] == [f"t{i:03}" for i in range(61, 101)]
    assert committed == [
        (1 if i <= 60 else 2, i, i // 13 if sparse else i) for i in range(10, 101, 10)
    ]
    assert resumed.stats == clean.stats
    assert f"saved_records={len(records)}" in resumed.msg
    assert _outputs(signoz_inmem, task_id) == (records, totals)
    assert _progress(session, task_id) is None


async def test_stats_only_batches_restart_and_finish_a_short_tail(
    worker_client, session, signoz_inmem, monkeypatch
):
    job = _seed(session, signoz_inmem, False, size=23)
    calls = []

    def final(self, value):
        calls.append(value.target_id)
        return PreEvaluateDecision.final(
            DiagnosisResult(
                metrics=[Metric("latency_decomposition", Verdict.GOOD)],
                execution=Execution.succeeded(),
            )
        )

    monkeypatch.setattr(TotalLatencyExecutor, "pre_evaluate", final)
    monkeypatch.setattr(
        ToolSuccessExecutor, "pre_evaluate", lambda *_: PreEvaluateDecision.skip("other")
    )
    monkeypatch.setattr(
        TraceStore, "read_trace_spans_batch_range", lambda *_: pytest.fail("unexpected hydration")
    )
    task_id = await _trigger(worker_client, job)
    completed = _interrupt(monkeypatch, after=16)
    first = await _execute(worker_client, session, task_id, "restart")
    checkpoint = _progress(session, task_id)
    assert checkpoint["completed"] == 10 and checkpoint["saved_records"] == 0
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    calls.clear()
    resumed = await _execute(worker_client, session, task_id, "restart")
    assert resumed.status == TaskStatus.SUCCEEDED, resumed.msg
    assert calls == completed[16:] == [f"t{i:03}" for i in range(11, 24)]
    assert resumed.stats["source"] == {"total": 23, "invalid": 0, "projection_failed": 0}
    assert resumed.stats["diagnosers"]["latency"]["latency_decomposition"]["good"] == 23
    assert resumed.stats["skip_reasons"] == {"tools": {"other": 23}}
    assert _outputs(signoz_inmem, task_id) == ([], [resumed.stats])


async def test_recovery_restores_incomplete_source_and_multiple_records_per_target(
    worker_client, session, signoz_inmem, monkeypatch
):
    job = _seed(session, signoz_inmem, False, size=24)
    extra = existing("total_latency", version="3.0.0", uuid="extra", name="Other latency")
    DiagnoserTable(session).insert(extra)
    JobTable(session).update_by_uuid(
        job.uuid, {"diagnoser_uuids": [extra.uuid, *job.diagnoser_uuids]}
    )
    signoz_inmem._tables["samples"][2]["parent_span_id"] = "missing-root"
    hydrate = TraceStore.read_trace_spans_batch_range

    def missing_span(self, *args):
        return [r for r in hydrate(self, *args) if r["trace_id"] != "t002"]

    monkeypatch.setattr(TraceStore, "read_trace_spans_batch_range", missing_span)
    task_id = await _trigger(worker_client, job)
    _interrupt(monkeypatch, after=12)
    first = await _execute(worker_client, session, task_id, "lost")
    checkpoint = _progress(session, task_id)
    assert checkpoint["completed"] == 10 and checkpoint["saved_records"] == 22
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    final = await _execute(worker_client, session, task_id, "replacement")
    assert final.status == TaskStatus.SUCCEEDED, final.msg
    assert final.stats["source"] == {"total": 24, "invalid": 1, "projection_failed": 1}
    assert final.stats["source_complete"] is False
    assert final.stats["diagnosers"]["tools"]["tool_success_rate"]["skipped"] == 22
    records, totals = _outputs(signoz_inmem, task_id)
    assert len(records) == 50
    assert totals == [final.stats]


@pytest.mark.parametrize(
    "change", ["task", "snapshot", "missing", "order", "content", "suffix", "org", "corrupt"]
)
async def test_rejects_changed_recovery_inputs_before_any_new_rule(
    worker_client, session, signoz_inmem, monkeypatch, change
):
    job = _seed(session, signoz_inmem, False, size=21)
    task_id = await _trigger(worker_client, job)
    # Model the actual lightweight SQL projection, even with the in-memory SQL adapter.
    read = TraceStore.read_trace_targets
    reverse = False

    def lightweight(self, *args):
        keys, rows = read(self, *args)
        return (keys[::-1] if reverse else keys), [
            {k: row[k] for k in ("trace_id", "name", "start_time_unix_nano")} for row in rows
        ]

    monkeypatch.setattr(TraceStore, "read_trace_targets", lightweight)
    completed = _interrupt(monkeypatch, after=11)
    first = await _execute(worker_client, session, task_id, "worker")
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    existing_records, _ = _outputs(signoz_inmem, task_id)
    assert len(existing_records) == 10
    row = session.scalar(select(TaskModel).where(TaskModel.uuid == task_id))
    if change == "task":
        row.evaluation_checkpoint = {**row.evaluation_checkpoint, "task_uuid": "other"}
    elif change == "snapshot":
        snapshot = deepcopy(row.execution_snapshot)
        snapshot["diagnosers"][0]["spec"]["latency_budget_ms"] = 45
        row.execution_snapshot = snapshot
    elif change == "missing":
        signoz_inmem._tables["samples"].pop()
    elif change == "order":
        reverse = True
    elif change == "content":
        signoz_inmem._tables["samples"][3]["end_time_unix_nano"] += 10**9
    elif change == "suffix":
        signoz_inmem._tables["samples"][-1]["end_time_unix_nano"] += 10**9
    elif change == "org":
        monkeypatch.setattr(FlatColumnDialect, "org_id", "different-org", raising=False)
    else:
        row.evaluation_checkpoint = {**row.evaluation_checkpoint, "saved_records": 123}
    session.commit()
    failed = await _execute(worker_client, session, task_id, "next")
    assert failed.status == TaskStatus.FAILED
    assert "checkpoint" in failed.msg and "private synthetic input" not in failed.msg
    assert failed.stats["diagnosers"] == {}
    assert len(completed) == 11
    assert _progress(session, task_id) is None
    telemetry = signoz_inmem._tables[deps.get_settings().diagnosis_record_table]
    assert sum(r["name"] == "diagnosis_record" for r in telemetry) == 10


@pytest.mark.parametrize("same_worker", [True, False])
async def test_rescued_worker_cannot_publish_or_overwrite_newer_progress(
    worker_client, session, engine, signoz_inmem, monkeypatch, same_worker
):
    job = _seed(session, signoz_inmem, False, size=33)
    task_id = await _trigger(worker_client, job)
    tasks = TaskTable(session)
    worker = "old/127.0.0.1"
    assert tasks.cas_dispatch(task_id, worker)
    paused, release = Event(), Event()
    fence = TaskTable.fence_evaluation_batch
    stale = []

    def pause_before_second_export(table, task, owner, *, checkpoint=None):
        if task.attempt == 1 and task.evaluation_checkpoint and checkpoint is None:
            stale.append(task)
            paused.set()
            assert release.wait(timeout=15)
        return fence(table, task, owner, checkpoint=checkpoint)

    monkeypatch.setattr(TaskTable, "fence_evaluation_batch", pause_before_second_export)
    with Session(engine) as old_session:
        runner = internal._make_runner(
            signoz_inmem,
            InMemoryAntcollectorClient(signoz_inmem._tables),
            FlatColumnDialect(),
            old_session,
        )
        runner.self_uuid = worker
        original = asyncio.create_task(runner.run(task_id))
        try:
            assert await asyncio.to_thread(paused.wait, 10)
            assert _progress(session, task_id)["completed"] == 10
            assert tasks.reset_orphaned_by_worker(worker) == (1, 0)
            _interrupt(monkeypatch, after=12)
            current = await _execute(
                worker_client, session, task_id, "old" if same_worker else "new"
            )
            assert current.attempt == 2 and current.status == TaskStatus.RUNNING
            durable = _progress(session, task_id)
            assert durable["completed"] == 20 and durable["attempt"] == 2
        finally:
            release.set()
            await original
    assert not tasks.fence_evaluation_batch(stale[0], worker, checkpoint={**durable, "attempt": 1})
    assert not tasks.mark_failed(task_id, worker, 1)
    assert not tasks.mark_succeeded(task_id, worker, 1)
    assert _progress(session, task_id) == durable
    records, totals = _outputs(signoz_inmem, task_id)
    assert len(records) == 20 and totals == []
    assert tasks.reset_orphaned_by_worker(current.worker) == (0, 1)
    assert tasks.get_by_uuid(task_id).status == TaskStatus.FAILED
    assert _progress(session, task_id) is None


@pytest.mark.parametrize("outcome", ["cancel", "dead", "timeout", "delete"])
async def test_checkpoint_expires_with_task_and_keeps_telemetry(
    worker_client, session, signoz_inmem, monkeypatch, outcome
):
    job = _seed(session, signoz_inmem, False, size=19)
    task_id = await _trigger(worker_client, job)
    _interrupt(monkeypatch, after=13)
    first = await _execute(worker_client, session, task_id, "worker")
    rows, totals = _outputs(signoz_inmem, task_id)
    assert len(rows) == 10 and totals == []
    assert _progress(session, task_id)["completed"] == 10
    tasks = TaskTable(session)
    if outcome == "delete":
        assert tasks.delete_by_uuid(task_id)
    elif outcome == "cancel":
        assert tasks.reset_orphaned_by_worker(first.worker) == (1, 0)
        assert tasks.cas_cancel(task_id)
    else:
        if outcome == "timeout":
            assert tasks.reset_orphaned_by_worker(first.worker) == (1, 0)
            assert tasks.cas_dispatch(task_id, "slow")
            session.execute(
                update(TaskModel)
                .where(TaskModel.uuid == task_id)
                .values(gmt_modified=datetime.now() - timedelta(minutes=2))
            )
            session.commit()
        await RescueLoop(
            task_table=tasks,
            heartbeat_table=HeartbeatTable(session),
            dispatch_timeout_sec=60,
            alive_threshold_sec=30,
            max_task_attempts=1,
        ).tick()
        assert tasks.get_by_uuid(task_id).status == TaskStatus.FAILED
    assert _progress(session, task_id) is None
    assert _outputs(signoz_inmem, task_id) == (rows, totals)


@pytest.mark.parametrize("change", ["expired", "wrong_version"])
async def test_recovery_requires_the_retained_record_versions(
    worker_client, session, signoz_inmem, monkeypatch, change
):
    job = _seed(session, signoz_inmem, False, size=27)
    task_id = await _trigger(worker_client, job)
    completed = _interrupt(monkeypatch, after=23)
    first = await _execute(worker_client, session, task_id, "lost")
    assert _progress(session, task_id)["saved_records"] == 20
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    telemetry = signoz_inmem._tables[deps.get_settings().diagnosis_record_table]
    if change == "expired":
        telemetry.pop(5)
    else:
        telemetry[5]["attributes.attempt"] = 0
    final = await _execute(worker_client, session, task_id, "replacement")
    assert final.status == TaskStatus.FAILED
    assert "checkpoint records expired" in final.msg
    assert len(completed) == 23
    expected = 19 if change == "expired" else 20
    assert sum(r["name"] == "diagnosis_record" for r in telemetry) == expected
    assert _progress(session, task_id) is None


async def test_recovery_after_last_commit_only_publishes_terminal_stats(
    worker_client, session, signoz_inmem, monkeypatch
):
    task_id = await _trigger(worker_client, _seed(session, signoz_inmem, False, size=10))

    def crash(*args, **kwargs):
        raise asyncio.CancelledError

    with monkeypatch.context() as first_attempt:
        first_attempt.setattr(TaskTable, "mark_succeeded", crash)
        first = await _execute(worker_client, session, task_id, "lost")
    assert first.status == TaskStatus.RUNNING
    assert _progress(session, task_id)["completed"] == 10
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    monkeypatch.setattr(
        TotalLatencyExecutor, "pre_evaluate", lambda *_: pytest.fail("prefix was replayed")
    )
    final = await _execute(worker_client, session, task_id, "replacement")
    assert final.status == TaskStatus.SUCCEEDED, final.msg
    records, totals = _outputs(signoz_inmem, task_id)
    assert len(records) == 10 and totals == [final.stats]
    assert _progress(session, task_id) is None


async def test_input_change_after_preflight_prevents_batch_publication(
    worker_client, session, signoz_inmem, monkeypatch
):
    job = _seed(session, signoz_inmem, False, size=11)
    task_id = await _trigger(worker_client, job)
    hydrate = TraceStore.read_trace_spans_batch_range
    reads = 0

    def drift(self, *args):
        nonlocal reads
        rows = hydrate(self, *args)
        if rows[0]["trace_id"] == "t011":
            reads += 1
            if reads == 2:
                rows[0]["end_time_unix_nano"] += 10**9
        return rows

    monkeypatch.setattr(TraceStore, "read_trace_spans_batch_range", drift)
    failed = await _execute(worker_client, session, task_id, "worker")
    assert failed.status == TaskStatus.FAILED
    assert "input changed during execution" in failed.msg
    telemetry = signoz_inmem._tables[deps.get_settings().diagnosis_record_table]
    assert sum(r["name"] == "diagnosis_record" for r in telemetry) == 10


async def test_failed_sdk_export_with_successful_flush_leaves_batch_replayable(
    app, worker_client, session, signoz_inmem, monkeypatch
):
    dropped = []

    class DroppingExporter(SpanExporter):
        def export(self, spans):
            dropped.extend(s.attributes["target_id"] for s in spans)
            return SpanExportResult.FAILURE

        def force_flush(self, timeout_millis):
            return True

        def shutdown(self):
            pass

    job = _seed(session, signoz_inmem, False)
    task_id = await _trigger(worker_client, job)
    read = signoz_inmem.query

    def lose_worker_when_invisible(sql, **kwargs):
        rows = read(sql, **kwargs)
        if "attributes.uuid" in sql and not rows:
            raise asyncio.CancelledError
        return rows

    with monkeypatch.context() as lost:
        lost.delenv("OTEL_SDK_DISABLED", raising=False)
        writer = HttpAntcollectorClient("http://fixture.invalid", span_exporter=DroppingExporter())
        lost.setitem(app.dependency_overrides, deps.get_antcollector_client, lambda: writer)
        lost.setattr(signoz_inmem, "query", lose_worker_when_invisible)
        try:
            first = await _execute(worker_client, session, task_id, "lost")
        finally:
            writer.close()
    assert dropped == [f"t{i:03}" for i in range(1, 11)]
    assert first.status == TaskStatus.RUNNING
    assert _progress(session, task_id) is None
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    final = await _execute(worker_client, session, task_id, "replacement")
    assert final.status == TaskStatus.SUCCEEDED, final.msg
    records, totals = _outputs(signoz_inmem, task_id)
    assert [r["target_id"] for r in records] == [f"t{i:03}" for i in range(1, 101)]
    assert totals == [final.stats]


async def test_crash_between_export_and_commit_reuses_logical_record_ids(
    worker_client, session, signoz_inmem, monkeypatch
):
    job = _seed(session, signoz_inmem, False, size=21)
    task_id = await _trigger(worker_client, job)
    fence = TaskTable.fence_evaluation_batch

    def crash_before_commit(table, task, worker, *, checkpoint=None):
        if checkpoint and checkpoint["completed"] == 20 and task.attempt == 1:
            raise asyncio.CancelledError
        return fence(table, task, worker, checkpoint=checkpoint)

    monkeypatch.setattr(TaskTable, "fence_evaluation_batch", crash_before_commit)
    first = await _execute(worker_client, session, task_id, "lost")
    assert _progress(session, task_id)["completed"] == 10
    assert TaskTable(session).reset_orphaned_by_worker(first.worker) == (1, 0)
    final = await _execute(worker_client, session, task_id, "replacement")
    assert final.status == TaskStatus.SUCCEEDED, final.msg
    assert "saved_records=21" in final.msg
    records, totals = _outputs(signoz_inmem, task_id)
    assert len(records) == 31 and totals == [final.stats]
    response = await worker_client.get(
        "/api/v1/diagnosis-records", params={"job_uuid": job.uuid, "task_uuid": task_id}
    )
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 21
    assert {r["target_id"] for r in response.json()["items"]} == {f"t{i:03}" for i in range(1, 22)}


def test_only_managed_rule_executions_are_deterministic():
    rule = existing("total_latency", version="3.0.0")
    copy = existing("tool_success", version="3.0.0", uuid="copy", type=DiagnoserType.CUSTOM)
    copy.spec["builtin_rule_source"] = {"key": "tool_success", "version": copy.version}
    assert deterministic_rules([rule, copy])
    copy.spec = {"code": "pass"}
    assert not deterministic_rules([rule, copy])
    copy.mode = DiagnoserMode.LLM
    assert not deterministic_rules([rule, copy])
    assert not deterministic_rules([])
