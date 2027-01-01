"""Task-row-fenced deterministic checkpoints. Each operation owns a fresh session."""

from __future__ import annotations

from sqlalchemy import select

from agentlens.domain.specialist_policy import canonical_digest
from agentlens.domain.task_checkpoint import (
    CheckpointSnapshotChanged,
    StaleCheckpointWriter,
    checkpoint_intact,
)
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers


def _current_task(session, task_uuid, worker, attempt, snapshot_digest, *, lock=False):
    query = (
        select(TaskModel)
        .where(TaskModel.uuid == task_uuid)
        .execution_options(populate_existing=True)
    )
    if lock:
        query = query.with_for_update()
    row = session.scalar(query)
    if row is None or (row.status, row.worker, row.attempt) != ("running", worker, attempt):
        raise StaleCheckpointWriter(task_uuid)
    snapshot = row.execution_snapshot
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("source_data_deleted")
        or canonical_digest(snapshot) != snapshot_digest
    ):
        raise CheckpointSnapshotChanged("Task execution snapshot changed")
    return row


class TaskCheckpointStore:
    def __init__(self, session_factory):
        self._sf = session_factory

    def load(self, task_uuid: str, worker: str, attempt: int, snapshot_digest: str) -> dict | None:
        with self._sf() as session:
            return _current_task(
                session, task_uuid, worker, attempt, snapshot_digest
            ).task_checkpoint

    def commit(self, task_uuid: str, worker: str, attempt: int, payload: dict) -> bool:
        with self._sf() as session:
            # Match the terminal CAS lock order.
            require_current_trace_writers(session)
            row = _current_task(
                session,
                task_uuid,
                worker,
                attempt,
                payload["binding"]["snapshot_digest"],
                lock=True,
            )
            if (
                not checkpoint_intact(payload)
                or payload["binding"]["task_uuid"] != task_uuid
                or payload["owner"] != {"worker": worker, "attempt": attempt}
            ):
                raise ValueError("invalid checkpoint payload or owner")
            existing = row.task_checkpoint
            if (
                isinstance(existing, dict)
                and existing.get("owner") == payload["owner"]
                and checkpoint_intact(existing)
                and existing["binding"]["task_uuid"] == task_uuid
                and existing["completed"] >= payload["completed"]
            ):
                return False
            row.task_checkpoint = payload
            session.commit()
            return True
