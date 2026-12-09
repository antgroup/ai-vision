"""Unified quality dashboard statistics endpoint."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from agentlens.domain.errors import NotFound
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.service.diagnosis_stats_service import DiagnosisStatsService
from agentlens.service.task_stats_store import TaskStatsStore, resolve_task_stats_window
from agentlens.service.trace_deletion import NativeTraceDeletion
from agentlens.web.deps import (
    get_diagnoser_table,
    get_job_table,
    get_native_trace_deletion,
    get_task_stats_store,
    get_task_table,
)
from agentlens.web.schemas.diagnosis_stats import DiagnosisStatsResponse

router = APIRouter(prefix="/api/v1", tags=["diagnosis-stats"])

DiagnoserDep = Annotated[DiagnoserTable, Depends(get_diagnoser_table)]
JobDep = Annotated[JobTable, Depends(get_job_table)]
TaskDep = Annotated[TaskTable, Depends(get_task_table)]
TaskStatsDep = Annotated[TaskStatsStore, Depends(get_task_stats_store)]
DeletionDep = Annotated[NativeTraceDeletion | None, Depends(get_native_trace_deletion)]


@router.get("/diagnosis-stats", response_model=DiagnosisStatsResponse)
def list_diagnosis_stats(
    diagnosers: DiagnoserDep,
    jobs: JobDep,
    task_stats: TaskStatsDep,
    tasks: TaskDep,
    job_uuid: str = Query(..., min_length=1),
    task_uuid: str | None = Query(None, min_length=1, max_length=128),
    start_time: str | None = None,
    end_time: str | None = None,
    owner_id: str | None = Query(None, min_length=1, max_length=128),
    include_window_checks: bool = False,
    window_table: str | None = Query(None, min_length=1),
    window_product: str | None = Query(None, min_length=1),
    deletion: DeletionDep = None,
) -> DiagnosisStatsResponse:
    job = jobs.get_by_uuid(job_uuid)
    if job is None:
        raise NotFound(f"job {job_uuid!r} not found")
    if task_uuid is not None:
        task = tasks.get_by_uuid(task_uuid)
        if task is None or task.job_uuid != job.uuid:
            raise NotFound("Task is not in the requested Job")
        if (getattr(task, "execution_snapshot", None) or {}).get("source_data_deleted"):
            return DiagnosisStatsResponse(
                categories=DiagnosisStatsService._category_skeleton(),
                tasks=[],
                source_data_deleted_tasks=[task.uuid],
            )
    result = DiagnosisStatsService(diagnosers, task_stats).list_stats(
        job=job,
        task_uuid=task_uuid,
        owner_id=owner_id,
        include_window_checks=include_window_checks,
        window_table=window_table,
        window_product=window_product,
        start_time=start_time,
        end_time=end_time,
    )
    if deletion is not None and task_uuid is None:
        start, end = resolve_task_stats_window(start_time, end_time)
        retired = tasks.retired_trace_stat_ids(
            job.uuid, start, end, [point["task_uuid"] for point in result["tasks"]]
        )
        if retired:
            omitted = set(retired)
            result["tasks"] = [
                point for point in result["tasks"] if point["task_uuid"] not in omitted
            ]
            result["source_data_deleted_tasks"] = retired
    return DiagnosisStatsResponse.model_validate(result)
