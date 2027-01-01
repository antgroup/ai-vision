from typing import Annotated, Literal

from pydantic import BaseModel, Field

from agentlens.domain.enums import TaskStatus
from agentlens.domain.judge_usage import JudgeRequestSummary
from agentlens.domain.task_stats import TaskStats
from agentlens.web.schemas.common import LocalDateTime


class ProgressCount(BaseModel):
    completed: int
    total: int | None


class RecentThroughput(BaseModel):
    samples_per_sec: float
    checks_per_sec: float
    window_seconds: int


class TraceRetrievalTiming(BaseModel):
    wall_ms: int
    phase1_ms: int
    hydrate_ms: int
    batch_count: int


class EvaluatorIdentity(BaseModel):
    diagnoser_uuid: str
    name: str
    mode: str


class EvaluatorTiming(EvaluatorIdentity):
    completed_checks: int
    total_checks: int
    cumulative_work_ms: int
    wall_ms: int
    avg_ms: int | None
    p95_ms: int | None


class ProgressStages(BaseModel):
    trace_retrieval: TraceRetrievalTiming
    evaluators: list[EvaluatorTiming]
    omitted_evaluators: int


class TraceRetrievalBottleneck(BaseModel):
    kind: Literal["trace_retrieval"]


class EvaluatorBottleneck(EvaluatorIdentity):
    kind: Literal["evaluator"]


class TaskProgress(BaseModel):
    attempt: int
    updated_at: LocalDateTime
    elapsed_ms: int
    samples: ProgressCount
    checks: ProgressCount
    recent_throughput: RecentThroughput
    current_stage: Literal[
        "trace_retrieval", "pre_evaluation", "hydration", "evaluation", "finalizing"
    ]
    stages: ProgressStages
    bottleneck: (
        Annotated[TraceRetrievalBottleneck | EvaluatorBottleneck, Field(discriminator="kind")]
        | None
    )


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
    progress: TaskProgress | None = None
    source_data_deleted: bool = False
    judge_request_summary: JudgeRequestSummary | None = None
    judge_request_summary_state: Literal["not_enabled", "available", "unavailable"] = "not_enabled"
    definition_source: str = "legacy_current_definition"
    diagnoser_definitions: dict = {}
    gmt_create: LocalDateTime
    gmt_modified: LocalDateTime
