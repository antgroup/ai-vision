"""Fenced persistence for deterministic Task evaluation checkpoints."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, delete, select
from sqlalchemy.orm import Session

from agentlens.domain.enums import TaskStatus
from agentlens.domain.task_checkpoint import TaskCheckpoint
from agentlens.infra.ob.models import TaskCheckpointModel, TaskModel
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers


def _to_domain(m: TaskCheckpointModel) -> TaskCheckpoint:
    return TaskCheckpoint(
        task_uuid=m.task_uuid,
        worker=m.worker,
        attempt=m.attempt,
        schema_version=m.schema_version,
        input_digest=m.input_digest,
        config_digest=m.config_digest,
        batch_size=m.batch_size,
        total_inputs=m.total_inputs,
        completed_count=m.completed_count,
        saved_records=m.saved_records,
        state=m.state,
        expires_at=m.expires_at,
        gmt_create=m.gmt_create,
        gmt_modified=m.gmt_modified,
    )


class TaskCheckpointTable:
    """Single source of truth for committed deterministic evaluation checkpoints.

    Every write locks the owning ``agentlens_task`` row first and verifies
    ``(status='running', worker, attempt)`` together with monotonic
    ``(attempt, completed_count)`` progression so stale Workers can never
    overwrite newer progress.
    """

    def __init__(self, *, session: Session | None = None, session_factory=None) -> None:
        if session is None and session_factory is None:
            raise ValueError("TaskCheckpointTable requires either session or session_factory")
        self._session = session
        self._sf = session_factory

    @contextmanager
    def _use_session(self) -> Iterator[Session]:
        if self._sf is not None:
            with self._sf() as session:
                yield session
        else:
            assert self._session is not None
            yield self._session

    def get_by_task_uuid(self, task_uuid: str) -> TaskCheckpoint | None:
        with self._use_session() as session:
            row = session.scalar(
                select(TaskCheckpointModel)
                .where(TaskCheckpointModel.task_uuid == task_uuid)
                .execution_options(populate_existing=True)
            )
            return _to_domain(row) if row is not None else None

    def is_current_owner(self, task_uuid: str, *, worker: str, attempt: int) -> bool:
        """Check whether this Worker attempt still owns the Task and checkpoint fence."""
        with self._use_session() as session:
            task_row = session.scalar(
                select(TaskModel)
                .where(TaskModel.uuid == task_uuid)
                .execution_options(populate_existing=True)
            )
            if task_row is None or (
                task_row.status,
                task_row.worker,
                task_row.attempt,
            ) != (TaskStatus.RUNNING.value, worker, attempt):
                return False
            existing = session.scalar(
                select(TaskCheckpointModel)
                .where(TaskCheckpointModel.task_uuid == task_uuid)
                .execution_options(populate_existing=True)
            )
            return existing is None or existing.attempt <= attempt

    def commit_checkpoint(self, checkpoint: TaskCheckpoint) -> bool:
        """Atomically commit a batch checkpoint under Task attempt and monotonic fences."""
        now = datetime.now()
        with self._use_session() as session:
            require_current_trace_writers(session)
            task_row = session.scalar(
                select(TaskModel)
                .where(TaskModel.uuid == checkpoint.task_uuid)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if task_row is None or (
                task_row.status,
                task_row.worker,
                task_row.attempt,
            ) != (TaskStatus.RUNNING.value, checkpoint.worker, checkpoint.attempt):
                session.rollback()
                return False

            existing = session.scalar(
                select(TaskCheckpointModel)
                .where(TaskCheckpointModel.task_uuid == checkpoint.task_uuid)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if existing is not None:
                if existing.attempt > checkpoint.attempt:
                    session.rollback()
                    return False
                if (
                    existing.attempt == checkpoint.attempt
                    and existing.completed_count >= checkpoint.completed_count
                ):
                    session.rollback()
                    return False
                existing.worker = checkpoint.worker
                existing.attempt = checkpoint.attempt
                existing.schema_version = checkpoint.schema_version
                existing.input_digest = checkpoint.input_digest
                existing.config_digest = checkpoint.config_digest
                existing.batch_size = checkpoint.batch_size
                existing.total_inputs = checkpoint.total_inputs
                existing.completed_count = checkpoint.completed_count
                existing.saved_records = checkpoint.saved_records
                existing.state = checkpoint.state
                existing.expires_at = checkpoint.expires_at
                existing.gmt_modified = now
            else:
                session.add(
                    TaskCheckpointModel(
                        task_uuid=checkpoint.task_uuid,
                        worker=checkpoint.worker,
                        attempt=checkpoint.attempt,
                        schema_version=checkpoint.schema_version,
                        input_digest=checkpoint.input_digest,
                        config_digest=checkpoint.config_digest,
                        batch_size=checkpoint.batch_size,
                        total_inputs=checkpoint.total_inputs,
                        completed_count=checkpoint.completed_count,
                        saved_records=checkpoint.saved_records,
                        state=checkpoint.state,
                        expires_at=checkpoint.expires_at,
                        gmt_create=now,
                        gmt_modified=now,
                    )
                )
            session.commit()
            return True

    def invalidate_if_owned(self, task_uuid: str, *, worker: str, attempt: int) -> bool:
        """Delete an incompatible or expired checkpoint if this Worker still owns the Task."""
        with self._use_session() as session:
            require_current_trace_writers(session)
            task_row = session.scalar(
                select(TaskModel)
                .where(TaskModel.uuid == task_uuid)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if task_row is None or (
                task_row.status,
                task_row.worker,
                task_row.attempt,
            ) != (TaskStatus.RUNNING.value, worker, attempt):
                session.rollback()
                return False
            result = cast(
                CursorResult[Any],
                session.execute(
                    delete(TaskCheckpointModel).where(
                        TaskCheckpointModel.task_uuid == task_uuid,
                        TaskCheckpointModel.attempt <= attempt,
                    )
                ),
            )
            session.commit()
            return result.rowcount > 0

    def delete_by_task_uuid(self, task_uuid: str) -> bool:
        with self._use_session() as session:
            result = cast(
                CursorResult[Any],
                session.execute(
                    delete(TaskCheckpointModel).where(TaskCheckpointModel.task_uuid == task_uuid)
                ),
            )
            session.commit()
            return result.rowcount > 0

    def delete_expired(
        self, *, cutoff: datetime | None = None, batch_size: int = 1000
    ) -> tuple[int, int]:
        """Delete one oldest-first bounded batch of expired checkpoints."""
        now = cutoff or datetime.now()
        with self._use_session() as session:
            candidate_uuids = list(
                session.scalars(
                    select(TaskCheckpointModel.task_uuid)
                    .where(TaskCheckpointModel.expires_at < now)
                    .order_by(
                        TaskCheckpointModel.expires_at.asc(),
                        TaskCheckpointModel.task_uuid.asc(),
                    )
                    .limit(batch_size)
                )
            )
            if not candidate_uuids:
                session.commit()
                return 0, 0
            result = cast(
                CursorResult[Any],
                session.execute(
                    delete(TaskCheckpointModel).where(
                        TaskCheckpointModel.task_uuid.in_(candidate_uuids),
                        TaskCheckpointModel.expires_at < now,
                    )
                ),
            )
            session.commit()
            return len(candidate_uuids), result.rowcount
