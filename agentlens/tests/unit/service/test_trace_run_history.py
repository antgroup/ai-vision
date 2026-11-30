import json
import time
from copy import deepcopy
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from agentlens.domain.task_stats import new_task_stats
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.signoz.dialect import SignozObDialect
from agentlens.infra.signoz.ob_client import SignozObClient
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.execution_snapshot import snapshot_definitions
from agentlens.service.quick_runs import digest, preflight
from agentlens.web import deps
from tests.unit.service.test_quick_runs import scoped_payload


@pytest.fixture
def record_table(engine):
    # The production reader projects JSON attributes from the SigNoz OB schema.
    with engine.begin() as conn:
        conn.execute(
            text("""CREATE TABLE history_records (
            id BIGINT AUTO_INCREMENT PRIMARY KEY, org_id VARCHAR(64),
            space_id VARCHAR(64), span_name VARCHAR(64),
            `timestamp` BIGINT, attributes JSON)""")
        )
    try:
        yield DiagnosisRecordStore(
            SignozObClient("", engine=engine),
            Mock(),
            table="history_records",
            dialect=SignozObDialect(org_id="local"),
        )
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE history_records"))


def test_exact_record_and_historical_skip_on_seekdb_or_oceanbase(
    session, engine, record_table, client
):
    trace_id = "Trace:1.2"
    receipts = []
    tasks = []
    traces = Mock()
    client.app.dependency_overrides[deps.get_trace_store] = lambda: traces
    for ids in ([trace_id], [trace_id, "sibling"]):
        traces.read_explicit_trace_rows.return_value = [{"trace_id": id_} for id_ in ids]
        prepared = preflight(session, traces, {**scoped_payload(), "trace_ids": ids})
        receipt = {
            k: uuid4().hex for k in ("receipt_uuid", "dataset_uuid", "job_uuid", "task_uuid")
        }
        payload = {
            **prepared,
            **receipt,
            "request_identity": digest(receipt),
            "input_digest": digest(ids),
        }
        response = client.post("/api/v1/quick-runs", json=payload)
        assert response.status_code == 200, response.text
        accepted = response.json()
        assert client.post("/api/v1/quick-runs", json=payload).json() == accepted
        assert client.post(
            "/api/v1/runs/task-schedules", json={"task_uuids": [receipt["task_uuid"], uuid4().hex]}
        ).json() == {receipt["task_uuid"]: accepted["scheduled_at"]}
        receipts.append({**receipt, "trace_ids": ids})
        task = session.scalar(select(TaskModel).where(TaskModel.uuid == receipt["task_uuid"]))
        defs = snapshot_definitions(task.execution_snapshot)
        check, definition = next(iter(defs.items()))
        stats = new_task_stats(definitions=defs)
        stats["source"] = {"total": len(ids), "invalid": 0, "projection_failed": 0}
        stats["diagnosers"] = {
            check: {
                metric["name"]: {
                    "good": len(ids) - 1,
                    "bad": 0,
                    "failed": 0,
                    "total": len(ids) - 1,
                    "skipped": 1,
                }
                for metric in definition["metrics"]
            }
        }
        if len(ids) == 1:
            # A projection warning is separate from this check's recorded skip.
            stats["source_complete"] = False
            stats["source"]["projection_failed"] = 1
        task.status = "succeeded"
        task.attempt = 2
        task.stats = stats
        tasks.append(task)
    session.commit()

    client.app.dependency_overrides[deps.get_record_store] = lambda: record_table

    def history(**changes):
        args = {"space_uuid": "s", "agent_uuid": "a", "trace_id": trace_id, "receipts": receipts}
        response = client.post("/api/v1/runs/trace-history", json=args | changes)
        assert response.status_code == 200, response.text
        return response.json()

    skipped, mixed = tasks
    initial = history()
    assert initial[skipped.uuid]["checks"] == [
        {
            "diagnoser_uuid": check,
            "name": definition["name"],
            "outcome": "skipped",
            "record_uuid": None,
        }
    ]
    assert initial[mixed.uuid]["checks"][0]["outcome"] == "unknown"
    assert history(space_uuid="other") == history(agent_uuid="other") == {}
    for change in (
        {"job_uuid": uuid4().hex},
        {"dataset_uuid": uuid4().hex},
        {"receipt_uuid": uuid4().hex},
        {"trace_ids": [trace_id, "different"]},
    ):
        assert history(receipts=[receipts[1] | change]) == {}

    snapshot = mixed.execution_snapshot
    for path, wrong in (
        (("job", "uuid"), skipped.job_uuid),
        (("job", "dataset_uuid"), receipts[0]["dataset_uuid"]),
        (("job", "agent_uuid"), "other"),
        (("job", "space_uuid"), "other"),
        (("dataset", "uuid"), receipts[0]["dataset_uuid"]),
        (("dataset", "agent_uuid"), "other"),
        (("dataset", "space_uuid"), "other"),
        (("dataset", "spec", "trace_selection", "mode"), "filter"),
        (("dataset", "spec", "trace_selection", "trace_ids"), [trace_id]),
        (("execution_policy", "fixed_trace_ids"), [trace_id]),
        (("execution_policy", "kind"), "unbounded"),
    ):
        changed = deepcopy(snapshot)
        part = changed
        for key in path[:-1]:
            part = part[key]
        part[path[-1]] = wrong
        mixed.execution_snapshot = changed
        session.commit()
        assert list(history()) == [skipped.uuid], path
    mixed.execution_snapshot = snapshot
    session.commit()

    common = {
        "uuid": "matching",
        "job_uuid": mixed.job_uuid,
        "task_uuid": mixed.uuid,
        "target_type": "trace",
        "target_id": trace_id,
        "diagnoser_uuid": check,
        "attempt": mixed.attempt,
        "verdict": "good",
    }

    def insert(changes, *, org="local", space=None, age_days=0):
        with engine.begin() as conn:
            conn.execute(
                text("""INSERT INTO history_records
                       (org_id, space_id, span_name, `timestamp`, attributes)
                       VALUES (:org, :space, 'diagnosis_record', :ts, :attrs)"""),
                {
                    "org": org,
                    "space": space,
                    "ts": time.time_ns() - age_days * 86400 * 10**9,
                    "attrs": json.dumps(common | changes),
                },
            )

    for patch in (
        {"target_id": "sibling"},
        {"target_id": trace_id.lower()},
        {"attempt": 1},
        {"job_uuid": "other"},
        {"target_type": "session"},
    ):
        insert({"uuid": uuid4().hex, **patch})
    insert({"uuid": "other-org"}, org="another")
    insert({"uuid": "outside-detail-window"}, age_days=91)
    assert history()[mixed.uuid]["checks"][0]["outcome"] == "unknown"
    insert({"space_id": "other"}, space="s")
    insert({"space_id": "null"})
    insert({"record.body": json.dumps({"space_uuid": "other"})})
    insert({}, space="other")
    assert history()[mixed.uuid]["checks"][0] == {
        "diagnoser_uuid": check,
        "name": definition["name"],
        "outcome": "unknown",
        "record_uuid": None,
    }
    # A legacy row with no explicit Space is eligible only under exact immutable identities.
    insert({"space_id": None, "record.body": json.dumps({"space_uuid": None})})
    assert history()[mixed.uuid]["checks"][0]["record_uuid"] == "matching"
    insert({"space_id": "s", "record.body": json.dumps({"space_uuid": "s"})}, space="s")
    insert({"verdict": "bad", "space_id": "S"})  # newer version, wrong case
    insert({"verdict": "bad"}, space="other")  # cannot mask an earlier authorized version
    insert({"verdict": "bad", "job_uuid": skipped.job_uuid})
    assert history()[mixed.uuid]["checks"] == [
        {
            "diagnoser_uuid": check,
            "name": definition["name"],
            "outcome": "good",
            "record_uuid": "matching",
        }
    ]
    skipped.status = "running"
    session.commit()
    assert history()[skipped.uuid]["checks"][0]["outcome"] == "unknown"
    session.delete(skipped)
    session.commit()
    assert list(history()) == [mixed.uuid]
