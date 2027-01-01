"""只包含调度和耗时信息的临时进度，不包含质量指标或原始样本。"""

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

Stage = Literal[
    "starting", "retrieval", "selection", "pre_evaluation", "hydration", "evaluation", "finalizing"
]
MAX_EVALUATORS = 12
PROGRESS_KEY = "_live_progress_v1"


class EvaluatorTiming(BaseModel):
    model_config = ConfigDict(extra="forbid")

    uuid: str = Field(min_length=1, max_length=64)
    name: str = Field(max_length=128)
    mode: Literal["rule", "llm"]
    completed: NonNegativeInt
    active: bool
    work_ms: NonNegativeInt


class TaskProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    attempt: PositiveInt
    sequence: PositiveInt
    updated_at: AwareDatetime
    stage: Stage
    elapsed_ms: NonNegativeInt
    stage_ms: dict[Stage, NonNegativeInt]
    completed_samples: NonNegativeInt
    total_samples: NonNegativeInt | None
    completed_checks: NonNegativeInt
    total_checks: NonNegativeInt | None
    samples_per_second: float = Field(ge=0)
    checks_per_second: float = Field(ge=0)
    cumulative_work_ms: NonNegativeInt
    evaluators: list[EvaluatorTiming] = Field(max_length=MAX_EVALUATORS)
