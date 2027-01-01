"""Durable deterministic evaluation progress, fenced by the owning Task row."""

from datetime import datetime, timedelta

from sqlalchemy import delete, select

from agentlens.domain.enums import TaskStatus
from agentlens.infra.ob.models import TaskCheckpointModel, TaskModel
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers


class TaskCheckpointTable:
    def __init__(self, session_factory, *, retention_days: int) -> None:
        self._sessions = session_factory
        self._retention = timedelta(days=retention_days)

    @staticmethod
    def _by_task(task_uuid: str):
        return select(TaskCheckpointModel).where(TaskCheckpointModel.task_uuid == task_uuid)

    def load_checkpoint(self, task_uuid: str) -> TaskCheckpointModel | None:
        with self._sessions() as session:
            return session.scalar(self._by_task(task_uuid))

    def save_checkpoint(
        self,
        task_uuid: str,
        *,
        worker_uuid: str,
        attempt: int,
        inputs_digest: str,
        snapshot_digest: str,
        checkpoint_interval: int,
        completed_count: int,
        saved_records: int,
        accumulator: dict,
    ) -> bool:
        if checkpoint_interval < 1 or completed_count < 0 or saved_records < 0:
            raise ValueError("invalid checkpoint progress")
        with self._sessions() as session:
            require_current_trace_writers(session)
            task = session.execute(
                select(TaskModel.status, TaskModel.worker, TaskModel.attempt)
                .where(TaskModel.uuid == task_uuid)
                .with_for_update()
            ).one_or_none()
            if task != (TaskStatus.RUNNING.value, worker_uuid, attempt):
                return False

            row = session.scalar(self._by_task(task_uuid).with_for_update())
            now = datetime.now()
            if row is None:
                row = TaskCheckpointModel(
                    task_uuid=task_uuid,
                    inputs_digest=inputs_digest,
                    snapshot_digest=snapshot_digest,
                    checkpoint_interval=checkpoint_interval,
                    created_at=now,
                )
                session.add(row)
            elif (
                row.attempt > attempt
                or (row.attempt == attempt and row.worker_uuid != worker_uuid)
                or row.completed_count >= completed_count
                or row.saved_records > saved_records
                or row.inputs_digest != inputs_digest
                or row.snapshot_digest != snapshot_digest
                or row.checkpoint_interval != checkpoint_interval
            ):
                return False

            row.worker_uuid = worker_uuid
            row.attempt = attempt
            row.completed_count = completed_count
            row.saved_records = saved_records
            row.accumulator = accumulator
            row.updated_at = now
            row.expires_at = now + self._retention
            session.commit()
            return True

    def cleanup_expired_checkpoints(self, *, batch_size: int) -> int:
        """Delete one bounded batch of expired, terminal, or orphaned checkpoints."""
        model = TaskCheckpointModel
        discard = (model.expires_at <= datetime.now()) | ~(
            select(TaskModel.uuid)
            .where(
                TaskModel.uuid == model.task_uuid,
                TaskModel.status.in_(
                    (
                        TaskStatus.PENDING.value,
                        TaskStatus.DISPATCHED.value,
                        TaskStatus.RUNNING.value,
                    )
                ),
            )
            .exists()
        )
        with self._sessions() as session:
            ids = list(
                session.scalars(
                    select(model.id)
                    .where(discard)
                    .order_by(model.expires_at, model.id)
                    .limit(batch_size)
                )
            )
            if not ids:
                return 0
            # Recheck the predicate in case an active Worker advanced a selected row.
            result = session.execute(
                delete(model)
                .where(model.id.in_(ids), discard)
                .execution_options(synchronize_session=False)
            )
            session.commit()
            return result.rowcount
