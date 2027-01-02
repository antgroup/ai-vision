"""Public budget observations, kept independent of quality and TaskStats."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt


@dataclass(frozen=True)
class JudgeRequestSummary:
    reserved_slots: int = 0
    response_confirmed_attempts: int = 0
    unknown_attempts: int = 0
    request_error_attempts: int = 0
    total_cap: int | None = 30
    per_case_cap: int | None = 3
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_known_attempts: dict[str, int] = field(default_factory=dict)
    known_token_totals: dict[str, int] = field(default_factory=dict)


TokenField = Literal["input_tokens", "output_tokens", "total_tokens"]
_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


class WindowUsage(BaseModel):
    """Compact observations for window tasks without a bounded request policy."""

    model_config = ConfigDict(extra="forbid", strict=True)
    schema_version: Literal[2]
    pending: list[str] = Field(default_factory=list)
    responses: NonNegativeInt = 0
    errors: NonNegativeInt = 0
    counts: dict[TokenField, NonNegativeInt] = Field(default_factory=dict)
    totals: dict[TokenField, NonNegativeInt] = Field(default_factory=dict)

    def finish(self, ticket: str, outcome: str, usage: dict) -> None:
        if ticket not in self.pending:
            return
        self.pending.remove(ticket)
        if outcome == "response":
            self.responses += 1
        elif outcome == "request_error":
            self.errors += 1
        else:
            raise ValueError("invalid observation outcome")
        for key in usage["known_fields"]:
            if key not in _FIELDS or type(usage[key]) is not int or usage[key] < 0:
                raise ValueError("invalid usage")
            self.counts[key] = self.counts.get(key, 0) + 1
            self.totals[key] = self.totals.get(key, 0) + usage[key]

    def summary(self) -> JudgeRequestSummary:
        size = self.responses + self.errors + len(self.pending)
        if (
            set(self.counts) != set(self.totals)
            or len(self.pending) != len(set(self.pending))
            or any(n > self.responses for n in self.counts.values())
        ):
            raise ValueError("invalid usage coverage")
        return JudgeRequestSummary(
            reserved_slots=size,
            response_confirmed_attempts=self.responses,
            unknown_attempts=size - self.responses,
            request_error_attempts=self.errors,
            total_cap=None,
            per_case_cap=None,
            usage_known_attempts={k: self.counts.get(k, 0) for k in _FIELDS},
            known_token_totals={k: self.totals.get(k, 0) for k in _FIELDS},
            **{k: self.totals[k] if size and self.counts.get(k) == size else None for k in _FIELDS},
        )


def validate_ledger(ledger: dict | None) -> dict:
    if ledger is None:
        return {"schema_version": 1, "entries": []}
    if (
        not isinstance(ledger, dict)
        or set(ledger) != {"schema_version", "entries"}
        or ledger["schema_version"] != 1
        or not isinstance(ledger["entries"], list)
        or len(ledger["entries"]) > 30
    ):
        raise ValueError("unsupported Judge request ledger")
    tickets = set()
    for ordinal, entry in enumerate(ledger["entries"], 1):
        if (
            not isinstance(entry, dict)
            or entry.get("ordinal") != ordinal
            or not isinstance(entry.get("request_uuid"), str)
            or entry["request_uuid"] in tickets
            or entry.get("outcome")
            not in {"reserved", "dispatch_unknown", "response", "request_error"}
            or not isinstance(entry.get("logical_case_key"), str)
        ):
            raise ValueError("invalid Judge request ledger entry")
        tickets.add(entry["request_uuid"])
        usage = entry.get("usage", {})
        if not isinstance(usage, dict):
            raise ValueError("invalid Judge usage")
        fields = usage.get("known_fields", [])
        if (
            not isinstance(fields, list)
            or len(fields) != len(set(fields))
            or any(k not in {"input_tokens", "output_tokens", "total_tokens"} for k in fields)
        ):
            raise ValueError("invalid Judge usage coverage")
        for key in fields:
            value = usage.get(key)
            if type(value) is not int or not 0 <= value <= 2**63 - 1:
                raise ValueError("invalid Judge token count")
    return ledger


def judge_request_summary(ledger: dict | None) -> JudgeRequestSummary:
    if isinstance(ledger, dict) and ledger.get("schema_version") == 2:
        return WindowUsage.model_validate(ledger).summary()
    entries = validate_ledger(ledger)["entries"]
    counts, known_totals, aggregate = {}, {}, {}
    for key in _FIELDS:
        known = [
            e["usage"][key] for e in entries if key in e.get("usage", {}).get("known_fields", [])
        ]
        counts[key] = len(known)
        known_totals[key] = sum(known)
        aggregate[key] = sum(known) if entries and len(known) == len(entries) else None
    return JudgeRequestSummary(
        reserved_slots=len(entries),
        response_confirmed_attempts=sum(e["outcome"] == "response" for e in entries),
        request_error_attempts=sum(e["outcome"] == "request_error" for e in entries),
        unknown_attempts=sum(e["outcome"] != "response" for e in entries),
        usage_known_attempts=counts,
        known_token_totals=known_totals,
        **aggregate,
    )
