"""Attempt-fenced live progress writes; each write owns a fresh short session."""

from sqlalchemy import update

from agentlens.domain.enums import TaskStatus
from agentlens.domain.errors import Conflict
from agentlens.infra.ob.models import TaskModel
from agentlens.infra.ob.trace_write_authority import require_current_trace_writers


class TaskProgressStore:
    def __init__(self, session_factory):
        self._sf = session_factory

    def write(self, task_uuid: str, worker: str, attempt: int, payload: dict) -> bool:
        """True when written, False when the fence rejects it; other errors propagate."""
        try:
            with self._sf() as session:
                require_current_trace_writers(session)
                retired = TaskModel.execution_snapshot["source_data_deleted"].as_boolean()
                result = session.execute(
                    update(TaskModel)
                    .where(
                        TaskModel.uuid == task_uuid,
                        TaskModel.worker == worker,
                        TaskModel.attempt == attempt,
                        TaskModel.status == TaskStatus.RUNNING.value,
                        retired.is_not(True),
                    )
                    # Progress is not a lifecycle change: keep gmt_modified untouched.
                    .values(live_progress=payload, gmt_modified=TaskModel.gmt_modified)
                )
                session.commit()
                return result.rowcount > 0
        except Conflict:
            return False
