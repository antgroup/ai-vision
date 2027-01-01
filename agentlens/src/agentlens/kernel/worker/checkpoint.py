"""Commit and resume a deterministic evaluation between Worker attempts."""

from datetime import datetime

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from agentlens.domain.evaluation_checkpoint import (
    EvaluationCheckpoint,
    EvaluationProgress,
    checkpoint_digest,
)
from agentlens.domain.task import Task
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.logging import get_logger
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore

# Lost telemetry never becomes readable. Stop waiting for it instead of delaying every batch.
MAX_UNCONFIRMED_COMMITS = 3


class StaleAttempt(Exception):
    """The Task belongs to another attempt, or is no longer running."""


class EvaluationCheckpointer:
    """Owned by one running attempt; the Task row fences every write."""

    def __init__(
        self,
        *,
        tasks: TaskTable,
        records: DiagnosisRecordStore,
        task: Task,
        worker: str,
        inputs: object,
    ) -> None:
        self._tasks = tasks
        self._records = records
        self._task = task
        self._worker = worker
        self._binding = {
            "task_uuid": task.uuid,
            "input_digest": checkpoint_digest(inputs),
            "snapshot_digest": checkpoint_digest(task.execution_snapshot),
        }
        self._pending: set[str] = set()
        self._pending_since = datetime.now()
        self._unconfirmed = 0
        self._log = get_logger("runner")

    def record_written(self, record_uuid: str) -> None:
        self._pending.add(record_uuid)

    def resume(self, total: int) -> EvaluationCheckpoint | None:
        """Return matching progress. A mismatch is deleted before any input is evaluated."""
        try:
            stored = self._tasks.get_evaluation_checkpoint(self._task.uuid)
        except SQLAlchemyError as exc:
            self._storage_failed(exc)
            return None
        if stored is None:
            return None
        reason = "invalid"
        try:
            checkpoint = EvaluationCheckpoint.model_validate(stored)
        except ValidationError:
            pass
        else:
            mismatched = [
                key for key, value in self._binding.items() if getattr(checkpoint, key) != value
            ]
            if not mismatched and checkpoint.completed <= total:
                self._log.info(
                    "runner.checkpoint_resumed",
                    task_uuid=self._task.uuid,
                    attempt=self._task.attempt,
                    checkpoint_attempt=checkpoint.attempt,
                    completed=checkpoint.completed,
                    total=total,
                )
                return checkpoint
            reason = ",".join(mismatched) or reason
        self._log.warning(
            "runner.checkpoint_rejected",
            task_uuid=self._task.uuid,
            attempt=self._task.attempt,
            reason=reason,
        )
        self._store(None)
        return None

    def commit(self, completed: int, saved_records: int, progress: EvaluationProgress) -> None:
        """Commit completed inputs once their records can be read back.

        An unconfirmed or failed commit leaves the previous checkpoint in place, so a
        replacement repeats those inputs. The evaluation itself continues.
        """
        if self._unconfirmed >= MAX_UNCONFIRMED_COMMITS or not self._confirm(completed):
            return
        checkpoint = EvaluationCheckpoint(
            **self._binding,
            attempt=self._task.attempt,
            completed=completed,
            saved_records=saved_records,
            progress=progress,
        )
        if self._store(checkpoint.model_dump(mode="json")):
            self._log.info(
                "runner.checkpoint_committed",
                task_uuid=self._task.uuid,
                attempt=self._task.attempt,
                completed=completed,
            )

    def _confirm(self, completed: int) -> bool:
        error = ""
        if self._pending:
            try:
                self._pending = self._records.wait_unconfirmed(
                    self._pending,
                    task_uuid=self._task.uuid,
                    attempt=self._task.attempt,
                    since=self._pending_since,
                )
            except Exception as exc:  # noqa: BLE001 - telemetry failures must not fail the Task
                error = type(exc).__name__
        if not self._pending:
            self._pending_since = datetime.now()
            self._unconfirmed = 0
            return True
        self._unconfirmed += 1
        self._log.warning(
            "runner.checkpoint_unconfirmed",
            task_uuid=self._task.uuid,
            attempt=self._task.attempt,
            completed=completed,
            missing_records=len(self._pending),
            error=error,
            disabled=self._unconfirmed >= MAX_UNCONFIRMED_COMMITS,
        )
        return False

    def _store(self, checkpoint: dict | None) -> bool:
        try:
            owned = self._tasks.save_evaluation_checkpoint(
                self._task.uuid,
                worker=self._worker,
                attempt=self._task.attempt,
                checkpoint=checkpoint,
            )
        except SQLAlchemyError as exc:
            self._storage_failed(exc)
            return False
        if not owned:
            raise StaleAttempt
        return True

    def _storage_failed(self, exc: SQLAlchemyError) -> None:
        self._tasks.s.rollback()
        self._log.warning(
            "runner.checkpoint_storage_failed",
            task_uuid=self._task.uuid,
            attempt=self._task.attempt,
            error=type(exc).__name__,
        )
