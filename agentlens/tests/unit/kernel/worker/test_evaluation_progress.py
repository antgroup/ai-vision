"""真实 Runner、任务表和 Judge 通信路径，固定输入与离线可控响应。"""

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from agentlens.diagnoser.executors.llm import base
from agentlens.domain.enums import DiagnoserMode, DiagnoserType
from agentlens.domain.task_progress import PROGRESS_KEY
from agentlens.domain.task_stats import canonical_task_stats
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.worker import progress, runner
from agentlens.kernel.worker.progress import EvaluationProgress
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.web.deps import get_task_table
from agentlens.web.routes.task import router
from tests.unit.diagnoser.projection_factory import projection_from_dict
from tests.unit.diagnoser.test_rule_identity_v3 import existing, task_inputs


@pytest.fixture
def sessions(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'progress.db'}")

    @sa.event.listens_for(engine, "connect")
    def connect(db, _):
        db.create_function("concat", -1, lambda *values: "".join(values))

    metadata = sa.MetaData()
    table = TaskModel.__table__.to_metadata(metadata)
    table.c.id.type = sa.Integer()
    metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as db:
        db.add(
            TaskModel(
                uuid="task",
                job_uuid="job",
                worker="worker",
                status="dispatched",
                scheduled_at=datetime.now(),
            )
        )
    yield factory
    engine.dispose()


@pytest.fixture
def api(sessions):
    app = FastAPI()
    app.include_router(router)

    def tasks():
        with sessions() as db:
            yield TaskTable(db)

    app.dependency_overrides[get_task_table] = tasks
    with TestClient(app) as client:
        yield client


def wait_for_progress(api, check):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        result = api.get("/api/v1/task/task").json()
        if result.get("progress") and check(result["progress"]):
            assert result["stats"] is None
            return result["progress"]
        time.sleep(0.005)
    pytest.fail(str(result))


@pytest.mark.parametrize("slow", ["hydration", "policy"])
def test_identical_inputs_distinguish_blocked_stage(sessions, api, monkeypatch, slow):
    interval = 0.04
    monkeypatch.setattr(progress, "PUBLISH_INTERVAL", interval)
    waiting, release = Event(), Event()
    terminal, writes = [], []
    calls = {"relevance": 0, "policy": 0, "clarity": 0}
    publish = TaskTable.publish_progress

    def count_write(self, *args):
        writes.append(time.monotonic())
        return publish(self, *args)

    monkeypatch.setattr(TaskTable, "publish_progress", count_write)

    def block():
        waiting.set()
        assert release.wait(8)

    class Samples:
        ids = [f"trace-{i:03}" for i in range(1, 101)]

        def read_trace_targets(self, *args):
            return list(self.ids), [{"trace_id": k} for k in self.ids]

        def read_trace_spans_batch_range(self, spec, keys, start, end):
            if slow == "hydration" and not waiting.is_set():
                block()
            return [{"trace_id": k, "span_id": k} for k in keys]

    def build(spec):
        name = spec["prompt"]

        def post(_request):
            calls[name] += 1
            if name == slow and calls[name] == 41:
                block()
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"metrics":[{"name":"quality","verdict":"good","reason":"complete"}]}'
                                )
                            }
                        }
                    ]
                },
            )

        return LLMJudge(
            "https://example.test/v1", "dummy", name, transport=httpx.MockTransport(post)
        )

    monkeypatch.setattr(base, "_build_judge", build)
    monkeypatch.setattr(
        runner,
        "project_trace",
        lambda trace: replace(
            trace,
            projection=projection_from_dict(
                {"runtime_type": "langchain", "timestamp": "2026-12-01T12:00:00"}
            ),
        ),
    )
    rules = {}
    for name in calls:
        rule = existing(uuid=name, name=name, type=DiagnoserType.CUSTOM)
        rule.mode = DiagnoserMode.LLM
        rule.spec = {"prompt": name, "metrics": [{"name": "quality"}], "system_prompt": "private"}
        rules[name] = rule
    job, dataset = task_inputs(rules["policy"])
    job.diagnoser_uuids = list(rules)
    dataset.spec.update(runtime_type="langchain", query={"table": "traces"})

    def run():
        with sessions() as db:
            agent = runner.Runner(
                task_table=TaskTable(db),
                job_table=SimpleNamespace(get_by_uuid=lambda _: job),
                dataset_table=SimpleNamespace(get_by_uuid=lambda _: dataset),
                diagnoser_table=SimpleNamespace(get_by_uuid=rules.get),
                trace_store=Samples(),
                record_store=DiagnosisRecordStore(
                    None, InMemoryAntcollectorClient(), table="records"
                ),
                task_stats_store=SimpleNamespace(
                    is_native_window_table=lambda _: False,
                    write_terminal_snapshots=lambda **kw: terminal.append(kw),
                ),
                self_uuid="worker",
                session_factory=sessions,
            )
            agent._run_sync("task")
            assert not agent._progress._thread.is_alive()

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(run)
        try:
            assert waiting.wait(4), api.get("/api/v1/task/task").json()
            stage = "hydration" if slow == "hydration" else "evaluation"
            first = wait_for_progress(
                api,
                lambda p: (
                    p["stage"] == stage and (slow == "hydration" or p["completed_checks"] == 122)
                ),
            )
            current = wait_for_progress(api, lambda p: p["sequence"] >= first["sequence"] + 2)
            assert first["elapsed_ms"] < current["elapsed_ms"]
            assert first["updated_at"] < current["updated_at"]
            assert current["attempt"] == 1
            assert current["total_samples"] == 100 and current["total_checks"] == 300
            assert not terminal and "private" not in str(current)
            if slow == "hydration":
                assert current["stage_ms"]["hydration"] >= 60
                assert current["completed_samples"] == 0
                assert current["evaluators"] == []
            else:
                assert current["completed_samples"] == 40 and current["completed_checks"] == 122
                judge = current["evaluators"][0]
                assert judge["name"] == "policy" and judge["active"] and judge["work_ms"] >= 60
                assert current["samples_per_second"] > 0
            print(
                f"blocked={slow} stage={stage} samples={current['completed_samples']}/100 "
                f"checks={current['completed_checks']}/300 "
                f"stage_ms={current['stage_ms'][stage]} work_ms={current['cumulative_work_ms']} "
                f"elapsed_ms={current['elapsed_ms']}"
            )
        finally:
            release.set()
        work.result(timeout=8)
    assert len(writes) <= 1 + (time.monotonic() - started) / interval
    assert list(calls.values()) == [100] * 3
    result = api.get("/api/v1/task/task").json()
    assert result["status"] == "succeeded", result["msg"]
    assert result["progress"] is None and len(terminal) == 1
    assert result["stats"] == terminal[0]["stats"]
    assert all(result["stats"]["diagnosers"][name]["quality"]["good"] == 100 for name in calls)


def test_parallel_work_and_rates_have_distinct_clocks():
    now = 0
    reporter = EvaluationProgress(clock=lambda: now)
    reporter.plan(100, 3)
    reporter.stage("evaluation")
    entered, release = Barrier(4), Event()

    def blocked(*_):
        entered.wait(timeout=3)
        release.wait(3)

    with ThreadPoolExecutor(max_workers=3) as pool:
        workers = [
            pool.submit(
                reporter.evaluate,
                blocked,
                SimpleNamespace(uuid=name, name=name, mode="llm"),
                None,
                None,
            )
            for name in ("a", "b", "c")
        ]
        entered.wait(timeout=3)
        now = 2
        sample = reporter.snapshot(1)
        release.set()
        for worker in workers:
            worker.result()
    assert sample.elapsed_ms == 2000 and sample.cumulative_work_ms == 6000
    assert all(e.active and e.work_ms == 2000 for e in sample.evaluators)
    reporter.complete_sample()
    now = 4
    latest = reporter.snapshot(1)
    assert latest.samples_per_second == 0.25 and latest.checks_per_second == 0.75
    now = 38
    assert reporter.snapshot(1).samples_per_second == 0


@pytest.mark.parametrize("terminal", ["mark_succeeded", "mark_failed"])
def test_progress_ownership_order_rescue_and_terminal_replacement(sessions, api, terminal):
    reporter = EvaluationProgress()
    old, fresh = reporter.snapshot(1), reporter.snapshot(1)
    with sessions() as db:
        table = TaskTable(db)
        assert table.cas_start_running("task", "worker")
        before = table.get_by_uuid("task")
        assert table.publish_progress("task", "worker", fresh)
        assert not table.publish_progress("task", "worker", old)
        assert not table.publish_progress("task", "different", fresh)
        assert not table.publish_progress("task", "worker", reporter.snapshot(2))
        raw = db.scalar(sa.select(TaskModel.stats))
        assert set(raw) == {PROGRESS_KEY} and canonical_task_stats(raw) is None
        task = table.get_by_uuid("task")
        assert task.stats is None and task.progress == fresh
        assert task.gmt_modified == before.gmt_modified
        assert api.get("/api/v1/tasks?job_uuid=job").json()["items"][0]["progress"]["sequence"] == 2
        assert table.reset_orphaned_by_worker("worker") == (1, 0)
        assert table.cas_dispatch("task", "new")
        assert table.cas_start_running("task", "new")
        assert table.get_by_uuid("task").progress is None
        assert not table.publish_progress("task", "worker", reporter.snapshot(1))
        assert table.publish_progress("task", "new", EvaluationProgress().snapshot(2))
        stats = {"source": {"total": 100}, "diagnosers": {}}
        assert getattr(table, terminal)("task", "new", 2, stats=stats)
        assert not table.publish_progress("task", "new", reporter.snapshot(2))
        assert table.get_by_uuid("task").stats == stats
    output = api.get("/api/v1/task/task").json()
    assert output["progress"] is None and output["stats"] == stats


@pytest.mark.parametrize(
    "issue", ["old_attempt", "wrong_worker", "unexpected_field", "retirement", "terminal"]
)
def test_corrupt_or_unavailable_progress_never_becomes_quality(sessions, api, issue):
    payload = EvaluationProgress().snapshot(1).model_dump(mode="json")
    if issue == "unexpected_field":
        payload["secret"] = "private"
    with sessions.begin() as db:
        db.execute(
            sa.update(TaskModel).values(
                status="succeeded" if issue == "terminal" else "running",
                attempt=2 if issue == "old_attempt" else 1,
                stats={
                    PROGRESS_KEY: {
                        "worker": "other" if issue == "wrong_worker" else "worker",
                        "progress": payload,
                    }
                },
                execution_snapshot={"source_data_deleted": True} if issue == "retirement" else None,
            )
        )
    result = api.get("/api/v1/task/task").json()
    assert result["stats"] is None and result["progress"] is None and "private" not in str(result)


def test_publish_failure_recovers_and_deferral_clears_snapshot(sessions, api, monkeypatch):
    monkeypatch.setattr(progress, "PUBLISH_INTERVAL", 0.02)
    with sessions() as db:
        assert TaskTable(db).cas_start_running("task", "worker")

    calls = 0

    def unstable_factory():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("temporary")
        return sessions()

    reporter = EvaluationProgress()
    reporter.start(unstable_factory, "task", "worker", 1)
    try:
        now = wait_for_progress(api, lambda p: p["sequence"] >= 2)
        assert now["total_samples"] is None and now["total_checks"] is None
        with sessions() as db:
            TaskTable(db).defer_running("task", "worker", 1)
        reporter._thread.join(timeout=2)
        assert not reporter._thread.is_alive()
        with sessions() as db:
            assert db.scalar(sa.select(TaskModel.stats)) is None
    finally:
        reporter.close()


def test_logical_skips_count_once_and_only_the_slowest_evaluators_are_sent():
    now = 0
    report = EvaluationProgress(clock=lambda: now)
    report.plan(2, 15)
    report.complete_sample()
    assert report.snapshot(1).completed_checks == 15

    def run(*_):
        nonlocal now
        now += i + 1

    for i in range(15):
        report.evaluate(run, SimpleNamespace(uuid=str(i), name="rule", mode="rule"), None, None)
    report.complete_sample()
    latest = report.snapshot(1)
    assert latest.completed_samples == 2 and latest.completed_checks == 30
    assert latest.cumulative_work_ms == 120000
    assert len(latest.evaluators) == 12 and latest.evaluators[0].uuid == "14"


def test_revoked_trace_writer_cannot_publish_in_the_background(sessions, monkeypatch):
    from agentlens.domain.errors import Conflict
    from agentlens.infra.ob.tables import task_table
    from agentlens.infra.ob.trace_write_authority import _writers, bind_trace_writer

    with sessions() as db:
        assert TaskTable(db).cas_start_running("task", "worker")

    seen = []

    def reject(_):
        seen.extend(_writers.get())
        raise Conflict("source_writer_revoked")

    monkeypatch.setattr(task_table, "require_current_trace_writers", reject)
    reporter = EvaluationProgress()
    with bind_trace_writer("space", "writer"):
        reporter.start(sessions, "task", "worker", 1)
        reporter._thread.join(timeout=2)
        reporter.close()
    assert seen == [("space", "writer")]
    with sessions() as db:
        assert db.scalar(sa.select(TaskModel.stats)) is None
