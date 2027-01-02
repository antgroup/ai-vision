"""Exercise process death with the real rule, OTLP/HTTP exporter and SQL discovery."""

import json
import multiprocessing
import os
import signal
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from sqlalchemy import text, update

from agentlens.diagnoser.executors.rule.builtin.common.total_latency import (
    DEFINITION,
    TotalLatencyExecutor,
)
from agentlens.domain.enums import TaskStatus
from agentlens.infra.antcollector import HttpAntcollectorClient, InMemoryAntcollectorClient
from agentlens.infra.ob.engine import make_engine, make_session_factory
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore, _dict_from_record
from agentlens.service.execution_snapshot import build_execution_snapshot
from agentlens.utils.uuid_gen import new_task_uuid
from tests.unit.kernel.worker.test_evaluation_checkpoint import _rescue
from tests.unit.kernel.worker.test_runner import _seed_world


def _stores(db, writer):
    reader = SignozObClient("", engine=db)
    dialect = SignozObDialect(org_id="org")
    return TraceStore(reader, dialect=dialect), DiagnosisRecordStore(
        reader, writer, table="result_spans", dialect=dialect
    )


def _worker(url, endpoint, task_id, owner, stop, pipe):
    # Spawned with no inherited sessions or exporter threads. Record actual
    # executor invocations independently of the Worker's own statistics.
    # The database test launcher disables application telemetry. Only this
    # spawned Worker needs a real SDK for the test's loopback collector.
    os.environ.pop("OTEL_SDK_DISABLED", None)
    db = make_engine(url)
    writer = HttpAntcollectorClient(endpoint)
    traces, records = _stores(db, writer)
    calls = []
    evaluate = TotalLatencyExecutor.evaluate
    write = records.write_record
    read = records.checkpoint_records

    def observe(self, trace):
        result = evaluate(self, trace)
        calls.append(int(trace.trace_id, 16))
        return result

    def barrier():
        pipe.send(calls)
        assert pipe.poll(60) and pipe.recv() == "continue"

    def read_back(**kwargs):
        visible = read(**kwargs)
        if stop == 67 and len(calls) == 10 and len(visible) == 9:
            barrier()  # Export returned success, but only nine records are queryable.
        return visible

    def save(*args, **kwargs):
        result = write(*args, **kwargs)
        if stop == 67 and len(calls) == stop:
            assert writer.force_flush()
            barrier()
        return result

    TotalLatencyExecutor.evaluate = observe
    records.checkpoint_records = read_back
    records.write_record = save
    with make_session_factory(db)() as s:
        tasks = TaskTable(s)
        if stop == 100:
            tasks.mark_succeeded = lambda *args, **kwargs: barrier()
        runner = Runner(
            task_table=tasks,
            job_table=JobTable(s),
            dataset_table=DatasetTable(s),
            diagnoser_table=DiagnoserTable(s),
            trace_store=traces,
            record_store=records,
            self_uuid=owner,
        )
        runner._run_sync(task_id)
        result = tasks.get_by_uuid(task_id)
        assert result.status == TaskStatus.SUCCEEDED, result.msg
    writer.close()
    pipe.send(calls)


def _persist(db, rows):
    with db.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO result_spans VALUES ('org','s',%s,%s,%s,%s,%s,%s,%s)", rows
        )


@pytest.fixture
def collector(engine):
    """Acknowledge two spans before SQL visibility, one from each side of the checkpoint."""
    delayed = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            rows = []
            for resource in ExportTraceServiceRequest.FromString(raw).resource_spans:
                for scope in resource.scope_spans:
                    for span in scope.spans:
                        assert span.name == "diagnosis_record"
                        attrs = {
                            a.key: getattr(a.value, a.value.WhichOneof("value"))
                            for a in span.attributes
                        }
                        start = span.start_time_unix_nano
                        row = (
                            span.trace_id.hex(),
                            span.span_id.hex(),
                            start,
                            start,
                            span.end_time_unix_nano,
                            span.name,
                            json.dumps(attrs),
                        )
                        if (
                            attrs["task_uuid"] == self.server.delay_task
                            and attrs["attempt"] == 1
                            and int(attrs["target_id"], 16) in {10, 67}
                        ):
                            delayed.append(row)
                        else:
                            rows.append(row)
            if rows:
                _persist(engine, rows)
            self.send_response(200)
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.delay_task = None
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, delayed
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def spans(engine):
    try:
        with engine.begin() as c:
            for table in ["input_spans", "result_spans"]:
                c.exec_driver_sql(f"""CREATE TABLE {table} (
                    org_id varchar(16) NOT NULL, space_id varchar(16) NOT NULL,
                    trace_id varchar(32) NOT NULL, span_id varchar(16) NOT NULL,
                    timestamp bigint NOT NULL, start_time_unix_nano bigint NOT NULL,
                    end_time_unix_nano bigint NOT NULL, span_name varchar(128) NOT NULL,
                    attributes json NOT NULL, PRIMARY KEY(org_id,space_id,trace_id,span_id))""")
            ts = time.time_ns() - 300_000_000_000
            c.execute(
                text("""INSERT INTO input_spans VALUES
                ('org','s',:trace,:span,:ts,:ts,:end,'run',:attrs)"""),
                [
                    dict(
                        trace=f"{i:032x}",
                        span=f"{i:016x}",
                        ts=ts,
                        end=ts + i * 1_000_000,
                        attrs=json.dumps(
                            {"input.value": f"input-{i}", "output.value": f"output-{i}"}
                        ),
                    )
                    for i in range(1, 101)
                ],
            )

        yield
    finally:
        with engine.begin() as c:
            c.exec_driver_sql("DROP TABLE IF EXISTS input_spans, result_spans")


def test_kill_after_export_and_before_publication(engine, mysql_url, session, spans, collector):
    server, delayed = collector
    endpoint = f"http://127.0.0.1:{server.server_port}/v1/traces"
    task = _seed_world(session, InMemorySignozClient())
    job = JobTable(session).get_by_uuid(task.job_uuid)
    ds = replace(
        DatasetTable(session).get_by_uuid(job.dataset_uuid),
        spec={
            "runtime_type": "codex",
            "query": {
                "table": "input_spans",
                "where": "",
                "time_range": "1h",
                "time_offset": "",
                "limit": 100,
            },
        },
    )
    diag = replace(
        DiagnoserTable(session).get_by_uuid(job.diagnoser_uuids[0]),
        **DEFINITION.to_builtin_definition(),
    )
    snapshot = build_execution_snapshot(job, ds, [diag])
    session.execute(
        update(TaskModel).where(TaskModel.uuid == task.uuid).values(execution_snapshot=snapshot)
    )
    session.commit()
    tasks = TaskTable(session)
    task = tasks.get_by_uuid(task.uuid)
    control = replace(task, uuid=new_task_uuid())
    tasks.insert(control)

    def run(target, owner, expected, stop=None):
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe()
        worker = ctx.Process(
            target=_worker, args=(mysql_url, endpoint, target.uuid, owner, stop, child)
        )
        worker.start()
        child.close()
        try:
            if stop == 67:
                assert parent.poll(90) and parent.recv() == list(range(1, 11))
                assert len(delayed) == 1
                session.rollback()
                assert tasks.evaluation_checkpoint(target.uuid) is None
                _persist(engine, [delayed.pop()])
                parent.send("continue")
            assert parent.poll(90) and parent.recv() == list(expected)
            if stop:
                worker.kill()
            worker.join(30)
            assert worker.exitcode == (-signal.SIGKILL if stop else 0)
        finally:
            parent.close()
            if worker.is_alive():
                worker.kill()
                worker.join(10)
            session.rollback()

    run(control, task.worker, range(1, 101))
    server.delay_task = task.uuid
    run(task, task.worker, range(1, 68), stop=67)
    point = tasks.evaluation_checkpoint(task.uuid)
    assert tasks.get_by_uuid(task.uuid).status == TaskStatus.RUNNING
    assert [b["count"] for b in point["data"]["batches"]] == [10] * 6
    stale = tasks.get_by_uuid(task.uuid)

    # Simulate Worker identity reuse. Another kill leaves all results committed
    # but no terminal publication. The third process must run zero evaluations.
    _rescue(session, attempts=3)
    assert tasks.cas_dispatch(task.uuid, task.worker)
    run(task, task.worker, range(61, 101), stop=100)
    final = tasks.evaluation_checkpoint(task.uuid)
    assert [b["attempt"] for b in final["data"]["batches"]] == [1] * 6 + [2] * 4
    assert tasks.get_by_uuid(task.uuid).status == TaskStatus.RUNNING
    assert not tasks.mark_succeeded(task.uuid, stale.worker, stale.attempt)
    assert tasks.evaluation_checkpoint(task.uuid) == final
    # The original export of sample 67 reaches storage *after* its replacement.
    # Give it the later period deliberately. The higher attempt must still win.
    assert len(delayed) == 1
    trace, span, _, start, end, name, attrs = delayed.pop()
    _persist(engine, [(trace, span, time.time_ns(), start, end, name, attrs)])
    _rescue(session, attempts=3)
    assert tasks.cas_dispatch(task.uuid, "replacement")
    run(task, "replacement", [])
    resumed = tasks.get_by_uuid(task.uuid)
    assert resumed.attempt == 3 and tasks.evaluation_checkpoint(task.uuid) is None
    assert resumed.stats == tasks.get_by_uuid(control.uuid).stats
    _, records = _stores(engine, InMemoryAntcollectorClient())

    def logical(target):
        rows = records.query_records(job.uuid, task_uuid=target.uuid)
        assert len(rows) == 100, len(rows)
        result = {}
        for r in rows:
            expected_attempt = 2 if target.uuid == task.uuid and int(r.target_id, 16) > 60 else 1
            assert int(r._attempt) == expected_attempt
            d = _dict_from_record(r)
            for key in ("uuid", "task_uuid", "diagnosed_at"):
                d.pop(key, None)
            result[r.target_id] = d
        assert len(result) == 100
        return result

    actual = logical(task)
    assert actual == logical(control)
    assert sum(len(row["metrics"]) for row in actual.values()) == 100
    for key, row in actual.items():
        metric = row["metrics"][0]
        assert metric["verdict"] == "good", metric
        assert abs(metric["evidence"]["total_latency_ms"] - int(key, 16)) < 0.001, metric
    with engine.begin() as c:
        assert c.exec_driver_sql("SELECT COUNT(*) FROM result_spans").scalar_one() == 207
