"""Execution evidence for an authorized page of explicit selection receipts."""

from sqlalchemy import select

from agentlens.domain.errors import ExternalUnavailable, Validation
from agentlens.domain.task_stats import canonical_task_stats
from agentlens.infra.ob.models import JobModel, TaskModel
from agentlens.infra.signoz.client import SignozQueryError
from agentlens.service.execution_snapshot import snapshot_definitions
from agentlens.service.quick_runs import MANAGED_BY


def _all_skipped(stats, definition, selection_size):
    if not stats or not definition or stats.get("source_complete") is False:
        return False
    source = stats["source"]
    if (
        source.get("total") != selection_size
        or source.get("invalid")
        or source.get("projection_failed")
    ):
        return False
    counters = stats["diagnosers"].get(definition["uuid"], {})
    metrics = {m["name"] for m in definition["metrics"]}
    return (
        bool(metrics)
        and counters.keys() == metrics
        and all(
            count["total"] == 0 and count.get("skipped") == selection_size
            for count in counters.values()
        )
    )


def trace_run_history(session, records, *, space_uuid, agent_uuid, trace_id, receipts):
    requested = {r["task_uuid"]: r for r in receipts}
    stmt = (
        select(TaskModel, JobModel)
        .join(JobModel, JobModel.uuid == TaskModel.job_uuid)
        .where(
            TaskModel.uuid.in_(requested),
            JobModel.space_uuid == space_uuid,
            JobModel.agent_uuid == agent_uuid,
        )
    )
    items = {}
    checks_by_identity = {}
    for task, job in session.execute(stmt):
        receipt = requested.get(task.uuid)
        snap = task.execution_snapshot or {}
        ids = (snap.get("execution_policy") or {}).get("fixed_trace_ids", [])
        spec = job.spec or {}
        identity = spec.get("quick_receipt") or {}
        if (
            not receipt
            or job.space_uuid != space_uuid
            or job.agent_uuid != agent_uuid
            or spec.get("managed_by") != MANAGED_BY
            or job.uuid != receipt["job_uuid"]
            or job.dataset_uuid != receipt["dataset_uuid"]
            or ids != receipt["trace_ids"]
            or trace_id not in ids
            or any(
                identity.get(k) != receipt[k]
                for k in ("receipt_uuid", "task_uuid", "job_uuid", "dataset_uuid")
            )
        ):
            continue
        try:
            definitions = snapshot_definitions(snap)
        except (Validation, TypeError, KeyError, ValueError):
            definitions = {}
        stats = canonical_task_stats(task.stats) if task.status == "succeeded" else None
        checks = []
        for uuid in definitions or job.diagnoser_uuids:
            definition = definitions.get(uuid)
            check = {
                "diagnoser_uuid": uuid,
                "name": definition["name"] if definition else None,
                "outcome": "skipped" if _all_skipped(stats, definition, len(ids)) else "unknown",
                "record_uuid": None,
            }
            checks.append(check)
            checks_by_identity[(job.uuid, task.uuid, task.attempt, uuid)] = check
        items[task.uuid] = {"status": task.status, "checks": checks}

    try:
        rows = records.trace_history_records(list(items), trace_id) if items else []
    except SignozQueryError as exc:
        raise ExternalUnavailable("Diagnosis record history unavailable") from exc
    for row in rows:
        if row["target_type"] != "trace" or row["target_id"] != trace_id:
            continue
        check = checks_by_identity.get(
            (row["job_uuid"], row["task_uuid"], int(row["attempt"] or 0), row["diagnoser_uuid"])
        )
        if check and row["verdict"] in ("good", "bad", "failed"):
            check.update(outcome=row["verdict"], record_uuid=row["uuid"])
    return items
