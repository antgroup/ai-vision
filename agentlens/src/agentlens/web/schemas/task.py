from typing import Literal

from pydantic import BaseModel

from agentlens.domain.enums import TaskStatus
from agentlens.domain.judge_usage import JudgeRequestSummary
from agentlens.domain.task_progress import STALE_AFTER_MS, TaskProgress
from agentlens.domain.task_stats import TaskStats
from agentlens.web.schemas.common import LocalDateTime


class TaskProgressOut(TaskProgress):
    updated_at: LocalDateTime
    # Measured by this service, so readers need not compare their clock with updated_at.
    age_ms: int
    stale_after_ms: int = STALE_AFTER_MS


class TaskOut(BaseModel):
    uuid: str
    job_uuid: str
    status: TaskStatus
    worker: str | None
    scheduled_at: LocalDateTime
    started_at: LocalDateTime | None
    finished_at: LocalDateTime | None
    attempt: int
    msg: str
    stats: TaskStats | None = None
    progress: TaskProgressOut | None = None
    source_data_deleted: bool = False
    judge_request_summary: JudgeRequestSummary | None = None
    judge_request_summary_state: Literal["not_enabled", "available", "unavailable"] = "not_enabled"
    definition_source: str = "legacy_current_definition"
    diagnoser_definitions: dict = {}
    gmt_create: LocalDateTime
    gmt_modified: LocalDateTime
