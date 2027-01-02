"""The same 100 samples and three parallel checks with two different bottlenecks."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import pairwise
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import update

from agentlens.domain.enums import DiagnoserMode, DiagnoserType, TaskStatus
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.llm_judge import LLMJudge
from agentlens.infra.ob.engine import make_session_factory
from agentlens.infra.ob.models import JobModel
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.kernel.worker.progress import REPORT_SECONDS, Progress
from agentlens.kernel.worker.runner import Runner
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from tests.unit.kernel.worker.test_runner import _seed_world


def test_recent_sample_rate_counts_neither_checks_nor_skips():
    now = 0
    progress = Progress(clock=lambda: now)
    progress.selected(100, 3)
    for _ in range(12):
        progress.check_done()
        progress.check_done(skipped=True)
        progress.check_done()
        progress.sample_done()
    now = 6
    obs = progress.snapshot(1, 1)
    assert (obs.samples_done, obs.samples_total) == (12, 100)
    assert (obs.checks_done, obs.checks_skipped, obs.checks_total) == (24, 12, 300)
    assert obs.recent_samples_per_second == 2
    now = 29
    progress.sample_done()
    now = 30
    assert progress.snapshot(1, 2).recent_samples_per_second == 0.033
    now = 59
    assert progress.snapshot(1, 3).recent_samples_per_second == 0


def test_parallel_work_is_distinct_from_stage_elapsed_and_top_list_is_bounded():
    now = 0
    progress = Progress(clock=lambda: now)
    progress.stage("evaluate")
    barrier, finish = Barrier(9), Event()

    def execute():
        barrier.wait(timeout=10)
        assert finish.wait(10)

    with ThreadPoolExecutor(max_workers=8) as pool:
        pending = [
            pool.submit(
                progress.measure,
                SimpleNamespace(
                    uuid=str(i), name="Name", mode=DiagnoserMode.LLM, spec={"prompt": "secret"}
                ),
                execute,
            )
            for i in range(8)
        ]
        try:
            barrier.wait(timeout=10)
            now = 5
            obs = progress.snapshot(1, 1)
            assert obs.elapsed_ms == obs.stage_ms["evaluate"] == 5000
            assert obs.evaluator_work_ms == 40000
            assert len(obs.evaluators) == 5 and all(e.active_ms == 5000 for e in obs.evaluators)
            assert "secret" not in obs.model_dump_json()
        finally:
            finish.set()
        for future in pending:
            future.result()
    progress.stage("write")
    now = 7
    obs = progress.snapshot(1, 2)
    assert obs.stage_ms["write"] == 2000 and obs.evaluator_work_ms == 40000
    assert all(e.active_ms is None for e in obs.evaluators)


def _seed(session, signoz):
    task = _seed_world(session, signoz)
    job = JobTable(session).get_by_uuid(task.job_uuid)
    table = DiagnoserTable(session)
    base = table.get_by_uuid(job.diagnoser_uuids[0])
    ids = []
    for i, name in enumerate(("Accuracy", "Grounding", "Tone")):
        uuid = f"d-fixed00{i}"
        table.insert(
            replace(
                base,
                uuid=uuid,
                name=name,
                type=DiagnoserType.CUSTOM,
                mode=DiagnoserMode.LLM,
                spec={"prompt": name + " {{trace_id}}", "metrics": [{"name": "quality"}]},
            )
        )
        ids.append(uuid)
    session.execute(update(JobModel).where(JobModel.uuid == job.uuid).values(diagnoser_uuids=ids))
    session.commit()
    signoz._tables["trace"] = [{"agent_uuid": "A", "trace_id": f"t-{i:03d}"} for i in range(1, 101)]
    return task


def _response():
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {"metrics": [{"name": "quality", "verdict": "good", "reason": "ok"}]}
                    )
                }
            }
        ]
    }


def _evaluate(sf, task, signoz, stats, traces):
    with sf() as db:
        runner = Runner(
            task_table=TaskTable(db),
            job_table=JobTable(db),
            dataset_table=DatasetTable(db),
            diagnoser_table=DiagnoserTable(db),
            trace_store=traces,
            record_store=DiagnosisRecordStore(
                signoz, InMemoryAntcollectorClient(signoz._tables), table="records"
            ),
            task_stats_store=stats,
            self_uuid=task.worker,
            session_factory=sf,
        )
        runner._run_sync(task.uuid)
        return runner._progress.snapshot(1, 1000)


@pytest.mark.parametrize("slow", ["traces", "Grounding"])
def test_identical_inputs_show_the_blocked_stage(slow, session, engine, signoz_inmem, monkeypatch):
    task = _seed(session, signoz_inmem)
    sf = make_session_factory(engine)
    traces = TraceStore(signoz_inmem)
    read = traces.read_trace_targets
    release, observed = Event(), Event()
    calls = []
    ticks = []
    stats = Mock()
    assert REPORT_SECONDS == 2
    monkeypatch.setattr("agentlens.kernel.worker.progress.REPORT_SECONDS", 0.04)

    def source(*args, **kwargs):
        if slow == "traces":
            assert release.wait(10)
        return read(*args, **kwargs)

    def provider(request):
        prompt = json.loads(request.content)["messages"][-1]["content"]
        calls.append(prompt)
        if slow == "Grounding" and "Grounding" in prompt and "t-021" in prompt:
            assert release.wait(10)
        return httpx.Response(200, json=_response())

    publish = TaskTable.publish_progress

    def flaky(table, uuid, worker, snapshot):
        ticks.append(time.monotonic())
        if len(ticks) == 1:
            raise OSError("snapshot unavailable")
        ok = publish(table, uuid, worker, snapshot)
        if ok and (
            (slow == "traces" and snapshot.stage == "traces")
            or (
                slow == "Grounding"
                and snapshot.samples_done == 20
                and any(
                    item.name == slow and item.active_ms is not None and item.active_ms >= 50
                    for item in snapshot.evaluators
                )
            )
        ):
            observed.set()
        return ok

    monkeypatch.setattr(traces, "read_trace_targets", source)
    monkeypatch.setattr(TaskTable, "publish_progress", flaky)
    monkeypatch.setattr(
        "agentlens.diagnoser.executors.llm.base._build_judge",
        lambda _: LLMJudge(
            "https://example.test/v1", "unused", "model", transport=httpx.MockTransport(provider)
        ),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_evaluate, sf, task, signoz_inmem, stats, traces)
        try:
            assert observed.wait(8)
            with sf() as reader:
                active = TaskTable(reader).get_by_uuid(task.uuid)
            assert active.status == TaskStatus.RUNNING and not active.stats
            stats.write_terminal_snapshots.assert_not_called()
            live = active.attempt_progress
            assert live["sequence"] >= 2 and live["attempt"] == 1
            if slow == "traces":
                assert live["stage"] == "traces" and live["samples_total"] is None and not calls
            else:
                assert live["stage"] == "evaluate" and live["samples_done"] == 20
                assert live["samples_total"] == 100 and live["checks_total"] == 300
                assert live["evaluators"][0]["name"] == "Grounding"
                assert live["recent_samples_per_second"] > 0
        finally:
            release.set()
        last = future.result(timeout=15)
    assert all(b - a >= 0.035 for a, b in pairwise(ticks))
    assert last.samples_done == 100 and last.checks_done == len(calls) == 300
    with sf() as reader:
        final = TaskTable(reader).get_by_uuid(task.uuid)
    assert final.status == TaskStatus.SUCCEEDED and final.attempt_progress is None
    assert final.stats["source"]["total"] == 100
    assert all(v["quality"]["good"] == 100 for v in final.stats["diagnosers"].values())
    stats.write_terminal_snapshots.assert_called_once()
