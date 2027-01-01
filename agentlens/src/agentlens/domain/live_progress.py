"""Bounded, non-scoring Task live progress snapshot (schema v1) and slow-stage attribution."""

import json
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, NaiveDatetime, field_validator

SCHEMA_VERSION = 1
MAX_EVALUATORS = 64
MAX_PAYLOAD_BYTES = 32 * 1024

Stage = Literal[
    "prepare",
    "trace_discovery",
    "target_selection",
    "pre_evaluate",
    "trace_hydration",
    "projection",
    "evaluation",
    "record_write",
    "finalizing",
]
STAGES = get_args(Stage)
BottleneckKind = Literal[
    "none",
    "trace_retrieval",
    "target_selection",
    "pre_evaluate",
    "projection",
    "evaluator",
    "evaluation_balanced",
    "record_write",
]
_STAGE_GROUPS = {
    "trace_retrieval": ("trace_discovery", "trace_hydration"),
    "target_selection": ("target_selection",),
    "pre_evaluate": ("pre_evaluate",),
    "projection": ("projection",),
    "evaluation": ("evaluation",),
    "record_write": ("record_write",),
}
_MIN_WALL_MS = 1000
_MIN_STAGE_SHARE = 0.4
_MIN_EVALUATOR_SHARE = 0.5

_Count = Annotated[int, Field(ge=0)]
_Rate = Annotated[float, Field(ge=0)]
_Timestamp = Annotated[NaiveDatetime, Field(strict=False)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LiveProgressSamples(_Model):
    scanned: _Count | None
    total: _Count | None
    hydrated: _Count
    completed: _Count


class LiveProgressChecks(_Model):
    diagnosers: _Count
    planned: _Count | None
    completed: _Count
    evaluated: _Count
    pre_evaluated: _Count
    skipped: _Count
    failed: _Count
    in_flight: _Count


class LiveProgressThroughput(_Model):
    window_sec: _Count
    samples_per_min: _Rate | None
    checks_per_min: _Rate | None


class LiveProgressTimings(_Model):
    wall_ms: _Count
    stages_ms: dict[Stage, _Count]
    evaluation_work_ms: _Count
    queue_wait_ms: _Count
    parallelism: _Rate

    @field_validator("stages_ms")
    @classmethod
    def _all_stages(cls, value: dict) -> dict:
        if len(value) != len(STAGES):
            raise ValueError("stages_ms must list every stage")
        return value


class LiveProgressEvaluator(_Model):
    diagnoser_uuid: str
    name: str
    mode: str
    completed: _Count
    evaluated: _Count
    pre_evaluated: _Count
    skipped: _Count
    failed: _Count
    in_flight: _Count
    in_flight_max_ms: _Count
    work_ms: _Count
    avg_ms: _Rate | None
    max_ms: _Count
    critical_count: _Count
    critical_ms: _Count


class LiveProgressBottleneck(_Model):
    kind: BottleneckKind
    stage: Stage | None
    stage_share_pct: _Rate | None
    diagnoser_uuid: str | None
    diagnoser_name: str | None
    evaluator_share_pct: _Rate | None


class LiveProgress(_Model):
    """Runtime progress only; scores come exclusively from terminal ``stats``."""

    schema_version: Literal[1]
    attempt: _Count
    seq: _Count
    is_final: bool
    # Naive local wall time, matching the repository's datetime convention.
    started_at: _Timestamp
    updated_at: _Timestamp
    stale_after_ms: _Count
    active_stage: Stage
    active_stage_elapsed_ms: _Count
    samples: LiveProgressSamples
    checks: LiveProgressChecks
    throughput: LiveProgressThroughput
    timings: LiveProgressTimings
    evaluators: list[LiveProgressEvaluator] = Field(max_length=MAX_EVALUATORS)
    evaluators_truncated: bool
    bottleneck: LiveProgressBottleneck

    @classmethod
    def parse(cls, raw) -> "LiveProgress":
        """Validate a stored v1 snapshot; raise ``ValueError`` when malformed or oversized."""
        if encoded_size(raw) > MAX_PAYLOAD_BYTES:
            raise ValueError("live_progress payload is too large")
        return cls.model_validate(raw)


def _pct(part: float, whole: float) -> float:
    return round(100 * part / whole, 1) if whole > 0 else 0.0


def _bottleneck(kind: str, stage=None, stage_share=None, evaluator=None, evaluator_share=None):
    return {
        "kind": kind,
        "stage": stage,
        "stage_share_pct": stage_share,
        "diagnoser_uuid": evaluator["diagnoser_uuid"] if evaluator else None,
        "diagnoser_name": evaluator["name"] if evaluator else None,
        "evaluator_share_pct": evaluator_share,
    }


def diagnose_bottleneck(stages_ms: dict, evaluators: list[dict], wall_ms: float) -> dict:
    """Name the stage or evaluator that dominates wall time; deterministic and pure."""
    if wall_ms < _MIN_WALL_MS:
        return _bottleneck("none")
    totals = {
        group: sum(stages_ms.get(stage, 0) for stage in stages)
        for group, stages in _STAGE_GROUPS.items()
    }
    group = max(_STAGE_GROUPS, key=lambda name: totals[name])
    share = totals[group] / wall_ms
    if share < _MIN_STAGE_SHARE:
        return _bottleneck("none")
    share_pct = _pct(totals[group], wall_ms)
    if group == "trace_retrieval":
        stage = max(_STAGE_GROUPS[group], key=lambda name: stages_ms.get(name, 0))
        return _bottleneck("trace_retrieval", stage, _pct(stages_ms[stage], wall_ms))
    if group != "evaluation":
        return _bottleneck(group, group, share_pct)
    top = max(evaluators, key=lambda e: e["critical_ms"], default=None)
    if top and top["critical_ms"] >= _MIN_EVALUATOR_SHARE * totals[group]:
        return _bottleneck(
            "evaluator", "evaluation", share_pct, top, _pct(top["critical_ms"], totals[group])
        )
    return _bottleneck("evaluation_balanced", "evaluation", share_pct)


def encoded_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
