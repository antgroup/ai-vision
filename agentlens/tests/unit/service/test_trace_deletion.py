from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event

import httpx
import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from agentlens.domain.errors import Conflict, Validation
from agentlens.domain.trace_source import NativeTraceSource, encode_source_refs
from agentlens.infra.ob.models import (
    Base,
    DatasetModel,
    JobModel,
    TaskModel,
    TraceDeletionActivityModel,
)
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.trace_deletion import NativeTraceDeletionClient
from agentlens.service.trace_deletion import NativeTraceDeletion, TraceDeletionGate


@pytest.fixture
def gate():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    try:
        yield TraceDeletionGate(sessionmaker(engine))
    finally:
        engine.dispose()


@pytest.fixture
def source():
    return NativeTraceSource("org", "space", "agent-a", "a" * 32, "1")


def test_admitted_writer_refuses_prepare_until_its_transaction_finishes(gate, source):
    with gate.writer("space", "agent-a"):
        with pytest.raises(Conflict, match="source_busy"):
            gate.prepare("command", [source])
    assert gate.prepare("command", [source])


def test_gate_allows_unrelated_agent_and_blocks_space_wide_writer(gate, source):
    assert gate.prepare("command", [source])
    with gate.writer("space", "agent-b"):
        with pytest.raises(Conflict, match="source_busy"):
            with gate.writer("space", ""):
                pytest.fail("a Space-wide reader can publish data for the closed Agent")
    gate.release("command", [source])
    with gate.writer("space", ""):
        pass


def test_old_command_retries_cannot_reopen_newer_gate(gate, source):
    assert gate.prepare("command", [source])
    gate.release("command", [source])
    assert gate.prepare("new-command", [source])
    assert not gate.prepare("command", [source])
    gate.release("command", [source])
    with pytest.raises(Conflict, match="source_busy"):
        with gate.writer("space", "agent-a"):
            pytest.fail("stale release reopened the gate")


def test_delayed_writer_loses_publish_authority_after_verified_recovery(gate, source):
    with gate.sessions.begin() as session:
        session.add(
            TaskModel(
                id=1,
                uuid="active-task",
                job_uuid="job",
                status="running",
                worker="worker",
                attempt=1,
                scheduled_at=datetime.now(),
            )
        )
    with gate.writer("space", "agent-a"):
        with gate.sessions.begin() as session:
            require_current_trace_writers(session)
            session.execute(
                update(TraceDeletionActivityModel).values(
                    lease_until=datetime.now() - timedelta(days=1)
                )
            )
        with pytest.raises(Conflict, match="source_busy"):
            gate.prepare("recover", [source])
        assert gate.prepare("recover", [source], revoke_stale=True)
        with (
            pytest.raises(Conflict, match="source_writer_revoked"),
            gate.sessions.begin() as session,
        ):
            require_current_trace_writers(session)
        with (
            pytest.raises(Conflict, match="source_writer_revoked"),
            gate.sessions.begin() as session,
        ):
            TaskTable(session).mark_succeeded("active-task", "worker", 1)
        gate.release("recover", [source])
    with gate.writer("space", "agent-a"), gate.sessions.begin() as session:
        require_current_trace_writers(session)
        assert session.get(TaskModel, 1).status == "running"


def test_withdraw_preserves_task_audit_and_retires_frozen_inputs(gate, source):
    occurred = datetime(2026, 12, 1)
    selection = {"mode": "explicit", "trace_ids": [source.trace_id]}
    with gate.sessions.begin() as session:
        session.add(
            DatasetModel(
                id=1,
                uuid="d",
                space_uuid="space",
                agent_uuid="agent-a",
                name="owned",
                type="signoz",
                spec={"managed_by": "aivision.quick_diagnosis", "trace_selection": selection},
            )
        )
        session.add(
            JobModel(
                id=1,
                uuid="j",
                space_uuid="space",
                agent_uuid="agent-a",
                name="owned",
                dataset_uuid="d",
                trigger_type="manual",
                status="enabled",
                spec={"managed_by": "aivision.quick_diagnosis"},
            )
        )
        session.add(
            TaskModel(
                id=1,
                uuid="t",
                job_uuid="j",
                status="succeeded",
                scheduled_at=occurred,
                started_at=occurred,
                finished_at=occurred,
                attempt=1,
                stats={"private": source.trace_id},
                execution_snapshot={
                    "dataset": {"spec": {"trace_selection": selection}},
                    "execution_policy": {"fixed_trace_ids": [source.trace_id]},
                    "comparison": {"before_trace_ids": [source.trace_id]},
                },
            )
        )
    assert gate.prepare("command", [source])
    gate.capture("command", [source], {"t"})
    gate.withdraw("command", [source])
    gate.withdraw("command", [source])
    gate.release("command", [source])
    with gate.sessions() as session:
        task = session.get(TaskModel, 1)
        dataset = session.get(DatasetModel, 1)
        assert task.status == "succeeded" and task.finished_at == occurred
        assert task.stats is None
        assert task.execution_snapshot["source_data_deleted"]
        assert source.trace_id not in str(task.execution_snapshot)
        assert dataset.spec["trace_selection"]["trace_ids"] == []


def test_source_resolution_checks_exact_incarnation_and_uses_deletion_key(source):
    def resolve(request):
        assert request.url.path == "/v1/trace-deletions/resolve"
        assert request.headers["X-AIVision-Trace-Deletion-Key"] == "test-key"
        return httpx.Response(
            200,
            json={
                "phase": "open",
                "sources": [{"trace_id": source.trace_id, "source_id": "2", "agent_id": "agent-b"}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(resolve)) as client:
        store = NativeTraceDeletionClient("http://signoz", "test-key", source.org_id, client=client)
        assert not store.is_current(source)


def test_native_diagnosis_requires_the_physical_space_predicate():
    service = object.__new__(NativeTraceDeletion)
    service.native_table, service.native_schema = "signoz_traces", "signoz"
    scoped = {
        "query": {"table": "signoz.signoz_traces"},
        "space_filter": "space",
        "space_column": "space_id",
    }
    assert service.is_native_dataset(scoped, "space")
    with pytest.raises(Validation, match="verified Space binding"):
        service.is_native_dataset({**scoped, "space_column": "attributes.space_id"}, "space")
    with pytest.raises(Validation, match="verified Space binding"):
        service.is_native_dataset({**scoped, "space_filter": "other-space"}, "space")
    assert not service.is_native_dataset({"query": {"table": "external_spans"}}, "space")


def test_recovery_requires_the_exact_prepared_data_plane_command(source):
    def state(request):
        assert request.url.path == "/v1/trace-deletions/state"
        return httpx.Response(
            200,
            json={
                "phase": "prepared",
                "sources": [
                    {
                        "org_id": source.org_id,
                        "space_id": source.space_id,
                        "agent_id": source.agent_id,
                        "trace_id": source.trace_id,
                        "source_id": "replacement",
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(state)) as client:
        api = NativeTraceDeletionClient("http://signoz", "test-key", source.org_id, client=client)
        with pytest.raises(Conflict, match="trace_not_deletable"):
            api.verify_command("request", [source], {"prepared"})


def test_prepare_rejects_unbound_existing_record_without_withdrawing_it(gate, source):
    # The SigNoz reader has already selected candidate copies by their target ID.
    class Evidence:
        def query(self, sql, **kwargs):
            assert "target_id" in sql and "record.body" in sql
            assert kwargs["parameters"]["id_0"] == source.trace_id
            return [
                {
                    "task_uuid": "t",
                    "span_name": "diagnosis_record",
                    "target_trace_id": source.trace_id,
                    "source_refs": None,
                }
            ]

    class Verify:
        def verify_command(self, command, refs, phases):
            assert (command, refs, phases) == ("cmd", [source], {"prepared"})

    service = object.__new__(NativeTraceDeletion)
    service.native_table, service.gate = "signoz_traces", gate
    service.sources = Verify()
    with pytest.raises(Conflict, match="trace_not_deletable"):
        service.prepare_copies("cmd", [source], Evidence(), SignozObDialect(org_id=source.org_id))
    with gate.writer(source.space_id, source.agent_id):
        pass


def test_association_of_reused_id_does_not_retire_foreign_task(gate, source):
    recreated = NativeTraceSource("org", "space", "agent-b", source.trace_id, "2")

    class Evidence:
        def query(self, sql, **kwargs):
            return [
                {
                    "task_uuid": task,
                    "span_name": "diagnosis_record",
                    "target_trace_id": source.trace_id,
                    "source_refs": encode_source_refs([ref]),
                    "publisher": "true",
                }
                for task, ref in (("old", source), ("new", recreated))
            ]

    service = object.__new__(NativeTraceDeletion)
    service.native_table, service.gate = "signoz_traces", gate
    selected = service._telemetry_task_ids(
        [source], Evidence(), SignozObDialect(org_id=source.org_id)
    )
    assert selected == {"old"}


def test_native_database_serializes_delete_and_diagnostic_publication(engine, source):
    gate = TraceDeletionGate(sessionmaker(engine))
    entered, finish = Event(), Event()

    def publish():
        with gate.writer(source.space_id, source.agent_id):
            entered.set()
            assert finish.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        writer = executor.submit(publish)
        try:
            assert entered.wait(timeout=5)
            with pytest.raises(Conflict, match="source_busy"):
                gate.prepare("runtime-gate", [source])
        finally:
            finish.set()
        writer.result(timeout=5)
    assert gate.prepare("runtime-gate", [source])
    with gate.writer(source.space_id, "agent-b"):
        with pytest.raises(Conflict, match="source_busy"):
            with gate.writer(source.space_id, source.agent_id):
                pytest.fail("writer entered a closed gate")
    gate.release("runtime-gate", [source])


def test_native_database_reports_only_retired_succeeded_task_stats(session):
    scheduled = datetime(2026, 12, 1, 12)
    for uuid, status, snapshot in (
        ("retired", "succeeded", {"source_data_deleted": True}),
        ("current", "succeeded", {}),
        ("pending-retired", "pending", {"source_data_deleted": True}),
    ):
        session.add(
            TaskModel(
                uuid=uuid,
                job_uuid="job-retired",
                status=status,
                scheduled_at=scheduled,
                execution_snapshot=snapshot,
            )
        )
    session.commit()
    table = TaskTable(session)
    assert table.retired_trace_stat_ids(
        "job-retired", scheduled - timedelta(hours=1), scheduled + timedelta(hours=1)
    ) == ["retired"]
    assert table.retired_trace_stat_ids(
        "job-retired",
        scheduled - timedelta(hours=2),
        scheduled - timedelta(hours=1),
        published_task_ids=["retired", "current"],
    ) == ["retired"]
