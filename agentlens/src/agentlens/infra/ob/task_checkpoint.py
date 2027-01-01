"""Ownership-fenced batch checkpoints for deterministic rule evaluations.

Ownership and expiry contract:
- A checkpoint lives on ``agentlens_task.task_checkpoint`` and is owned solely by that
  Task row. It is committed under ``SELECT ... FOR UPDATE`` only when
  ``(status, worker, attempt) == ("running", worker_uuid, task_attempt)``.
- Checkpoints are bound to ``task_uuid``, ``inputs_digest`` (ordered fixed input trace IDs),
  ``snapshot_digest`` (frozen execution snapshot / diagnoser definitions / record policy),
  and ``checkpoint_interval`` (default 10 completed input samples). Any mismatch is rejected
  with ``CheckpointMismatchError`` so incompatible state can never be reused.
- Progress is strictly monotonic: a stale Worker or older attempt cannot overwrite newer
  committed progress (``CheckpointConflictError``).
- ``TaskTable.cas_start_running`` preserves ``task_checkpoint`` across rescue attempts while
  still honoring the Task ``attempt`` limit.
- Expiry: each checkpoint records ``expires_at`` (system-local ISO timestamp, default +7d).
  Expired checkpoints fail ``validate_checkpoint`` with ``CheckpointExpiredError`` and are
  discarded with a warning before restarting cleanly. Terminal Task rows and their embedded
  ``task_checkpoint`` JSON are removed together by ``TaskTable.delete_expired_terminal``
  without affecting diagnosis record retention.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select

from agentlens.domain.enums import DiagnoserMode
from agentlens.infra.ob.models import TaskModel

CHECKPOINT_SCHEMA_VERSION = 1
DEFAULT_CHECKPOINT_INTERVAL = 10
DEFAULT_CHECKPOINT_TTL = timedelta(days=7)

_SENSITIVE_KEYS = frozenset({"api_key", "authorization", "token", "secret", "password"})


class CheckpointError(RuntimeError):
    """Base error for deterministic task checkpoint validation or persistence."""


class CheckpointMismatchError(CheckpointError):
    """Checkpoint does not match the current task, input set, or frozen configuration."""


class CheckpointConflictError(CheckpointError):
    """Stale worker, mismatched attempt, or non-monotonic progress write rejected."""


class CheckpointExpiredError(CheckpointError):
    """Checkpoint TTL elapsed and progress cannot be resumed safely."""


def _scrub_secrets(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): "[REDACTED]" if str(k).lower() in _SENSITIVE_KEYS else _scrub_secrets(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_secrets(item) for item in value]
    return value


def _sha256_canonical(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def is_deterministic_rule_task(diagnosers: list[Any]) -> bool:
    """Eligible only when every non-null diagnoser runs deterministically in RULE mode."""
    active = [d for d in diagnosers if d is not None]
    return bool(active) and all(d.mode == DiagnoserMode.RULE for d in active)


def compute_inputs_digest(trace_ids: list[str]) -> str:
    return _sha256_canonical([str(trace_id) for trace_id in trace_ids])


def compute_snapshot_digest(
    task: Any,
    job: Any,
    diagnosers: list[Any],
    *,
    save_badcase_only: bool,
) -> str:
    active = [d for d in diagnosers if d is not None]
    return _sha256_canonical(
        {
            "job_uuid": str(getattr(job, "uuid", "")),
            "save_badcase_only": bool(save_badcase_only),
            "execution_snapshot": _scrub_secrets(getattr(task, "execution_snapshot", None)),
            "diagnosers": [
                {
                    "uuid": str(d.uuid),
                    "version": getattr(d, "version", None),
                    "type": getattr(d.type, "value", str(d.type)),
                    "mode": getattr(d.mode, "value", str(d.mode)),
                    "spec": _scrub_secrets(d.spec or {}),
                }
                for d in active
            ],
        }
    )


def build_checkpoint_payload(
    *,
    task_uuid: str,
    worker_uuid: str,
    task_attempt: int,
    inputs_digest: str,
    snapshot_digest: str,
    total_samples: int,
    completed_samples: int,
    last_trace_id: str,
    saved_records: int,
    acc_state: dict[str, Any],
    checkpoint_interval: int = DEFAULT_CHECKPOINT_INTERVAL,
    now: datetime | None = None,
    ttl: timedelta = DEFAULT_CHECKPOINT_TTL,
) -> dict[str, Any]:
    committed_at = now or datetime.now()
    return {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "task_uuid": task_uuid,
        "worker_uuid": worker_uuid,
        "task_attempt": int(task_attempt),
        "inputs_digest": inputs_digest,
        "snapshot_digest": snapshot_digest,
        "checkpoint_interval": int(checkpoint_interval),
        "total_samples": int(total_samples),
        "completed_samples": int(completed_samples),
        "last_trace_id": str(last_trace_id),
        "saved_records": int(saved_records),
        "acc_state": deepcopy(acc_state),
        "committed_at": committed_at.isoformat(),
        "expires_at": (committed_at + ttl).isoformat(),
    }


def validate_checkpoint(
    raw: Any,
    *,
    task_uuid: str,
    inputs_digest: str,
    snapshot_digest: str,
    total_samples: int,
    checkpoint_interval: int = DEFAULT_CHECKPOINT_INTERVAL,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise CheckpointMismatchError("checkpoint payload is not an object")
    if raw.get("schema_version") != CHECKPOINT_SCHEMA_VERSION:
        raise CheckpointMismatchError("unsupported checkpoint schema version")
    if raw.get("task_uuid") != task_uuid:
        raise CheckpointMismatchError("checkpoint task_uuid does not match")
    if raw.get("inputs_digest") != inputs_digest:
        raise CheckpointMismatchError("checkpoint inputs_digest does not match")
    if raw.get("snapshot_digest") != snapshot_digest:
        raise CheckpointMismatchError("checkpoint snapshot_digest does not match")
    if raw.get("checkpoint_interval") != int(checkpoint_interval):
        raise CheckpointMismatchError("checkpoint interval does not match")
    completed = raw.get("completed_samples")
    if type(completed) is not int or not 0 <= completed <= total_samples:
        raise CheckpointMismatchError("checkpoint completed_samples is out of bounds")
    if raw.get("total_samples") != int(total_samples):
        raise CheckpointMismatchError("checkpoint total_samples does not match")
    saved = raw.get("saved_records")
    if type(saved) is not int or saved < 0:
        raise CheckpointMismatchError("checkpoint saved_records is invalid")
    if not isinstance(raw.get("acc_state"), dict):
        raise CheckpointMismatchError("checkpoint acc_state is missing")
    expires_raw = raw.get("expires_at")
    if not isinstance(expires_raw, str):
        raise CheckpointMismatchError("checkpoint expires_at is missing")
    try:
        expires_at = datetime.fromisoformat(expires_raw)
    except ValueError as exc:
        raise CheckpointMismatchError("checkpoint expires_at is invalid") from exc
    current = now or datetime.now()
    if current > expires_at:
        raise CheckpointExpiredError("checkpoint has expired")
    return deepcopy(raw)


class TaskCheckpointStore:
    """Task-row-locked durable store for deterministic batch checkpoints."""

    def __init__(self, session_factory) -> None:
        self._sf = session_factory

    @staticmethod
    def _lock_row(session, task_uuid: str) -> TaskModel:
        row = session.scalar(
            select(TaskModel)
            .where(TaskModel.uuid == task_uuid)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise CheckpointConflictError("task row unavailable for checkpoint")
        return row

    def load(self, task_uuid: str) -> dict[str, Any] | None:
        with self._sf() as session:
            row = session.scalar(
                select(TaskModel)
                .where(TaskModel.uuid == task_uuid)
                .execution_options(populate_existing=True)
            )
            if row is None or row.task_checkpoint is None:
                return None
            return deepcopy(row.task_checkpoint)

    def commit(
        self,
        task_uuid: str,
        worker_uuid: str,
        task_attempt: int,
        checkpoint: dict[str, Any],
    ) -> None:
        with self._sf() as session:
            row = self._lock_row(session, task_uuid)
            if (row.status, row.worker, row.attempt) != ("running", worker_uuid, task_attempt):
                raise CheckpointConflictError("stale worker or task attempt rejected")
            if checkpoint.get("task_uuid") != task_uuid:
                raise CheckpointMismatchError("checkpoint task_uuid does not match row")
            existing = row.task_checkpoint
            if existing is not None:
                existing_expired = False
                expires_raw = existing.get("expires_at")
                if isinstance(expires_raw, str):
                    try:
                        existing_expired = datetime.now() > datetime.fromisoformat(expires_raw)
                    except ValueError:
                        existing_expired = False
                if not existing_expired:
                    for field in (
                        "task_uuid",
                        "inputs_digest",
                        "snapshot_digest",
                        "checkpoint_interval",
                        "total_samples",
                    ):
                        if existing.get(field) != checkpoint.get(field):
                            raise CheckpointMismatchError(f"checkpoint {field} mismatch on commit")
                    prev_completed = existing.get("completed_samples", 0)
                    new_completed = checkpoint.get("completed_samples", 0)
                    if type(new_completed) is not int or new_completed < prev_completed:
                        raise CheckpointConflictError("checkpoint progress cannot move backwards")
            row.task_checkpoint = deepcopy(checkpoint)
            session.commit()
