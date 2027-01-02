from typing import Literal

from pydantic import BaseModel

from agentlens.domain.enums import TaskStatus
from agentlens.domain.judge_usage import JudgeRequestSummary
from agentlens.domain.task_progress import ProgressPhase, StageName
from agentlens.domain.task_stats import TaskStats
from agentlens.web.schemas.common import LocalDateTime


class SampleProgressOut(BaseModel):
    total: int | None = None
    completed: int = 0
    in_progress: int = 0
    failed: int = 0


class CheckProgressOut(BaseModel):
    total: int | None = None
    completed: int = 0
    evaluated: int = 0
    skipped: int = 0
    failed: int = 0
    in_progress: int = 0


class TimingProgressOut(BaseModel):
    wall_elapsed_ms: int = 0
    cumulative_work_ms: int = 0
    parallelism_ratio: float = 0.0


class ThroughputProgressOut(BaseModel):
    window_sec: float
    samples_per_sec: float = 0.0
    checks_per_sec: float = 0.0


class StageTimingOut(BaseModel):
    stage: StageName
    wall_ms: int = 0
    cumulative_ms: int = 0
    count: int = 0
    avg_ms: float = 0.0
    max_ms: int = 0
    share_pct: float = 0.0
    active: bool = False


class EvaluatorTimingOut(BaseModel):
    diagnoser_uuid: str
    name: str
    mode: Literal["rule", "llm"]
    model_name: str | None = None
    completed: int = 0
    skipped: int = 0
    failed: int = 0
    in_progress: int = 0
    cumulative_ms: int = 0
    avg_ms: float = 0.0
    max_ms: int = 0
    share_pct: float = 0.0


class BottleneckOut(BaseModel):
    kind: Literal["stage", "evaluator"]
    stage: StageName
    diagnoser_uuid: str | None = None
    label: str
    mode: Literal["rule", "llm"] | None = None
    model_name: str | None = None
    elapsed_ms: int
    share_pct: float
    stage_share_pct: float


class TaskProgressOut(BaseModel):
    attempt: int
    sequence: int
    phase: ProgressPhase
    started_at: LocalDateTime
    updated_at: LocalDateTime
    stale: bool
    stale_after_sec: float
    samples: SampleProgressOut
    checks: CheckProgressOut
    timing: TimingProgressOut
    throughput: ThroughputProgressOut
    stages: list[StageTimingOut] = []
    evaluators: list[EvaluatorTimingOut] = []
    bottleneck: BottleneckOut | None = None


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
