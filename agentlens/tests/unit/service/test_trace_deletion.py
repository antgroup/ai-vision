import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call

import httpx
import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

import agentlens.service.trace_deletion as trace_deletion
from agentlens.domain.check_evidence import CheckExamples
from agentlens.domain.errors import Conflict, ExternalUnavailable, Validation
from agentlens.domain.trace_source import (
    SOURCE_REFS_ATTRIBUTE,
    NativeTraceSource,
    encode_source_refs,
)
from agentlens.infra.antcollector import InMemoryAntcollectorClient
from agentlens.infra.ob.models import (
    Base,
    DatasetModel,
    JobModel,
    TaskModel,
    TraceDeletionActivityModel,
)
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers
from agentlens.infra.signoz.client import InMemorySignozClient
from agentlens.infra.signoz.dialect import FlatColumnDialect, SignozObDialect
from agentlens.infra.signoz.ob_client import flatten_signoz_row
from agentlens.infra.signoz.trace_deletion import NativeTraceDeletionClient
from agentlens.service.task_stats_store import TaskStatsSnapshot, TaskStatsStore
from agentlens.service.trace_deletion import (
    NativeTraceDeletion,
    QuickRunReceiptAssociation,
    TraceDeletionGate,
)
from agentlens.web.routes.dataset import get_dataset
from agentlens.web.routes.diagnosis_stats import list_diagnosis_stats
from tests.unit.service.test_diagnosis_stats_service import _v3_stats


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


def test_withdraw_discovers_checkpoint_only_window_copies_by_incarnation(gate, source):
    last = replace(source, trace_id="b" * 32)
    with gate.sessions.begin() as session:
        session.add(
            JobModel(
                id=1,
                uuid="job",
                space_uuid=source.space_id,
                agent_uuid=source.agent_id,
                name="window",
                dataset_uuid="dataset",
                trigger_type="manual",
                status="enabled",
            )
        )
        for index, ref in enumerate((source, replace(source, source_id="2")), start=1):
            state = {
                "observed_window_ids": [],
                "check_examples": {"": {"skipped": [], "evaluated": [{"trace_id": ref.trace_id}]}},
            }
            state["native_trace_sources"] = trace_deletion.checkpoint_sources(
                state, last.trace_id, {ref.trace_id: ref, last.trace_id: last}
            )
            session.add(
                TaskModel(
                    id=index,
                    uuid=f"task-{index}",
                    job_uuid="job",
                    status="pending",
                    scheduled_at=datetime.now(),
                    execution_snapshot={},
                    task_checkpoint={"last_target_id": last.trace_id, "acc": state},
                )
            )
    deletion = object.__new__(NativeTraceDeletion)
    deletion.native_table, deletion.gate = "signoz_traces", gate
    deletion.sources = Mock()
    evidence = Mock()
    evidence.query.return_value = []
    deletion.prepare_copies("cmd", [source], evidence, SignozObDialect(org_id=source.org_id))
    assert deletion.withdraw_copies("cmd", [source])
    with gate.sessions() as session:
        retired = session.get(TaskModel, 1)
        assert retired.execution_snapshot["source_data_deleted"]
        assert retired.task_checkpoint is None
        assert session.get(TaskModel, 2).task_checkpoint["last_target_id"] == last.trace_id


def test_bounded_task_withdrawal_resumes_without_opening_the_gate(gate, source, monkeypatch):
    monkeypatch.setattr(trace_deletion, "TRACE_DELETION_BATCH_SIZE", 2, raising=False)
    with gate.sessions.begin() as session:
        session.add(
            JobModel(
                id=1,
                uuid="job",
                space_uuid=source.space_id,
                agent_uuid=source.agent_id,
                name="Quality Board",
                dataset_uuid="dataset",
                trigger_type="manual",
                status="enabled",
            )
        )
        session.add_all(
            TaskModel(
                id=index,
                uuid=f"task-{index}",
                job_uuid="job",
                status="succeeded",
                scheduled_at=datetime.now(),
                stats={"count": index},
                execution_snapshot={},
            )
            for index in (1, 2, 3)
        )
    gate.prepare("command", [source])
    gate.capture("command", [source], {"task-1", "task-2", "task-3"})
    retire_task = trace_deletion._retire_task

    def interrupt_batch(task):
        retire_task(task)
        if task.uuid == "task-2":
            raise TimeoutError

    with monkeypatch.context() as staged:
        staged.setattr(trace_deletion, "_retire_task", interrupt_batch)
        with pytest.raises(TimeoutError):
            gate.withdraw("command", [source])
    with gate.sessions() as session:
        assert session.get(TaskModel, 1).stats == {"count": 1}

    assert gate.withdraw("command", [source]) is False
    with gate.sessions() as session:
        assert session.get(TaskModel, 1).execution_snapshot["source_data_deleted"]
        assert session.get(TaskModel, 2).execution_snapshot["source_data_deleted"]
        assert session.get(TaskModel, 3).stats == {"count": 3}
    with pytest.raises(Conflict, match="source_busy"), gate.writer("space", "agent-a"):
        pass

    assert gate.withdraw("command", [source]) is True
    assert gate.withdraw("command", [source]) is True
    with gate.sessions() as session:
        assert session.get(TaskModel, 3).execution_snapshot["source_data_deleted"]
    with pytest.raises(Conflict, match="source_busy"), gate.writer("space", "agent-a"):
        pass
    gate.release("command", [source])
    with gate.writer("space", "agent-a"):
        assert gate.withdraw("command", [source]) is True


def test_source_resolution_checks_exact_incarnation_and_uses_deletion_key(source):
    replacement = NativeTraceSource(source.org_id, source.space_id, "agent-b", source.trace_id, "2")

    def resolve(request):
        assert request.url.path == "/v1/trace-deletions/resolve"
        assert request.headers["X-AIVision-Trace-Deletion-Key"] == "test-key"
        return httpx.Response(
            200,
            json={
                "phase": "open",
                "sources": [asdict(replacement)],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(resolve)) as client:
        store = NativeTraceDeletionClient("http://signoz", "test-key", source.org_id, client=client)
        assert store.resolve(source.space_id, [source.trace_id]) == {source.trace_id: replacement}
        assert not store.is_current(source)


@pytest.mark.parametrize("field", ["org_id", "space_id"])
def test_source_resolution_rejects_returned_scope_mismatch(source, field):
    def resolve(_):
        return httpx.Response(
            200,
            json={"phase": "open", "sources": [{**asdict(source), field: "wrong-scope"}]},
        )

    with httpx.Client(transport=httpx.MockTransport(resolve)) as client:
        store = NativeTraceDeletionClient("http://signoz", "test-key", source.org_id, client=client)
        with pytest.raises(ExternalUnavailable, match="native Trace source resolution unavailable"):
            store.resolve(source.space_id, [source.trace_id])


def test_verified_retained_receipt_withdraws_dataset_after_task_expiry(gate, source):
    recorded = []
    old_finished = datetime(2026, 10, 1)
    with gate.sessions.begin() as session:
        for index, prefix, agent in ((1, "old", source.agent_id), (2, "reused", "agent-b")):
            receipt = QuickRunReceiptAssociation(
                receipt_uuid=f"{prefix}-receipt",
                dataset_uuid=f"{prefix}-dataset",
                job_uuid=f"{prefix}-job",
                task_uuid=f"{prefix}-task",
                agent_uuid=agent,
            )
            recorded.append(receipt)
            session.add_all(
                [
                    DatasetModel(
                        id=index,
                        uuid=receipt.dataset_uuid,
                        space_uuid=source.space_id,
                        agent_uuid=agent,
                        name=receipt.dataset_uuid,
                        type="signoz",
                        spec={
                            "managed_by": "aivision.quick_diagnosis",
                            "quick_receipt_uuid": receipt.receipt_uuid,
                            "trace_selection": {"mode": "explicit", "trace_ids": [source.trace_id]},
                        },
                    ),
                    JobModel(
                        id=index,
                        uuid=receipt.job_uuid,
                        space_uuid=source.space_id,
                        agent_uuid=agent,
                        name=receipt.job_uuid,
                        dataset_uuid=receipt.dataset_uuid,
                        trigger_type="manual",
                        status="enabled",
                        spec={
                            "managed_by": "aivision.quick_diagnosis",
                            "quick_receipt": {
                                key: getattr(receipt, key)
                                for key in ("receipt_uuid", "dataset_uuid", "job_uuid", "task_uuid")
                            },
                        },
                    ),
                    TaskModel(
                        id=index,
                        uuid=receipt.task_uuid,
                        job_uuid=receipt.job_uuid,
                        status="succeeded",
                        scheduled_at=old_finished,
                        finished_at=old_finished,
                    ),
                ]
            )

    with gate.sessions() as session:
        tasks = TaskTable(session)
        assert tasks.delete_expired_terminal(cutoff=datetime(2026, 12, 1), batch_size=250) == (2, 2)
        assert tasks.get_by_uuid(recorded[0].task_uuid) is None
        assert get_dataset(recorded[0].dataset_uuid, DatasetTable(session)).spec["trace_selection"][
            "trace_ids"
        ] == [source.trace_id]

    assert gate.prepare("cmd", [source])
    gate.capture("cmd", [source], {recorded[0].task_uuid})
    deletion = object.__new__(NativeTraceDeletion)
    deletion.gate, deletion.sources = gate, Mock()
    with pytest.raises(Conflict, match="trace_not_deletable"):
        deletion.validate_receipts(
            "cmd",
            [source],
            [recorded[0], replace(recorded[1], receipt_uuid=recorded[0].receipt_uuid)],
        )
    with pytest.raises(Conflict, match="trace_not_deletable"):
        deletion.validate_receipts("cmd", [source], recorded)
    with pytest.raises(Conflict, match="trace_not_deletable"):
        deletion.withdraw_receipts("cmd", [source], recorded)
    not_provisioned = QuickRunReceiptAssociation(
        "unprovisioned-receipt", "missing-dataset", "missing-job", "missing-task", source.agent_id
    )
    receipts = [recorded[0], not_provisioned]
    deletion.validate_receipts("cmd", [source], receipts)
    with gate.sessions() as session:
        retained = session.get(DatasetModel, 1)
        assert retained.spec["trace_selection"]["trace_ids"] == [source.trace_id]

    for _ in range(2):
        deletion.withdraw_receipts("cmd", [source], receipts)
        with gate._command("cmd", [source]) as (_, entry, _, _, _):
            assert entry.phase == "prepared"
    assert deletion.withdraw_copies("cmd", [source])
    assert deletion.sources.verify_command.call_args_list == [
        call("cmd", [source], {"prepared"}),
        call("cmd", [source], {"prepared"}),
        call("cmd", [source], {"committed", "complete"}),
        call("cmd", [source], {"prepared"}),
        call("cmd", [source], {"committed", "complete"}),
        call("cmd", [source], {"committed", "complete"}),
        call("cmd", [source], {"committed", "complete"}),
    ]
    with gate.sessions() as session:
        datasets = DatasetTable(session)
        withdrawn = get_dataset(recorded[0].dataset_uuid, datasets)
        assert withdrawn.spec["trace_selection"] == {"mode": "explicit", "trace_ids": []}
        assert withdrawn.spec["source_data_deleted"] is True
        assert get_dataset(recorded[1].dataset_uuid, datasets).spec["trace_selection"][
            "trace_ids"
        ] == [source.trace_id]


@pytest.mark.parametrize("owner_id", [None, "owner"])
def test_anonymous_snapshot_withdraws_by_exact_source_without_bad_case(gate, source, owner_id):
    source = NativeTraceSource(source.org_id, source.space_id, source.agent_id, "c" * 32, "1")
    newer = NativeTraceSource(source.org_id, source.space_id, "agent-b", source.trace_id, "2")
    with gate.sessions.begin() as session:
        session.add(
            JobModel(
                id=1,
                uuid="job",
                space_uuid=source.space_id,
                agent_uuid=source.agent_id,
                name="Quality Board",
                dataset_uuid="dataset",
                trigger_type="manual",
                status="enabled",
            )
        )
        for index, task in enumerate(("old", "reused"), 1):
            session.add(
                TaskModel(
                    id=index,
                    uuid=task,
                    job_uuid="job",
                    status="succeeded",
                    scheduled_at=datetime.now(),
                    stats={"score": 5},
                    execution_snapshot={},
                )
            )

    telemetry = {}
    store = TaskStatsStore(
        InMemorySignozClient(telemetry),
        InMemoryAntcollectorClient(telemetry),
        table="signoz_traces",
        service_token="test-key",
    )
    stats = _v3_stats()
    stats["skip_reasons"] = {"dg-old": {"missing_required_evidence": 1}}
    stats["diagnosers"]["dg-old"]["quality"]["skipped"] = 1
    if owner_id:
        stats["source"] = {}
    for task, ref in (("old", source), ("reused", newer)):
        dataset = {
            "uuid": "dataset",
            "space_uuid": ref.space_id,
            "agent_uuid": ref.agent_id,
            "type": "signoz",
        }
        dataset["spec"] = {
            "query": {"table": "signoz_traces"},
            "scope_type": "personal",
            "space_column": "space_id",
            "space_filter": ref.space_id,
            "agent_product_column": "agent_product",
            "agent_product_filter": "product",
            "username_column": "user_id",
            "username": "subject",
        }
        store.write_snapshot(
            TaskStatsSnapshot(
                task,
                "job",
                1,
                "succeeded",
                "owner" if owner_id else "global",
                owner_id or "",
                stats,
                period=datetime.now(),
                space_uuid=ref.space_id,
                check_examples=CheckExamples.model_validate(
                    {
                        "skipped": [
                            {
                                "trace_id": ref.trace_id,
                                "diagnoser_uuid": "dg-old",
                                "phase": "pre_evaluate",
                                "reason": "missing_required_evidence",
                                "evidence": [],
                            }
                        ]
                    }
                ),
            ),
            execution_snapshot={
                "job": {
                    "uuid": "job",
                    "dataset_uuid": "dataset",
                    "space_uuid": ref.space_id,
                    "agent_uuid": ref.agent_id,
                },
                "dataset": dataset,
            },
            observed_window_ids={ref.trace_id},
            source_refs={ref.trace_id: ref},
        )

    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(f"""CREATE TABLE signoz_traces (name TEXT, space_id TEXT,
            `attributes.task_uuid` TEXT, `attributes.target_id` TEXT, `attributes.record.body` TEXT,
            `attributes.{SOURCE_REFS_ATTRIBUTE}` TEXT,
            `resource.attributes.aivision.internal.evidence_publisher` TEXT)""")
        for row in telemetry[store.table]:
            body = row["attributes.record.body"]
            assert json.loads(body)["window_checks"]["checks"]["skipped"][0]["trace_id"] is None
            assert source.trace_id not in body
            conn.execute(
                "INSERT INTO signoz_traces VALUES (?, ?, ?, NULL, ?, ?, 'true')",
                (
                    row["name"],
                    source.space_id,
                    row["attributes.task_uuid"],
                    body,
                    row[f"attributes.{SOURCE_REFS_ATTRIBUTE}"],
                ),
            )
        reader = SimpleNamespace(
            query=lambda sql, *, parameters, log_sql: [
                flatten_signoz_row(dict(row)) for row in conn.execute(sql, parameters)
            ]
        )
        deletion = object.__new__(NativeTraceDeletion)
        deletion.native_table, deletion.gate, deletion.sources = store.table, gate, Mock()
        deletion.prepare_copies("cmd", [source], reader, FlatColumnDialect())
        deletion.withdraw_copies("cmd", [source])

    with gate.sessions() as session:
        tasks = TaskTable(session)
        affected = tasks.get_by_uuid("old")
        assert affected.execution_snapshot["source_data_deleted"] is True
        assert affected.stats is None
        unrelated = tasks.get_by_uuid("reused")
        assert unrelated.execution_snapshot == {}
        assert unrelated.stats == {"score": 5}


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
                    "evidence_kind": "diagnosis_record",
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


@pytest.mark.parametrize("nested", [False, True])
def test_prepare_rejects_unbound_legacy_stats_examples(gate, source, nested):
    examples = {"check_examples": {"evaluated": [{"trace_id": source.trace_id}]}}
    body = {"stats": examples} if nested else examples
    evidence = Mock()
    evidence.query.return_value = [
        {
            "task_uuid": "task",
            "evidence_kind": "task_stats",
            "examples_body": json.dumps(body),
            "source_refs": None,
        }
    ]
    deletion = object.__new__(NativeTraceDeletion)
    deletion.native_table, deletion.gate, deletion.sources = "signoz_traces", gate, Mock()
    with pytest.raises(Conflict, match="trace_not_deletable"):
        deletion.prepare_copies("cmd", [source], evidence, SignozObDialect(org_id=source.org_id))


def test_association_of_reused_id_does_not_retire_foreign_task(gate, source):
    recreated = NativeTraceSource("org", "space", "agent-b", source.trace_id, "2")

    class Evidence:
        def query(self, sql, **kwargs):
            return [
                {
                    "task_uuid": task,
                    "evidence_kind": "diagnosis_record",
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


@pytest.mark.parametrize("owner_id", [None, "owner"])
@pytest.mark.parametrize("older_task_affected", [True, False])
def test_withdrawal_prevents_retired_stats_fallback(gate, source, owner_id, older_task_affected):
    period = datetime(2026, 12, 1, 12)
    old_task, new_task = "older-task", "newer-task"
    other = NativeTraceSource(source.org_id, source.space_id, source.agent_id, "b" * 32, "2")
    with gate.sessions.begin() as session:
        session.add(
            JobModel(
                id=1,
                uuid="job",
                space_uuid=source.space_id,
                agent_uuid=source.agent_id,
                name="Quality Board",
                dataset_uuid="dataset",
                trigger_type="manual",
                status="enabled",
            )
        )
        for index, task in enumerate((old_task, new_task), start=1):
            session.add(
                TaskModel(
                    id=index,
                    uuid=task,
                    job_uuid="job",
                    status="succeeded",
                    attempt=index,
                    scheduled_at=period,
                    execution_snapshot={},
                )
            )

    telemetry = {}
    stats_store = TaskStatsStore(
        InMemorySignozClient(telemetry),
        InMemoryAntcollectorClient(telemetry),
        table="signoz_traces",
    )
    stats = _v3_stats()
    stats["skip_reasons"] = {"dg-old": {"other": 1}}
    if owner_id:
        stats["source"] = {}
    latest_source = source if older_task_affected else other
    versions = (
        (old_task, 1, source if older_task_affected else other),
        (new_task, 1, source),
        (new_task, 2, latest_source),
    )
    for offset, (task, attempt, ref) in enumerate(versions, start=1):
        stats_store.write_snapshot(
            TaskStatsSnapshot(
                task,
                "job",
                attempt,
                "succeeded",
                "owner" if owner_id else "global",
                owner_id or "",
                stats,
                period=period,
                end_time=period + timedelta(minutes=offset),
                space_uuid=source.space_id,
            )
        )
        row = telemetry["signoz_traces"][-1]
        body = json.loads(row["attributes.record.body"])
        body["scoped_check_examples"] = {
            "evaluated": [
                {
                    "trace_id": ref.trace_id,
                    "diagnoser_uuid": "dg-old",
                    "good": 1,
                    "bad": 0,
                }
            ]
        }
        row["attributes.record.body"] = json.dumps(body)
        row[f"attributes.{SOURCE_REFS_ATTRIBUTE}"] = encode_source_refs([ref])

    rows = telemetry["signoz_traces"]
    # Model the SigNoz projection of all matching physical versions during prepare.
    evidence = Mock()
    evidence.query.return_value = [
        {
            "task_uuid": row["attributes.task_uuid"],
            "evidence_kind": row["name"],
            "examples_body": row["attributes.record.body"],
            "source_refs": row[f"attributes.{SOURCE_REFS_ATTRIBUTE}"],
            "publisher": True,
        }
        for row in rows
        if source.trace_id in row["attributes.record.body"]
    ]
    deletion = object.__new__(NativeTraceDeletion)
    deletion.native_table, deletion.gate = "signoz_traces", gate
    deletion.sources = Mock()

    def read(task_uuid=None):
        with gate.sessions() as session:
            return list_diagnosis_stats(
                diagnosers=None,
                jobs=JobTable(session),
                task_stats=stats_store,
                tasks=TaskTable(session),
                job_uuid="job",
                task_uuid=task_uuid,
                owner_id=owner_id,
                start_time=period.isoformat(),
                end_time=(period + timedelta(hours=1)).isoformat(),
                deletion=deletion,
            ).model_dump()

    before = read()
    assert [point["task_uuid"] for point in before["tasks"]] == [new_task]
    assert (
        before["tasks"][0]["check_examples"]["evaluated"][0]["trace_id"] == latest_source.trace_id
    )
    deletion.prepare_copies("cmd", [source], evidence, SignozObDialect(org_id=source.org_id))

    # Leave stale versions readable at the storage boundary after the latest is gone.
    rows.pop()
    deletion.withdraw_copies("cmd", [source])
    gate.release("cmd", [source])
    assert deletion.sources.verify_command.call_args_list == [
        call("cmd", [source], {"prepared"}),
        call("cmd", [source], {"committed", "complete"}),
    ]
    assert (
        stats_store.latest_succeeded(job_uuid="job", task_uuid=new_task, owner_id=owner_id).attempt
        == 1
    )
    exact = read(new_task)
    assert exact["tasks"] == []
    assert exact["source_data_deleted_tasks"] == [new_task]
    assert read()["tasks"] == []

    # Once all versions of the newer task are gone, the old task wins the same period.
    rows.pop()
    assert (
        stats_store.query_succeeded(
            job_uuid="job",
            owner_id=owner_id,
            start_time=period.isoformat(),
            end_time=(period + timedelta(hours=1)).isoformat(),
        )[0].task_uuid
        == old_task
    )
    result = read()
    if older_task_affected:
        assert result["tasks"] == []
        assert set(result["source_data_deleted_tasks"]) == {old_task, new_task}
    else:
        assert [point["task_uuid"] for point in result["tasks"]] == [old_task]
        assert result["source_data_deleted_tasks"] == [new_task]
        assert result["tasks"][0]["check_examples"]["evaluated"][0]["trace_id"] == other.trace_id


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
