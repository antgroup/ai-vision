"""Batch checkpoints for deterministic rule Tasks over a fixed input set."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from agentlens.domain.check_evidence import CheckExamples
from agentlens.domain.specialist_policy import canonical_digest
from agentlens.domain.task_stats import canonical_task_stats

CHECKPOINT_SCHEMA_VERSION = 1
DEFAULT_CHECKPOINT_INTERVAL = 10


class StaleCheckpointWriter(Exception):
    """The caller no longer owns the RUNNING attempt; stop without changing Task state."""


class CheckpointSnapshotChanged(Exception):
    """The current attempt cannot finish against a changed execution snapshot."""


@dataclass(frozen=True)
class CheckpointBinding:
    task_uuid: str
    executor_revision: str
    snapshot_digest: str
    input_digest: str
    total_inputs: int
    interval: int


def input_identity(
    *,
    dataset_type: str,
    table: str,
    window_start: str | None,
    window_end: str | None,
    business_time: datetime,
    ordered_target_ids: list[str],
) -> dict:
    return {
        "dataset_type": dataset_type,
        "table": table,
        "window_start": window_start,
        "window_end": window_end,
        "business_time": business_time.isoformat(),
        "ordered_target_ids": list(ordered_target_ids),
    }


def checkpoint_due(completed: int, total: int, interval: int) -> bool:
    return 0 < completed <= total and completed % interval == 0


def build_checkpoint(
    binding: CheckpointBinding,
    *,
    worker: str,
    attempt: int,
    completed: int,
    last_target_id: str,
    saved_records: int,
    acc_state: dict,
    committed_at: datetime,
) -> dict:
    payload = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "binding": asdict(binding),
        "owner": {"worker": worker, "attempt": attempt},
        "committed_at": committed_at.isoformat(),
        "completed": completed,
        "last_target_id": last_target_id,
        "saved_records": saved_records,
        "acc": acc_state,
    }
    payload["digest"] = canonical_digest(payload)
    return payload


def checkpoint_intact(payload: dict) -> bool:
    return payload.get("digest") == canonical_digest(
        {key: value for key, value in payload.items() if key != "digest"}
    )


def _resume_state(payload: dict, definitions: dict, target_ids: list[str]) -> dict | None:
    completed = payload["completed"]
    acc = payload.get("acc")
    if not isinstance(acc, dict) or "observed_window_ids" not in acc:
        return None
    hydrated = acc.get("hydrated")
    span_digest = acc.get("span_digest")
    if (
        not isinstance(span_digest, str)
        or len(span_digest) != 64
        or not isinstance(hydrated, str)
        or len(hydrated) != completed
        or set(hydrated) - {"0", "1"}
    ):
        return None
    stats = canonical_task_stats(acc.get("stats"))
    if (
        not stats
        or stats.get("diagnoser_definitions") != definitions
        or stats["source"].get("total") != len(target_ids)
        or stats["source"]["invalid"] + stats["source"]["projection_failed"] > completed
    ):
        return None
    evaluations = 0
    for uuid, definition in definitions.items():
        metrics = stats["diagnosers"].get(uuid, {})
        skipped = sum(stats["skip_reasons"].get(uuid, {}).values())
        evaluated = {counts.get("evaluate", 0) for counts in metrics.values()}
        if (
            len(metrics) != len(definition["metrics"])
            or len(evaluated) != 1
            or any(
                counts.get("skipped", 0) != skipped or counts["total"] + skipped != completed
                for counts in metrics.values()
            )
        ):
            return None
        evaluations += evaluated.pop()
    if payload["saved_records"] > evaluations:
        return None

    owner_stats = acc.get("owner_stats")
    if not isinstance(owner_stats, dict) or any(
        not isinstance(key, str)
        or canonical_task_stats(value) is None
        or value.get("diagnoser_definitions") != definitions
        for key, value in owner_stats.items()
    ):
        return None
    examples = acc.get("check_examples")
    if not isinstance(examples, dict) or examples.keys() - owner_stats.keys() - {""}:
        return None
    prefix = set(target_ids[:completed])
    groups = {scope: CheckExamples.model_validate(group) for scope, group in examples.items()}
    for group in groups.values():
        if any(
            check.trace_id not in prefix or check.diagnoser_uuid not in definitions
            for check in (*group.skipped, *group.evaluated)
        ):
            return None
    observed = acc["observed_window_ids"]
    if observed is not None and (not isinstance(observed, list) or not prefix.issuperset(observed)):
        return None
    failures = acc.get("consecutive_failures")
    if not isinstance(failures, dict) or any(
        key not in definitions or type(value) is not int or not 0 <= value <= completed
        for key, value in failures.items()
    ):
        return None
    return {**acc, "check_examples": groups}


def validate_resume(
    payload: dict | None,
    binding: CheckpointBinding,
    ordered_target_ids: list[str],
    *,
    attempt: int,
    definitions: dict,
) -> tuple[dict | None, str | None]:
    """Return a checkpoint ready to restore, or a rejection reason."""
    if payload is None:
        return None, "absent"
    if not isinstance(payload, dict) or payload.get("schema_version") != CHECKPOINT_SCHEMA_VERSION:
        return None, "schema"
    stored = payload.get("binding")
    if not isinstance(stored, dict):
        return None, "schema"
    expected = asdict(binding)
    for field_name, reason in (
        ("task_uuid", "task"),
        ("snapshot_digest", "snapshot"),
        ("executor_revision", "executor_revision"),
        ("input_digest", "input"),
        ("total_inputs", "input"),
        ("interval", "interval"),
    ):
        if stored.get(field_name) != expected[field_name]:
            return None, reason
    owner = payload.get("owner")
    if (
        set(stored) != set(expected)
        or not isinstance(owner, dict)
        or type(owner.get("attempt")) is not int
        or not 1 <= owner["attempt"] < attempt
        or not isinstance(owner.get("worker"), str)
        or not owner["worker"]
    ):
        return None, "schema"
    try:
        datetime.fromisoformat(payload.get("committed_at"))
    except (TypeError, ValueError):
        return None, "schema"
    completed = payload.get("completed")
    saved_records = payload.get("saved_records")
    if (
        type(completed) is not int
        or len(ordered_target_ids) != binding.total_inputs
        or not checkpoint_due(completed, binding.total_inputs, binding.interval)
        or type(saved_records) is not int
        or not 0 <= saved_records <= completed * len(definitions)
    ):
        return None, "range"
    if payload.get("last_target_id") != ordered_target_ids[completed - 1]:
        return None, "last_target"
    try:
        if not checkpoint_intact(payload):
            return None, "state"
        state = _resume_state(payload, definitions, ordered_target_ids)
    except (TypeError, ValueError):
        return None, "state"
    if state is None:
        return None, "state"
    return {**payload, "acc": state}, None
