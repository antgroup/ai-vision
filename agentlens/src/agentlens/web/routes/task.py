from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from agentlens.domain.check_evidence import public_skip_reasons
from agentlens.domain.enums import TaskStatus
from agentlens.domain.errors import Conflict, NotFound, Validation
from agentlens.domain.judge_usage import judge_request_summary
from agentlens.domain.live_progress import LiveProgress
from agentlens.domain.task import Task
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.service.execution_snapshot import snapshot_definitions
from agentlens.web.deps import get_task_table
from agentlens.web.schemas.common import ListResponse
from agentlens.web.schemas.task import TaskLiveProgressOut, TaskOut

router = APIRouter(prefix="/api/v1", tags=["task"])
TasksDep = Annotated[TaskTable, Depends(get_task_table)]


_LIVE_PROGRESS_STATUSES = (TaskStatus.RUNNING, TaskStatus.SUCCEEDED, TaskStatus.FAILED)


def _live_progress(t: Task, now: datetime) -> tuple[TaskLiveProgressOut | None, str]:
    # Rescued pending/dispatched rows keep the old attempt until the next start clears it.
    if t.live_progress is None or t.status not in _LIVE_PROGRESS_STATUSES:
        return None, "not_enabled"
    try:
        progress = LiveProgress.parse(t.live_progress)
    except ValueError:
        return None, "unavailable"
    if progress.attempt != t.attempt:
        return None, "not_enabled"
    age_ms = max(0, round((now - progress.updated_at).total_seconds() * 1000))
    out = TaskLiveProgressOut(
        **dict(progress),
        age_ms=age_ms,
        is_stale=t.status == TaskStatus.RUNNING and age_ms >= progress.stale_after_ms,
    )
    return out, "available"


def _out(t: Task, *, include_live_progress: bool = False, now: datetime | None = None) -> TaskOut:
    definition_source = "legacy_current_definition"
    definitions = {}
    if t.execution_snapshot is not None:
        try:
            definitions = snapshot_definitions(t.execution_snapshot)
            definition_source = "task_snapshot"
        except (Validation, KeyError, TypeError, ValueError):
            definition_source = "unsupported_snapshot"
    request_summary = None
    summary_state = "not_enabled"
    ledger = getattr(t, "judge_request_ledger", None)
    snapshot = t.execution_snapshot if isinstance(t.execution_snapshot, dict) else {}
    if ledger is not None or snapshot.get("execution_policy") is not None:
        try:
            request_summary = judge_request_summary(ledger)
            summary_state = "available"
        except (TypeError, ValueError, KeyError):
            summary_state = "unavailable"
    stats = t.stats
    if isinstance(stats, dict) and "skip_reasons" in stats:
        reasons = stats["skip_reasons"]
        stats = {
            **stats,
            "skip_reasons": public_skip_reasons(reasons) if isinstance(reasons, dict) else {},
        }
    live_progress, live_progress_state, server_time = None, "not_enabled", None
    if include_live_progress:
        server_time = now or datetime.now()
        if not snapshot.get("source_data_deleted"):
            live_progress, live_progress_state = _live_progress(t, server_time)
    return TaskOut(
        live_progress=live_progress,
        live_progress_state=live_progress_state,
        server_time=server_time,
        judge_request_summary=request_summary,
        judge_request_summary_state=summary_state,
        uuid=t.uuid,
        job_uuid=t.job_uuid,
        status=t.status,
        worker=t.worker,
        scheduled_at=t.scheduled_at,
        started_at=t.started_at,
        finished_at=t.finished_at,
        attempt=t.attempt,
        msg=t.msg,
        stats=stats,
        source_data_deleted=bool(snapshot.get("source_data_deleted")),
        definition_source=definition_source,
        diagnoser_definitions=definitions,
        gmt_create=t.gmt_create,
        gmt_modified=t.gmt_modified,
    )


def _local_schedule_bound(value: datetime | None) -> datetime | None:
    # The database stores AgentLens local wall time in naive DATETIME columns.
    if value is None or value.utcoffset() is None:
        return value
    try:
        return value.astimezone().replace(tzinfo=None)
    except (OverflowError, ValueError) as exc:
        raise Validation("task time bound is outside the supported local datetime range") from exc


@router.get("/tasks", response_model=ListResponse[TaskOut])
def list_tasks(
    table: TasksDep,
    job_uuid: str = Query(..., min_length=1),
    status: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
    sort_by: Literal["gmt_modified", "scheduled_at"] = "gmt_modified",
) -> ListResponse[TaskOut]:
    start_time = _local_schedule_bound(start_time)
    end_time = _local_schedule_bound(end_time)
    rows = table.list_tasks(
        status=status,
        job_uuid=job_uuid,
        scheduled_start_time=start_time,
        scheduled_end_time=end_time,
        limit=limit,
        offset=offset,
        sort_by_scheduled_at=sort_by == "scheduled_at",
    )
    total = table.count_tasks(
        status=status,
        job_uuid=job_uuid,
        scheduled_start_time=start_time,
        scheduled_end_time=end_time,
    )
    return ListResponse(items=[_out(t) for t in rows], total=total)


@router.get("/task/{uuid}", response_model=TaskOut)
def get_task(
    uuid: str,
    table: TasksDep,
) -> TaskOut:
    t = table.get_by_uuid(uuid, include_live_progress=True)
    if t is None:
        raise NotFound(f"task {uuid!r} not found")
    return _out(t, include_live_progress=True)


@router.delete("/task/{uuid}", status_code=204)
def delete_task(
    uuid: str,
    table: TasksDep,
) -> None:
    t = table.get_by_uuid(uuid)
    if t is None:
        raise NotFound(f"task {uuid!r} not found")
    if not table.delete_by_uuid(uuid):
        raise NotFound(f"task {uuid!r} not found")


@router.post("/task/{uuid}/cancel", response_model=TaskOut)
def cancel_task(
    uuid: str,
    table: TasksDep,
) -> TaskOut:
    t = table.get_by_uuid(uuid)
    if t is None:
        raise NotFound(f"task {uuid!r} not found")
    if t.status not in (TaskStatus.PENDING, TaskStatus.DISPATCHED):
        raise Conflict(f"task in {t.status.value} cannot be canceled")
    if not table.cas_cancel(uuid):
        raise Conflict("task status changed before cancellation")
    return _out(table.get_by_uuid(uuid))
