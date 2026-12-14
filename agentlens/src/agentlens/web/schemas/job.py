from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, with_config
from typing_extensions import TypedDict

from agentlens.domain.enums import JobStatus, JobTriggerType
from agentlens.domain.job import SAVE_BADCASE_ONLY, effective_job_spec
from agentlens.web.schemas.common import LocalDateTime, ResourceScopeCreate
from agentlens.web.schemas.dataset import DatasetOut


def _validate_job_spec(value: dict[str, Any]) -> dict[str, Any]:
    if SAVE_BADCASE_ONLY in value and not isinstance(value[SAVE_BADCASE_ONLY], bool):
        raise ValueError(f"{SAVE_BADCASE_ONLY} must be a bool")
    return value


class JobCreate(ResourceScopeCreate):
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    trigger_type: JobTriggerType
    schedule_cron: str | None = None
    status: JobStatus = JobStatus.ENABLED
    dataset_uuid: str
    diagnoser_uuids: list[str]
    spec: dict[str, Any] = Field(default_factory=lambda: effective_job_spec(None))
    creator: str | None = None
    modifier: str | None = None

    @field_validator("spec")
    @classmethod
    def validate_spec(cls, value: dict[str, Any]) -> dict[str, Any]:
        return effective_job_spec(_validate_job_spec(value))


class JobUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = None
    trigger_type: JobTriggerType | None = None
    schedule_cron: str | None = None
    status: JobStatus | None = None
    dataset_uuid: str | None = None
    diagnoser_uuids: list[str] | None = None
    spec: dict[str, Any] | None = None
    modifier: str | None = None

    @field_validator("spec")
    @classmethod
    def validate_spec(cls, value: dict[str, Any] | None) -> dict[str, Any]:
        if value is None:
            raise ValueError("spec must be an object")
        return _validate_job_spec(value)


@with_config(ConfigDict(extra="forbid"))
class DatasetScanChanges(TypedDict, total=False):
    limit: Annotated[int, Field(strict=True, gt=0)]
    time_range: Annotated[str, Field(pattern=r"^[1-9][0-9]*[mhd]$")]
    time_offset: Annotated[str, Field(pattern=r"^[1-9][0-9]*[mhd]$")]
    where: str


class JobConfigurationUpdate(JobUpdate):
    model_config = ConfigDict(extra="forbid")
    dataset_uuid: str = Field(min_length=1)
    dataset_query: DatasetScanChanges

    @field_validator("name", "description", "trigger_type", "status", "diagnoser_uuids")
    @classmethod
    def require_non_null_if_set(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("field cannot be null")
        return value


class JobOut(BaseModel):
    uuid: str
    space_uuid: str
    agent_uuid: str
    name: str
    description: str
    trigger_type: JobTriggerType
    schedule_cron: str | None
    status: JobStatus
    dataset_uuid: str
    diagnoser_uuids: list[str]
    spec: dict[str, Any]
    gmt_create: LocalDateTime
    gmt_modified: LocalDateTime
    creator: str | None
    modifier: str | None


class JobTriggerResponse(BaseModel):
    task_uuid: str


class JobConfigurationOut(BaseModel):
    job: JobOut
    dataset: DatasetOut
