"""Admission interactions across paired storage, workers and prepared deletions."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from threading import Barrier, Event
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

from agentlens.domain.errors import Conflict
from agentlens.domain.trace_source import NativeTraceSource
from agentlens.infra.ob.models import Base, TraceDeletionActivityModel
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers
from agentlens.infra.signoz.trace_deletion import NativeTraceDeletionClient
from agentlens.service.trace_deletion import (
    NativeTraceDeletion,
    TraceDeletionGate,
    frozen_admission,
)

A = NativeTraceSource("org", "space", "agent-a", "a" * 32, "source-a")
B = replace(A, trace_id="b" * 32, source_id="source-b")
C = replace(A, trace_id="c" * 32, source_id="source-c")


@pytest.fixture
def service(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "gates.sqlite"))
    Base.metadata.create_all(engine)
    service = object.__new__(NativeTraceDeletion)
    service.gate = TraceDeletionGate(sessionmaker(engine))
    service.sources = Mock()
    by_id = {source.trace_id: source for source in (A, B, C)}
    service.sources.resolve.side_effect = lambda space, ids: {tid: by_id[tid] for tid in ids}
    try:
        yield service
    finally:
        engine.dispose()


def prepare(service, ids=(A.trace_id,)):
    return service.gate.prepare("cmd", [A], requested_ids=list(ids))


def test_delete_first_covers_missing_ids_and_legacy_writers(service):
    assert prepare(service, (A.trace_id, C.trace_id))
    service.gate = TraceDeletionGate(service.gate.sessions)
    with service.writers("space", [B]):
        service.gate.check_publication()
    for requested in ([A], [C], [B, A], []):
        with pytest.raises(Conflict, match="source_busy"), service.writers("space", requested):
            pytest.fail("overlap admitted")
    with pytest.raises(Conflict, match="source_busy"), service.gate.writer("space", "agent-a"):
        pytest.fail("legacy admitted")
    with pytest.raises(Conflict, match="trace_not_deletable"):
        prepare(service)
    service.gate.release("cmd", [A])
    assert not prepare(service)
    with service.writers("space", [A]):
        pass


def test_writer_first_still_fences_revoked_publication(service):
    with service.writers("space", [B, C]):
        with pytest.raises(Conflict, match="source_busy"):
            prepare(service, (A.trace_id, C.trace_id))
        assert prepare(service)
        service.gate.check_publication()
        service.gate.release("cmd", [A])
        with service.gate.sessions.begin() as session:
            session.execute(
                update(TraceDeletionActivityModel)
                .where(TraceDeletionActivityModel.phase == "writer")
                .values(lease_until=datetime.now() - timedelta(days=1))
            )
        assert service.gate.prepare("retry", [B], requested_ids=[B.trace_id], revoke_stale=True)
        with (
            service.gate.sessions.begin() as session,
            pytest.raises(Conflict, match="source_writer_revoked"),
        ):
            require_current_trace_writers(session)


def test_release_cannot_repurpose_writer_with_identical_sources(service):
    with service.writers("space", [A]):
        with service.gate.sessions() as session:
            writer = session.scalar(select(TraceDeletionActivityModel.uuid))
        assert writer.startswith("writer-")
        with pytest.raises(Conflict, match="trace_not_deletable"):
            service.gate.release(writer, [A])
        service.gate.check_publication()
        with pytest.raises(Conflict, match="source_busy"):
            prepare(service)


def test_old_schema_no_proof_and_corrupt_proof_conflict(service):
    from agentlens.infra.ob.models import TraceDeletionRangeModel

    assert service.gate.prepare("old", [A])
    with pytest.raises(Conflict, match="source_busy"), service.writers("space", [B]):
        pytest.fail("old command narrowed")
    service.gate.release("old", [A])
    assert prepare(service)
    with service.gate.sessions.begin() as session:
        session.execute(update(TraceDeletionRangeModel).values(trace_ids='["' + C.trace_id + '"]'))
    with pytest.raises(Conflict, match="source_busy"), service.writers("space", [B]):
        pytest.fail("corrupt proof narrowed")
    service.gate.release("cmd", [A])
    with service.gate.sessions.begin() as session:
        assert session.scalar(select(TraceDeletionRangeModel)) is None
        TraceDeletionRangeModel.__table__.drop(session.connection())
    with service.writers("space", [B]), pytest.raises(Conflict, match="source_busy"):
        service.gate.prepare("missing", [A], requested_ids=[A.trace_id])
    assert service.gate.prepare("missing", [A], requested_ids=[A.trace_id])
    with pytest.raises(Conflict, match="source_busy"), service.writers("space", [B]):
        pytest.fail("legacy schema narrowed")


def test_reused_trace_id_must_revalidate_incarnation_before_publication(service):
    assert prepare(service)
    with (
        pytest.raises(Conflict, match="source_data_deleted"),
        service.writers("space", [replace(B, source_id="stale")]),
    ):
        pytest.fail("stale incarnation published")
    with service.gate.sessions() as session:
        assert (
            session.scalar(
                select(TraceDeletionActivityModel).where(
                    TraceDeletionActivityModel.phase == "writer"
                )
            )
            is None
        )


@pytest.mark.parametrize("writer,expected", [(A, 1), (B, 2)])
def test_simultaneous_admissions_serialize_without_losing_scopes(service, writer, expected):
    start = Barrier(2, timeout=8)
    finish = Event()

    def admit():
        start.wait()
        try:
            with service.writers("space", [writer]):
                assert finish.wait(8)
                service.gate.check_publication()
                return True
        except Conflict as exc:
            assert str(exc) == "source_busy"
            return False

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(admit)
        start.wait()
        try:
            deleted = prepare(service)
        except Conflict as exc:
            assert str(exc) == "source_busy"
            deleted = False
        finally:
            finish.set()
        assert int(future.result(timeout=8)) + int(deleted) == expected


def test_frozen_scope_requires_independently_complete_current_and_comparison_sets(service):
    snapshot = {
        "dataset": {"spec": {"trace_selection": {"mode": "explicit", "trace_ids": [B.trace_id]}}},
        "execution_policy": {"fixed_trace_ids": [B.trace_id]},
        "native_trace_sources": [asdict(B)],
        "comparison": {"before_trace_ids": [A.trace_id]},
        "native_trace_comparison_sources": [asdict(A)],
    }
    assert frozen_admission(snapshot) == [B, A]
    assert prepare(service)
    with (
        pytest.raises(Conflict, match="source_busy"),
        service.writers("space", frozen_admission(snapshot)),
    ):
        pytest.fail("before selection ignored")
    for changes in (
        {"dataset": {"spec": {}}},
        {"native_trace_comparison_sources": []},
        {"native_trace_comparison_sources": [asdict(B)], "native_trace_sources": [asdict(A)]},
        {"execution_policy": {"fixed_trace_ids": [B.trace_id, C.trace_id]}},
    ):
        assert frozen_admission({**snapshot, **changes}) == []


def test_requested_scope_must_be_bound_to_verified_command():
    body = {"phase": "prepared", "sources": [asdict(A)]}

    def state(request):
        return httpx.Response(200, json=body)

    client = NativeTraceDeletionClient(
        "http://local", "fixture", "org", client=httpx.Client(transport=httpx.MockTransport(state))
    )

    def verify():
        return client.verify_command("cmd", [A], {"prepared"})

    assert verify() is None
    body.update(request_id="cmd", trace_ids=[A.trace_id, C.trace_id])
    assert verify() == [A.trace_id, C.trace_id]
    for patch in (
        {"request_id": "other"},
        {"trace_ids": []},
        {"trace_ids": [C.trace_id]},
        {"trace_ids": [A.trace_id] * 2},
        {"trace_ids": [A.trace_id, "0" * 32]},
    ):
        old = body.copy()
        body.update(patch)
        with pytest.raises(Conflict):
            verify()
        body.update(old)


def test_preflight_and_replay_include_the_original_selection(service, monkeypatch):
    from types import SimpleNamespace

    from agentlens.service import quick_runs

    service.native_table = "native"
    service.native_schema = "db"
    old = {
        "job": {"space_uuid": "space", "agent_uuid": "agent-a"},
        "execution_policy": {"fixed_trace_ids": [A.trace_id]},
        "dataset": {"spec": {"trace_selection": {"mode": "explicit", "trace_ids": [A.trace_id]}}},
        "native_trace_sources": [asdict(A)],
    }
    payload = {
        "space_uuid": "space",
        "agent_uuid": "agent-a",
        "before_task_uuid": "before",
        "trace_ids": [B.trace_id],
        "dataset_spec": {
            "query": {"table": "native"},
            "space_column": "space_id",
            "space_filter": "space",
        },
    }
    plan = {
        **payload,
        "comparison": {"before_trace_ids": [A.trace_id]},
        "dataset_spec": {
            **payload["dataset_spec"],
            "trace_selection": {"mode": "explicit", "trace_ids": [B.trace_id]},
        },
    }
    task = SimpleNamespace(execution_snapshot=old)
    monkeypatch.setattr(quick_runs.TaskTable, "get_by_uuid", lambda self, key: task)
    prepare_plan = Mock(return_value={"plan": plan})
    monkeypatch.setattr(quick_runs, "_preflight", prepare_plan)
    execute = Mock(return_value="ok")
    monkeypatch.setattr(quick_runs, "_run_quick", execute)
    assert prepare(service)
    with pytest.raises(Conflict, match="source_busy"):
        quick_runs.preflight(Mock(), Mock(), payload, service)
    prepare_plan.assert_not_called()
    service.gate.release("cmd", [A])
    assert service.gate.prepare("unrelated", [C], requested_ids=[C.trace_id])
    prepared = quick_runs.preflight(Mock(), Mock(), payload, service)
    assert prepared["plan"]["native_trace_comparison_sources"] == [asdict(A)]
    assert quick_runs.run_quick(Mock(), Mock(), prepared, service) == "ok"
    service.gate.release("unrelated", [C])
    assert service.gate.prepare("overlap", [A], requested_ids=[A.trace_id])
    with pytest.raises(Conflict, match="source_busy"):
        quick_runs.run_quick(Mock(), Mock(), prepared, service)
    execute.assert_called_once()


def test_gate_reads_requested_ids_from_the_verified_control_plane(service, monkeypatch):
    # A candidate that was absent at begin is absent from the returned sources.
    body = {
        "phase": "prepared",
        "sources": [asdict(A)],
        "trace_ids": [A.trace_id, C.trace_id],
        "request_id": "cmd",
    }

    def control(request):
        if request.url.path.endswith("/state"):
            return httpx.Response(200, json=body)
        assert request.url.path.endswith("/resolve")
        return httpx.Response(200, json={"phase": "open", "sources": [asdict(B)]})

    service.sources = NativeTraceDeletionClient(
        "http://local",
        "fixture",
        "org",
        client=httpx.Client(transport=httpx.MockTransport(control)),
    )
    monkeypatch.setattr(service, "_telemetry_task_ids", lambda *args: set())
    service.prepare_copies("cmd", [A], Mock(), Mock())
    with service.writers("space", [B]):
        service.gate.check_publication()
    with pytest.raises(Conflict, match="source_busy"), service.writers("space", [C]):
        pytest.fail("absent requested ID admitted")
    assert service.gate.withdraw("cmd", [A])
    with pytest.raises(Conflict, match="source_busy"), service.writers("space", [A]):
        pytest.fail("withdrawn is not released")
    with service.writers("space", [B]):
        pass


def test_companion_migration_round_trip_keeps_active_legacy_gate(service):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = (
        Path(__file__).resolve().parents[3]
        / "obschema/migrations/versions/015_trace_deletion_range.py"
    )
    spec = importlib.util.spec_from_file_location("range_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert service.gate.prepare("old", [A])
    with service.gate.sessions.begin() as session:
        migration.op = Operations(MigrationContext.configure(session.connection()))
        migration.downgrade()
        migration.upgrade()
    with pytest.raises(Conflict, match="source_busy"), service.writers("space", [B]):
        pytest.fail("old scope silently narrowed")
    service.gate.release("old", [A])
    assert prepare(service)
    with service.writers("space", [B]):
        pass


def test_chained_retest_freezes_only_the_current_and_immediate_prior_sources(service, monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace

    from agentlens.infra.ob.models import TaskModel
    from agentlens.service import quick_runs
    from tests.unit.service.test_core_thinking_defaults import MemorySession, new_quick_snapshot
    from tests.unit.service.test_quick_runs import scoped_payload

    _, initial, _ = new_quick_snapshot(monkeypatch)
    service.native_table = "signoz_traces"
    service.native_schema = "db"
    a, b, c = (replace(ref, space_id="s", agent_id="a") for ref in (A, B, C))
    by_id = {ref.trace_id: ref for ref in (a, b, c)}
    service.sources.resolve.side_effect = lambda space, ids: {tid: by_id[tid] for tid in ids}
    initial["execution_policy"]["fixed_trace_ids"] = [a.trace_id]
    initial["dataset"]["spec"]["trace_selection"]["trace_ids"] = [a.trace_id]
    initial["native_trace_sources"] = [asdict(a)]
    tasks = {"task-a": SimpleNamespace(execution_snapshot=initial)}
    monkeypatch.setattr(quick_runs, "TaskTable", lambda _: SimpleNamespace(get_by_uuid=tasks.get))
    monkeypatch.setattr(
        quick_runs, "require_current_trace_writers", lambda _: service.gate.check_publication()
    )
    traces = Mock()
    traces.read_explicit_trace_rows.side_effect = lambda spec, ids, **kw: [{"trace_id": ids[0]}]

    def retest(before, current, prior, name):
        saved = tasks[before].execution_snapshot
        original = deepcopy(saved)
        session = MemorySession()
        payload = {
            **scoped_payload(),
            "before_task_uuid": before,
            "trace_ids": [current.trace_id],
        }
        prepared = quick_runs.preflight(session, traces, payload, service)
        plan = prepared["plan"]
        assert plan["native_trace_sources"] == [asdict(current)]
        assert plan["native_trace_comparison_sources"] == [asdict(prior)]
        assert plan["snapshot"]["comparison"]["before_trace_ids"] == [prior.trace_id]
        assert "native_trace_comparison_sources" not in plan["snapshot"]
        assert "native_trace_sources" not in plan["snapshot"]
        quick_runs.run_quick(
            session,
            traces,
            {
                **prepared,
                "receipt_uuid": "receipt-" + name,
                "request_identity": "request-" + name,
                "input_digest": "input-" + name,
                "dataset_uuid": "dataset-" + name,
                "job_uuid": "job-" + name,
                "task_uuid": "task-" + name,
            },
            service,
        )
        task = next(row for row in session.rows if isinstance(row, TaskModel))
        assert frozen_admission(task.execution_snapshot) == [current, prior]
        assert saved == original
        tasks[task.uuid] = task

    retest("task-a", b, a, "b")
    assert service.gate.prepare("delete-a", [a], requested_ids=[a.trace_id])
    retest("task-b", c, b, "c")


@pytest.mark.parametrize("prior_only", [False, True])
def test_cross_agent_selection_retains_space_exclusion_and_revalidates_sources(
    service, monkeypatch, prior_only
):
    from types import SimpleNamespace

    from agentlens.kernel.worker.runner import Runner
    from agentlens.service import quick_runs

    service.native_table = "native"
    service.native_schema = "db"
    current = B if prior_only else replace(B, agent_id="other")
    prior = replace(A, agent_id="other") if prior_only else A
    by_id = {ref.trace_id: ref for ref in (prior, current)}
    service.sources.resolve.side_effect = lambda space, ids: {tid: by_id[tid] for tid in ids}
    job = {"space_uuid": "space", "agent_uuid": "agent-a"}
    spec = {"query": {"table": "native"}, "space_column": "space_id", "space_filter": "space"}

    def selection(ref):
        return {"mode": "explicit", "trace_ids": [ref.trace_id]}

    old = {
        "job": job,
        "execution_policy": {"fixed_trace_ids": [prior.trace_id]},
        "dataset": {"spec": {**spec, "trace_selection": selection(prior)}},
        "native_trace_sources": [asdict(prior)],
    }
    task = SimpleNamespace(execution_snapshot=old)
    monkeypatch.setattr(quick_runs.TaskTable, "get_by_uuid", lambda self, key: task)
    payload = {
        **job,
        "trace_ids": [current.trace_id],
        "dataset_spec": spec,
        "before_task_uuid": "b",
    }
    plan = {
        **payload,
        "dataset_spec": {**spec, "trace_selection": selection(current)},
        "comparison": {"before_trace_ids": [prior.trace_id]},
    }
    monkeypatch.setattr(quick_runs, "_preflight", Mock(return_value={"plan": plan}))
    monkeypatch.setattr(quick_runs, "_run_quick", Mock(return_value="ok"))
    prepared = quick_runs.preflight(Mock(), Mock(), payload, service)
    assert quick_runs.run_quick(Mock(), Mock(), prepared, service) == "ok"
    snapshot = {**plan, "job": job, "dataset": {"spec": plan["dataset_spec"]}}
    runner = object.__new__(Runner)
    runner.self_uuid = "worker"
    runner.trace_deletion = service
    runner.tasks = Mock()
    runner.tasks.get_by_uuid.return_value.execution_snapshot = snapshot
    runner._run_admitted = Mock()
    assert service.gate.prepare("delete-c", [C], requested_ids=[C.trace_id])
    with pytest.raises(Conflict, match="source_busy"):
        quick_runs.preflight(Mock(), Mock(), payload, service)
    with pytest.raises(Conflict, match="source_busy"):
        quick_runs.run_quick(Mock(), Mock(), prepared, service)
    runner._run_sync("task")
    runner._run_admitted.assert_not_called()
    runner.tasks.defer_dispatched.assert_called_once_with("task", "worker")
    service.gate.release("delete-c", [C])
    by_id[current.trace_id] = replace(current, source_id="reused")
    runner._run_sync("task")
    runner._run_admitted.assert_not_called()
    runner.tasks.mark_failed.assert_called_once()
