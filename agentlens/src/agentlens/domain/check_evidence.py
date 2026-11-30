"""Content-free, optional examples accompanying a frozen TaskStats span."""

from typing import Annotated, Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_CHECK_EXAMPLES = 20
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
EvidenceItem = Literal[
    "current_request",
    "final_response",
    "executed_artifact",
    "observed_fact_comparison",
    "provided_context",
]
Phase = Literal["pre_evaluate", "applicability", "evaluate"]
SkipCode = Literal[
    "not_applicable",
    "missing_required_evidence",
    "privacy_redacted",
    "budget_exhausted",
    "query_missing_or_blank",
    "intent_not_applicable",
    "intent_unavailable",
    "intent_ambiguous",
    "query_starts_with_http_url",
    "personalization_not_applicable",
    "missing_material",
    "missing_materials",
    "insufficient_material",
    "other",
]
_SKIP_CODES = frozenset(get_args(SkipCode))


def safe_skip_code(reason: str) -> SkipCode:
    reason = reason.partition(":")[0].strip()
    if reason == "query_input_missing_or_blank" or reason.endswith("_query_input_missing_or_blank"):
        return "query_missing_or_blank"
    return cast(SkipCode, reason) if reason in _SKIP_CODES else "other"


def public_skip_reasons(stored: dict) -> dict:
    """Historical pre-evaluate reason keys could contain arbitrary executor text."""
    public = {}
    for uuid, counts in stored.items():
        if not isinstance(counts, dict):
            continue
        safe = public[uuid] = {}
        for reason, count in counts.items():
            if not isinstance(reason, str) or type(count) is not int or count < 0:
                continue
            code = safe_skip_code(reason)
            safe[code] = safe.get(code, 0) + count
    return public


class CheckIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    trace_id: Identifier
    diagnoser_uuid: Identifier


class SkippedCheck(CheckIdentity):
    phase: Phase
    reason: SkipCode
    evidence: list[EvidenceItem] = Field(max_length=len(get_args(EvidenceItem)))


class EvaluatedCheck(CheckIdentity):
    # Fully judged metrics for this Trace and this quality Diagnoser only.
    good: int = Field(ge=0)
    bad: int = Field(ge=0)


class CheckExamples(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    skipped: list[SkippedCheck] = Field(default_factory=list, max_length=MAX_CHECK_EXAMPLES)
    evaluated: list[EvaluatedCheck] = Field(default_factory=list, max_length=MAX_CHECK_EXAMPLES)


def read_check_examples(raw: object, stats: dict) -> CheckExamples | None:
    """Discard unsupported examples independently of the canonical scoring facts."""
    if raw is None or stats.get("schema_version") != 3 or not stats.get("skip_reasons"):
        return None
    try:
        examples = CheckExamples.model_validate(raw)
    except ValidationError:
        return None
    definitions = stats["diagnoser_definitions"]
    reasons = public_skip_reasons(stats["skip_reasons"])
    seen = set()
    for check in examples.skipped:
        pair = (check.trace_id, check.diagnoser_uuid)
        counts = reasons.get(check.diagnoser_uuid, {})
        if (
            pair in seen
            or not counts.get(check.reason)
            or len(set(check.evidence)) != len(check.evidence)
        ):
            return None
        counts[check.reason] -= 1
        seen.add(pair)
    for judged in examples.evaluated:
        definition = definitions.get(judged.diagnoser_uuid)
        pair = (judged.trace_id, judged.diagnoser_uuid)
        if (
            pair in seen
            or not definition
            or definition["score_role"] != "quality"
            or judged.good + judged.bad != len(definition["metrics"])
        ):
            return None
        seen.add(pair)
    return examples
