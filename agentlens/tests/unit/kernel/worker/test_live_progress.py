"""Live progress of a real Runner over simulated Trace storage and simulated models."""

import functools
import json
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event

from agentlens.diagnoser.base import ApplicabilitySkipped
from agentlens.domain.dataset import Dataset
from agentlens.domain.diagnoser import Diagnoser
from agentlens.domain.enums import (
    DatasetType,
    DiagnoserMode,
    DiagnoserType,
    ModelConnectionStatus,
)
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.engine import make_engine, make_session_factory
from agentlens.infra.ob.models import Base, TaskModel
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.kernel.worker import live_progress
from agentlens.kernel.worker.live_progress import LiveProgress
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.web.deps import get_task_table
from agentlens.web.routes.task import router

TRACES = 100
JUDGES = {"dg-answer": "Answer quality", "dg-policy": "Policy compliance"}


class SimulatedStorage(InMemorySignozClient):
    """The same Traces every time; one content read can be held."""

    def __init__(self, hold_read: threading.Event | None = None) -> None:
        super().__init__(
            {
                "signoz_traces": [
                    {
                        "trace_id": f"trace-{index:03d}",
                        "span_id": "root",
                        "parent_span_id": "",
                        "name": "AGENT",
                        "start_time_unix_nano": index + 1,
                        "end_time_unix_nano": index + 2,
                    }
                    for index in range(TRACES)
                ]
            }
        )
        self._hold = hold_read
        self._content_reads = 0

    def query(self, sql, **kwargs):
        if "trace_id" in sql and "SELECT *" in sql:
            self._content_reads += 1
            if self._hold is not None and self._content_reads == 3:
                assert self._hold.wait(30)
        return super().query(sql, **kwargs)


def _simulated_model(hold_policy: threading.Event | None):
    """An OpenAI-compatible response; the policy judge can be held on its 41st call."""
    calls = {name: 0 for name in JUDGES}
    lock = threading.Lock()

    def respond(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        with lock:
            calls[model] += 1
            number = calls[model]
        if hold_policy is not None and model == "dg-policy" and number == 41:
            assert hold_policy.wait(30)
        content = {"metrics": [{"name": "quality", "verdict": "good", "reason": "ok"}]}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(content)}}]}
        )

    return httpx.MockTransport(respond)


def _diagnoser(uuid: str, name: str, mode: DiagnoserMode, spec: dict) -> Diagnoser:
    return Diagnoser(
        uuid=uuid,
        space_uuid="space",
        agent_uuid="agent",
        name=name,
        description="",
        type=DiagnoserType.CUSTOM if mode == DiagnoserMode.LLM else DiagnoserType.BUILTIN,
        mode=mode,
        spec={"metrics": [{"name": "quality", "description": "quality"}], **spec},
        version="1",
        gmt_create=None,
        gmt_modified=None,
        creator=None,
        modifier=None,
    )


class Harness:
    def __init__(self, path) -> None:
        self.engine = make_engine(
            f"sqlite:///{path}", connect_args={"check_same_thread": False, "timeout": 30}
        )
        Base.metadata.create_all(self.engine)
        self.sessions = make_session_factory(self.engine)
        self.progress_writes: list[float] = []

        @event.listens_for(self.engine, "after_cursor_execute")
        def count(_conn, _cursor, statement, _parameters, _context, _many):
            if statement.startswith("UPDATE agentlens_task SET live_progress"):
                self.progress_writes.append(time.monotonic())

        with self.sessions() as session:
            session.add(
                TaskModel(
                    id=1,
                    uuid="task",
                    job_uuid="job",
                    status="dispatched",
                    worker="worker-1",
                    scheduled_at=datetime(2026, 8, 5, 10),
                    attempt=0,
                    msg="",
                )
            )
            session.commit()
        app = FastAPI()
        app.include_router(router)

        def tasks():
            with self.sessions() as session:
                yield TaskTable(session)

        app.dependency_overrides[get_task_table] = tasks
        self.api = TestClient(app)

    def read(self) -> dict:
        response = self.api.get("/api/v1/task/task")
        assert response.status_code == 200
        return response.json()

    def wait_for(self, accept) -> dict:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            task = self.read()
            if task["progress"] is not None and accept(task["progress"]):
                return task["progress"]
            time.sleep(0.02)
        raise AssertionError(f"no matching progress, last read: {self.read()['progress']}")

    def run(self, storage: SimulatedStorage, *, publisher_sessions=None, worker="worker-1"):
        diagnosers = {
            "dg-rule": _diagnoser(
                "dg-rule", "Tool results", DiagnoserMode.RULE, {"executor": "test_fixed"}
            ),
            **{
                uuid: _diagnoser(
                    uuid,
                    name,
                    DiagnoserMode.LLM,
                    {"prompt": "Judge {{trace_id}}", "model_connection_uuid": uuid},
                )
                for uuid, name in JUDGES.items()
            },
        }
        dataset = Dataset(
            uuid="dataset",
            space_uuid="space",
            agent_uuid="agent",
            name="Traces",
            description="",
            type=DatasetType.SIGNOZ,
            spec={"runtime_type": "test", "query": {"table": "signoz_traces", "time_range": "1h"}},
            gmt_create=None,
            gmt_modified=None,
            creator=None,
            modifier=None,
        )
        job = SimpleNamespace(
            uuid="job", dataset_uuid="dataset", diagnoser_uuids=list(diagnosers), space_uuid="space"
        )
        with self.sessions() as session:
            Runner(
                task_table=TaskTable(session),
                job_table=SimpleNamespace(get_by_uuid=lambda _: job),
                dataset_table=SimpleNamespace(get_by_uuid=lambda _: dataset),
                diagnoser_table=SimpleNamespace(get_by_uuid=diagnosers.get),
                model_connection_table=SimpleNamespace(
                    get_in_space=lambda uuid, _space: SimpleNamespace(
                        endpoint="http://model.invalid",
                        model_name=uuid,
                        api_key="fixture",
                        status=ModelConnectionStatus.AVAILABLE,
                    )
                ),
                trace_store=TraceStore(storage),
                record_store=SimpleNamespace(write_record=lambda *_a, **_k: None),
                self_uuid=worker,
                session_factory=publisher_sessions or self.sessions,
            )._run_sync("task")

    def start(self, *args, **kwargs) -> threading.Thread:
        thread = threading.Thread(target=self.run, args=args, kwargs=kwargs, daemon=True)
        thread.start()
        return thread


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.setattr(live_progress, "PUBLISH_INTERVAL_SEC", 0.05)
    created = Harness(tmp_path / "tasks.db")
    yield created
    created.engine.dispose()


@pytest.fixture
def model(monkeypatch):
    def install(hold: threading.Event | None = None) -> None:
        monkeypatch.setattr(
            "agentlens.diagnoser.executors.llm.base.LLMJudge",
            functools.partial(LLMJudge, transport=_simulated_model(hold)),
        )

    install()
    return install


def _finished(harness: Harness) -> dict:
    task = harness.read()
    assert task["status"] == "succeeded", task["msg"]
    assert task["progress"] is None
    return task["stats"]


def _expected_stats() -> dict:
    counters = {"total": TRACES, "good": TRACES, "bad": 0, "failed": 0}
    return {uuid: {"quality": counters} for uuid in ("dg-rule", *JUDGES)}


def _counters(stats: dict) -> dict:
    return {
        uuid: {
            name: {key: values[key] for key in ("total", "good", "bad", "failed")}
            for name, values in metrics.items()
        }
        for uuid, metrics in stats["diagnosers"].items()
    }


def test_slow_trace_retrieval_is_named_before_any_check_runs(harness, model):
    release = threading.Event()
    thread = harness.start(SimulatedStorage(hold_read=release))
    progress = harness.wait_for(
        lambda p: p["stage"] == "trace_loading" and p["stage_ms"] > 300 and p["slowest"]
    )
    assert progress["slowest"]["stage"] == "trace_loading"
    assert progress["slowest"]["evaluator_uuid"] is None
    assert progress["samples"] == {"completed": 0, "total": 100}
    assert progress["checks"] == {"completed": 0, "skipped": 0, "total": 300}
    assert progress["cumulative_check_ms"] == 0
    assert progress["attempt"] == 1
    # The read is still blocked, yet updates keep arriving.
    later = harness.wait_for(lambda p: p["sequence"] > progress["sequence"])
    assert later["samples"]["completed"] == 0
    assert later["age_ms"] < later["stale_after_ms"]

    release.set()
    thread.join(30)
    assert _counters(_finished(harness)) == _expected_stats()


def test_slow_model_is_named_as_the_judge_that_uses_it(harness, model):
    release = threading.Event()
    model(release)
    thread = harness.start(SimulatedStorage())
    progress = harness.wait_for(
        lambda p: p["slowest"] and p["slowest"]["evaluator_uuid"] == "dg-policy"
    )
    assert progress["stage"] == progress["slowest"]["stage"] == "evaluation"
    # 40 finished Traces with three checks each, and two of three on the next one.
    assert progress["samples"] == {"completed": 40, "total": 100}
    assert progress["checks"] == {"completed": 122, "skipped": 0, "total": 300}
    by_uuid = {item["uuid"]: item for item in progress["evaluators"]}
    assert {uuid: item["completed"] for uuid, item in by_uuid.items()} == {
        "dg-rule": 41,
        "dg-answer": 41,
        "dg-policy": 40,
    }
    assert by_uuid["dg-policy"]["name"] == "Policy compliance"
    assert by_uuid["dg-policy"]["mode"] == "llm"
    assert by_uuid["dg-policy"]["current_call_ms"] > 0
    assert by_uuid["dg-answer"]["current_call_ms"] is None

    release.set()
    thread.join(30)
    assert _counters(_finished(harness)) == _expected_stats()


def test_writes_are_bounded_by_time_and_do_not_change_the_modification_time(
    harness, model, monkeypatch
):
    interval = 0.2
    monkeypatch.setattr(live_progress, "PUBLISH_INTERVAL_SEC", interval)
    release = threading.Event()
    model(release)
    thread = harness.start(SimulatedStorage())
    first = harness.wait_for(lambda p: p["checks"]["completed"] == 122)
    modified = harness.read()["gmt_modified"]
    harness.wait_for(lambda p: p["sequence"] >= first["sequence"] + 3)
    assert harness.read()["gmt_modified"] == modified
    release.set()
    thread.join(30)
    writes = harness.progress_writes
    # Hundreds of checks finished meanwhile; only elapsed time causes writes.
    assert len(writes) >= 4
    assert all(b - a >= interval * 0.9 for a, b in zip(writes, writes[1:], strict=False))


def test_an_earlier_attempt_can_neither_write_nor_appear(harness, model):
    release = threading.Event()
    thread = harness.start(SimulatedStorage(hold_read=release))
    harness.wait_for(lambda p: p["stage"] == "trace_loading")
    with harness.sessions() as session:
        tasks = TaskTable(session)
        stale = tasks.get_by_uuid("task").live_progress
        # The worker is presumed dead, and another one takes the Task over.
        assert tasks.reset_orphaned_by_worker("worker-1") == (1, 0)
        assert harness.read()["progress"] is None
        assert tasks.cas_dispatch("task", "worker-2")
        assert tasks.cas_start_running("task", "worker-2")
        assert harness.read()["progress"] is None
        current = {**stale, "attempt": 2, "sequence": 1}
        with harness.sessions() as publisher:
            assert TaskTable(publisher).save_live_progress("task", "worker-2", 2, current)
    writes = len(harness.progress_writes)
    time.sleep(0.3)
    # The first worker is still alive. It noticed the lost ownership and stopped.
    assert len(harness.progress_writes) <= writes + 1
    assert harness.read()["progress"]["attempt"] == 2
    release.set()
    thread.join(30)
    task = harness.read()
    assert (task["status"], task["attempt"], task["stats"]) == ("running", 2, None)
    assert task["progress"]["sequence"] == 1

    # A row that still holds the snapshot of an earlier attempt shows nothing.
    with harness.sessions() as session:
        session.get(TaskModel, 1).live_progress = {**current, "attempt": 1}
        session.commit()
    assert harness.read()["progress"] is None


@pytest.mark.parametrize("change", [{"stage": "unknown"}, {"samples": None}, {"updated_at": 1e99}])
def test_an_unreadable_snapshot_does_not_break_the_task(harness, model, change):
    release = threading.Event()
    thread = harness.start(SimulatedStorage(hold_read=release))
    harness.wait_for(lambda p: p["stage"] == "trace_loading")
    with harness.sessions() as session:
        row = session.get(TaskModel, 1)
        row.attempt = 5
        row.live_progress = {**row.live_progress, "attempt": 5, **change}
        session.commit()
    task = harness.read()
    assert task["status"] == "running"
    assert task["progress"] is None
    release.set()
    thread.join(30)


@pytest.mark.parametrize("failure", ["raises", "hangs"])
def test_unavailable_progress_storage_neither_fails_nor_delays_the_evaluation(
    harness, model, failure
):
    hang = threading.Event()
    opened = threading.Event()

    def broken_sessions():
        opened.set()
        if failure == "hangs":
            hang.wait(60)
        raise RuntimeError("database unavailable")

    thread = harness.start(SimulatedStorage(), publisher_sessions=broken_sessions)
    try:
        thread.join(30)
        assert not thread.is_alive()
        assert opened.is_set()
        assert _counters(_finished(harness)) == _expected_stats()
        assert harness.progress_writes == []
    finally:
        hang.set()


def test_only_the_running_owner_can_write_and_completion_clears_progress(harness):
    with harness.sessions() as session:
        tasks = TaskTable(session)

        def save(worker="worker-1", attempt=1):
            with harness.sessions() as publisher:
                return TaskTable(publisher).save_live_progress(
                    "task", worker, attempt, {"attempt": attempt}
                )

        assert not save(attempt=0)
        assert tasks.cas_start_running("task", "worker-1")
        assert save()
        assert not save(worker="worker-2")
        assert not save(attempt=2)
        assert tasks.mark_succeeded("task", worker="worker-1", attempt=1)
        assert not save()
        assert tasks.get_by_uuid("task").live_progress is None


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _tracked(clock: Clock, count: int) -> LiveProgress:
    progress = LiveProgress(clock=clock)
    progress.set_evaluators(
        SimpleNamespace(uuid=f"dg-{index}", name=f"Judge {index}", mode=DiagnoserMode.LLM)
        for index in range(count)
    )
    return progress


def _run_together(progress: LiveProgress, clock: Clock, seconds: dict[str, float]) -> None:
    """Overlap one call per evaluator; each ends after its own duration."""

    def nested(rest):
        if not rest:
            return
        (uuid, end), *others = rest

        def call():
            nested(others)
            clock.now = max(clock.now, started + end)

        progress.run_check(uuid, call)

    started = clock.now
    nested(sorted(seconds.items(), key=lambda item: item[1], reverse=True))


def test_parallel_work_is_separate_from_elapsed_time():
    clock = Clock()
    progress = _tracked(clock, 3)
    progress.set_total_samples(1)
    progress.enter("evaluation")
    _run_together(progress, clock, {"dg-0": 2, "dg-1": 2, "dg-2": 2})
    progress.sample_done()
    snapshot = progress.snapshot(1)
    assert snapshot.elapsed_ms == 2_000
    assert [(item.stage, item.wall_ms) for item in snapshot.stages] == [
        ("preparing", 0),
        ("evaluation", 2_000),
    ]
    assert snapshot.cumulative_check_ms == 6_000
    # Equally slow judges point at the evaluation, not at an arbitrary judge.
    assert snapshot.slowest.stage == "evaluation"
    assert snapshot.slowest.evaluator_uuid is None


def test_a_task_that_has_just_started_names_no_slow_stage():
    clock = Clock()
    progress = _tracked(clock, 1)
    clock.now += 0.01
    assert progress.snapshot(1).slowest is None
    progress.enter("trace_loading")
    clock.now += 3
    assert progress.snapshot(1).slowest.stage == "trace_loading"


def test_throughput_and_slowest_stage_follow_the_recent_window():
    clock = Clock()
    progress = _tracked(clock, 2)
    progress.set_total_samples(100)
    progress.enter("trace_loading")
    clock.now += 300
    progress.snapshot(1)
    progress.enter("evaluation")
    for _ in range(30):
        _run_together(progress, clock, {"dg-0": 0.1, "dg-1": 1})
        progress.sample_done()
        progress.snapshot(1)
    recent = progress.snapshot(1)
    assert recent.throughput.window_ms == 30_000
    assert recent.throughput.samples_per_minute == 60
    assert recent.throughput.checks_per_minute == 120
    assert recent.slowest.evaluator_uuid == "dg-1"
    # The totals still show that retrieval took longest overall.
    assert max(recent.stages, key=lambda item: item.wall_ms).stage == "trace_loading"

    clock.now += 40
    progress.snapshot(1)
    clock.now += 30
    assert progress.snapshot(1).throughput.samples_per_minute == 0


def test_skipped_checks_complete_and_many_evaluators_stay_bounded():
    clock = Clock()
    progress = _tracked(clock, 50)
    progress.set_total_samples(2)
    progress.enter("evaluation")
    progress.check_resolved("dg-0", skipped=True)
    progress.run_check("dg-1", lambda: ApplicabilitySkipped("not_applicable"))
    with pytest.raises(ValueError):
        progress.run_check("dg-2", int, "x")
    _run_together(progress, clock, {"dg-49": 5})
    snapshot = progress.snapshot(1)
    assert snapshot.checks.model_dump() == {"completed": 4, "skipped": 2, "total": 100}
    assert snapshot.evaluator_count == 50
    assert len(snapshot.evaluators) == 20
    assert snapshot.slowest.evaluator_uuid == "dg-49"
    assert "dg-49" in {item.uuid for item in snapshot.evaluators}
