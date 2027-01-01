"""Deterministic evaluation checkpoint contract, digests, and validation."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from agentlens.domain.check_evidence import CheckExamples
from agentlens.domain.enums import DiagnoserMode
from agentlens.domain.job import effective_job_spec
from agentlens.domain.task_stats import canonical_task_stats

CHECKPOINT_SCHEMA_VERSION = 1
DEFAULT_CHECKPOINT_BATCH_SIZE = 10
DEFAULT_CHECKPOINT_TTL_SEC = 86_400

_REQUIRED_STATE_KEYS = frozenset(
    {
        "stats",
        "owner_stats",
        "check_examples",
        "observed_window_ids",
        "consecutive_failures",
    }
)


@dataclass(frozen=True)
class TaskCheckpoint:
    task_uuid: str
    worker: str
    attempt: int
    schema_version: int
    input_digest: str
    config_digest: str
    batch_size: int
    total_inputs: int
    completed_count: int
    saved_records: int
    state: dict[str, Any]
    expires_at: datetime
    gmt_create: datetime | None = None
    gmt_modified: datetime | None = None


def _canonical_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("checkpoint digest input must not contain NaN or Infinity")
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_value(val)
            for key, val in sorted(value.items(), key=lambda item: str(item[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        normalized = [_canonical_value(item) for item in value]
        return sorted(
            normalized,
            key=lambda item: json.dumps(
                item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ),
        )
    return str(value)


def canonical_digest(payload: Any) -> str:
    raw = json.dumps(
        _canonical_value(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_deterministic_rule_evaluation(
    diagnosers: Sequence[Any],
    *,
    dataset_spec: Mapping[str, Any] | None = None,
    execution_policy: Mapping[str, Any] | None = None,
) -> bool:
    """Check whether a Task is eligible for deterministic rule batch checkpointing."""
    if execution_policy is not None:
        return False
    if isinstance(dataset_spec, Mapping) and dataset_spec.get("trace_selection") is not None:
        return False
    present = [d for d in diagnosers if d is not None]
    return bool(present) and all(d.mode == DiagnoserMode.RULE for d in present)


def compute_input_digest(
    *,
    target_ids: Sequence[str],
    window: tuple[str | None, str | None],
    phase1_rows_by_target: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    selector_metadata: Mapping[str, Any] | None = None,
) -> str:
    """Canonical SHA-256 fingerprint of the ordered fixed input set."""
    ordered_ids = [str(tid) for tid in target_ids]
    rows_map = phase1_rows_by_target or {}
    meta_map = selector_metadata or {}
    items = []
    for tid in ordered_ids:
        entry: dict[str, Any] = {"target_id": tid}
        if tid in rows_map:
            entry["rows"] = list(rows_map[tid])
        if tid in meta_map:
            meta = meta_map[tid]
            entry["selector_meta"] = {
                "exp_ver_id": str(getattr(meta, "exp_ver_id", "") or ""),
                "model": str(getattr(meta, "model", "") or ""),
            }
        items.append(entry)
    return canonical_digest(
        {
            "version": CHECKPOINT_SCHEMA_VERSION,
            "window": [window[0], window[1]],
            "items": items,
        }
    )


def compute_config_digest(
    *,
    execution_snapshot: dict[str, Any] | None,
    job: Any,
    dataset: Any,
    diagnosers: Sequence[Any],
) -> str:
    """Canonical SHA-256 fingerprint of frozen or resolved execution configuration."""
    if execution_snapshot is not None:
        normalized_snapshot = {
            k: v for k, v in execution_snapshot.items() if k != "source_data_deleted"
        }
        return canonical_digest(
            {
                "kind": "execution_snapshot",
                "snapshot": normalized_snapshot,
            }
        )
    return canonical_digest(
        {
            "kind": "legacy",
            "job": {
                "uuid": getattr(job, "uuid", ""),
                "spec": effective_job_spec(getattr(job, "spec", None)),
            },
            "dataset": {
                "uuid": getattr(dataset, "uuid", ""),
                "type": getattr(getattr(dataset, "type", None), "value", ""),
                "spec": getattr(dataset, "spec", None) or {},
            },
            "diagnosers": [
                {
                    "uuid": d.uuid,
                    "type": d.type.value,
                    "mode": d.mode.value,
                    "version": d.version,
                    "spec": d.spec or {},
                }
                for d in diagnosers
                if d is not None
            ],
        }
    )


def validate_checkpoint(
    checkpoint: TaskCheckpoint,
    *,
    task_uuid: str,
    input_digest: str,
    config_digest: str,
    total_inputs: int,
    now: datetime,
) -> tuple[bool, str | None]:
    """Validate strict task/input/config binding, expiry, bounds, and state shape."""
    if type(checkpoint.schema_version) is not int or (
        checkpoint.schema_version != CHECKPOINT_SCHEMA_VERSION
    ):
        return False, "unsupported_schema_version"
    if checkpoint.task_uuid != task_uuid:
        return False, "task_uuid_mismatch"
    if checkpoint.expires_at <= now:
        return False, "expired"
    if checkpoint.config_digest != config_digest:
        return False, "config_digest_mismatch"
    if checkpoint.input_digest != input_digest:
        return False, "input_digest_mismatch"
    if type(checkpoint.total_inputs) is not int or checkpoint.total_inputs != total_inputs:
        return False, "total_inputs_mismatch"
    if (
        type(checkpoint.completed_count) is not int
        or checkpoint.completed_count <= 0
        or checkpoint.completed_count > total_inputs
    ):
        return False, "invalid_completed_count"
    if type(checkpoint.saved_records) is not int or checkpoint.saved_records < 0:
        return False, "invalid_saved_records"
    if type(checkpoint.attempt) is not int or checkpoint.attempt < 1:
        return False, "invalid_attempt"
    if type(checkpoint.batch_size) is not int or checkpoint.batch_size < 1:
        return False, "invalid_batch_size"

    state = checkpoint.state
    if not isinstance(state, dict) or set(state) != _REQUIRED_STATE_KEYS:
        return False, "invalid_state_shape"
    if canonical_task_stats(state["stats"]) is None:
        return False, "invalid_stats"
    owner_stats = state["owner_stats"]
    if not isinstance(owner_stats, dict) or any(
        not isinstance(owner_id, str) or canonical_task_stats(owner) is None
        for owner_id, owner in owner_stats.items()
    ):
        return False, "invalid_owner_stats"
    check_examples = state["check_examples"]
    if not isinstance(check_examples, dict):
        return False, "invalid_check_examples"
    for scope, raw_group in check_examples.items():
        if not isinstance(scope, str):
            return False, "invalid_check_examples"
        try:
            CheckExamples.model_validate(raw_group)
        except ValidationError:
            return False, "invalid_check_examples"
    observed = state["observed_window_ids"]
    if observed is not None and (
        not isinstance(observed, list) or any(not isinstance(item, str) for item in observed)
    ):
        return False, "invalid_observed_window_ids"
    consecutive = state["consecutive_failures"]
    if not isinstance(consecutive, dict) or any(
        not isinstance(k, str) or type(v) is not int or v < 0 for k, v in consecutive.items()
    ):
        return False, "invalid_consecutive_failures"
    return True, None
