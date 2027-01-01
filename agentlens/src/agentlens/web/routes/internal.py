import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from agentlens.domain.errors import Conflict, ExternalUnavailable, Validation
from agentlens.domain.trace_source import NativeTraceSource
from agentlens.infra.antcollector import AntcollectorClient
from agentlens.infra.ob.tables.dataset_table import DatasetTable
from agentlens.infra.ob.tables.diagnoser_table import DiagnoserTable
from agentlens.infra.ob.tables.job_table import JobTable
from agentlens.infra.ob.tables.model_connection_table import ModelConnectionTable
from agentlens.infra.ob.tables.task_table import TaskTable
from agentlens.infra.signoz.client import SignozClient
from agentlens.infra.signoz.dialect import ColumnDialect
from agentlens.kernel.worker.runner import Runner
from agentlens.logging import get_logger
from agentlens.service.datasource.signoz import TraceStore
from agentlens.service.diagnosis_record_store import DiagnosisRecordStore
from agentlens.service.task_stats_store import TaskStatsStore
from agentlens.service.trace_deletion import (
    TRACE_DELETION_BATCH_SIZE,
    QuickRunReceiptAssociation,
)
from agentlens.web.deps import (
    _engine_factory,
    get_antcollector_client,
    get_column_dialect,
    get_native_trace_deletion,
    get_runtime,
    get_settings,
    get_signoz_client,
)

router = APIRouter(prefix="/internal", tags=["internal"])
_RUNNING_EXECUTIONS: set[asyncio.Task] = set()
_EXECUTION_SEMAPHORE: asyncio.Semaphore | None = None
_EXECUTION_LIMIT: int | None = None
_log = get_logger("runtime")


class ExecutePayload(BaseModel):
    task_uuid: str
    fenced_token: int


class NotifyPayload(BaseModel):
    task_uuid: str


class TraceDeletionSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    source_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")


class TraceDeletionQuickRunReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_uuid: str = Field(pattern=r"^[0-9a-f]{32}$")
    dataset_uuid: str = Field(pattern=r"^[0-9a-f]{32}$")
    job_uuid: str = Field(pattern=r"^[0-9a-f]{32}$")
    task_uuid: str = Field(pattern=r"^[0-9a-f]{32}$")
    agent_uuid: str = Field(min_length=1, max_length=64)


class TraceDeletionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    org_id: str = Field(min_length=1, max_length=128)
    space_id: str = Field(min_length=1, max_length=64)
    agent_id: str = Field(min_length=1, max_length=64)
    request_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")
    sources: list[TraceDeletionSource] = Field(max_length=1000)
    quick_run_receipts: list[TraceDeletionQuickRunReceipt] = Field(
        default_factory=list, max_length=TRACE_DELETION_BATCH_SIZE
    )

    def native_sources(self) -> list[NativeTraceSource]:
        if self.org_id != get_settings().signoz_org_id:
            raise Validation("invalid native Trace deletion organization")
        try:
            return [
                NativeTraceSource(self.org_id, self.space_id, self.agent_id, **source.model_dump())
                for source in self.sources
            ]
        except ValueError as exc:
            raise Validation("invalid native Trace deletion manifest") from exc


@router.post("/trace-deletion/{action}", response_model=None)
def trace_deletion(
    action: str,
    payload: TraceDeletionPayload,
    signoz: Annotated[SignozClient, Depends(get_signoz_client)],
    dialect: Annotated[ColumnDialect, Depends(get_column_dialect)],
):
    receipt_action = action in {"validate-receipts", "withdraw-receipts"}
    if not receipt_action and action not in {"prepare", "withdraw", "release"}:
        raise HTTPException(status_code=404, detail="unsupported Trace deletion action")
    deletion = get_native_trace_deletion()
    if deletion is None:
        raise ExternalUnavailable("diagnostic Trace deletion unavailable")
    sources = payload.native_sources()
    if receipt_action and (not payload.quick_run_receipts or not sources):
        raise Validation("invalid quick-run receipt scope")
    if not receipt_action and "quick_run_receipts" in payload.model_fields_set:
        raise Validation("invalid quick-run receipt scope")
    if not sources:
        return {"status": "ok"}
    try:
        if action == "prepare":
            deletion.prepare_copies(payload.request_id, sources, signoz, dialect)
        elif action == "withdraw":
            done = deletion.withdraw_copies(payload.request_id, sources)
            return {"status": "ok" if done else "pending"}
        elif receipt_action:
            receipts = [
                QuickRunReceiptAssociation(**receipt.model_dump())
                for receipt in payload.quick_run_receipts
            ]
            if action == "validate-receipts":
                deletion.validate_receipts(payload.request_id, sources, receipts)
            else:
                deletion.withdraw_receipts(payload.request_id, sources, receipts)
        else:
            deletion.gate.release(payload.request_id, sources)
    except Conflict as exc:
        if str(exc) == "source_busy":
            return JSONResponse(
                {"code": "source_busy"}, status_code=409, headers={"Retry-After": "1"}
            )
        if str(exc) == "trace_not_deletable":
            return JSONResponse({"code": "trace_not_deletable"}, status_code=409)
        raise ExternalUnavailable("diagnostic Trace deletion unavailable") from exc
    return {"status": "ok"}


def _make_runner(
    signoz: SignozClient,
    antcollector: AntcollectorClient,
    dialect: ColumnDialect,
    session: Session,
) -> Runner:
    settings = get_settings()
    return Runner(
        task_table=TaskTable(session),
        job_table=JobTable(session),
        dataset_table=DatasetTable(session),
        diagnoser_table=DiagnoserTable(session),
        model_connection_table=ModelConnectionTable(session),
        trace_store=TraceStore(signoz, dialect=dialect),
        record_store=DiagnosisRecordStore(
            signoz,
            antcollector,
            table=settings.diagnosis_record_table,
            dialect=dialect,
            trace_deletion=get_native_trace_deletion(),
        ),
        task_stats_store=TaskStatsStore(
            signoz,
            antcollector,
            table=settings.diagnosis_record_table,
            dialect=dialect,
            service_token=settings.token,
        ),
        self_uuid=settings.instance_uuid,
        session_factory=_engine_factory(),
        trace_deletion=get_native_trace_deletion(),
        progress_flush_interval_sec=settings.task_progress_flush_interval_sec,
        progress_heartbeat_sec=settings.task_progress_heartbeat_sec,
    )


async def _run_task(
    task_uuid: str,
    signoz: SignozClient,
    antcollector: AntcollectorClient,
    dialect: ColumnDialect,
) -> None:
    session = _engine_factory()()
    try:
        await _make_runner(signoz, antcollector, dialect, session).run(task_uuid)
    finally:
        session.close()


def _on_execution_done(task: asyncio.Task) -> None:
    _RUNNING_EXECUTIONS.discard(task)
    try:
        task.result()
    except asyncio.CancelledError:
        pass
    except Exception as exc:  # noqa: BLE001
        _log.warning("runtime.execute_task_fail", error=str(exc))


async def drain_execute_tasks() -> None:
    """Wait for accepted /internal/execute tasks before closing shared clients."""
    while _RUNNING_EXECUTIONS:
        tasks = list(_RUNNING_EXECUTIONS)
        await asyncio.gather(*tasks, return_exceptions=True)
        _RUNNING_EXECUTIONS.difference_update(task for task in tasks if task.done())


@router.post("/execute", status_code=202)
async def execute(
    payload: ExecutePayload,
    signoz: Annotated[SignozClient, Depends(get_signoz_client)],
    antcollector: Annotated[AntcollectorClient, Depends(get_antcollector_client)],
    dialect: Annotated[ColumnDialect, Depends(get_column_dialect)],
) -> dict:
    global _EXECUTION_LIMIT, _EXECUTION_SEMAPHORE
    limit = get_settings().worker_execute_concurrency
    if _EXECUTION_SEMAPHORE is None or _EXECUTION_LIMIT != limit:
        _EXECUTION_SEMAPHORE = asyncio.Semaphore(max(1, limit))
        _EXECUTION_LIMIT = limit
    if _EXECUTION_SEMAPHORE.locked():
        raise HTTPException(status_code=429, detail="worker execution concurrency limit reached")
    await _EXECUTION_SEMAPHORE.acquire()
    rt = get_runtime()
    if rt is not None and payload.fenced_token < rt.elector.fenced_token:
        _EXECUTION_SEMAPHORE.release()
        raise HTTPException(status_code=409, detail="stale fenced_token")

    async def run_with_slot() -> None:
        try:
            await _run_task(payload.task_uuid, signoz, antcollector, dialect)
        finally:
            _EXECUTION_SEMAPHORE.release()

    task = asyncio.create_task(run_with_slot(), name=f"runner:{payload.task_uuid}")
    _RUNNING_EXECUTIONS.add(task)
    task.add_done_callback(_on_execution_done)
    return {"status": "ack", "task_uuid": payload.task_uuid}


@router.post("/notify", status_code=200)
async def notify(payload: NotifyPayload) -> dict:
    rt = get_runtime()
    if rt is not None and rt.master is not None:
        rt.master.dispatch.request_dispatch()
    return {"status": "noted", "task_uuid": payload.task_uuid}
