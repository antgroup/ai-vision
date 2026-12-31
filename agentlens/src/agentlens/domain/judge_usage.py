"""Public model usage observations, kept independent of quality and TaskStats."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field

TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


@dataclass(frozen=True)
class JudgeRequestSummary:
    reserved_slots: int = 0
    response_confirmed_attempts: int = 0
    unknown_attempts: int = 0
    request_error_attempts: int = 0
    total_cap: int = 30
    per_case_cap: int = 3
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    usage_known_attempts: dict[str, int] = field(default_factory=dict)
    known_token_totals: dict[str, int] = field(default_factory=dict)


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
            or any(k not in TOKEN_FIELDS for k in fields)
        ):
            raise ValueError("invalid Judge usage coverage")
        for key in fields:
            value = usage.get(key)
            if type(value) is not int or not 0 <= value <= 2**63 - 1:
                raise ValueError("invalid Judge token count")
    return ledger


def judge_request_summary(ledger: dict | None) -> JudgeRequestSummary:
    entries = validate_ledger(ledger)["entries"]
    counts, known_totals, aggregate = {}, {}, {}
    for key in TOKEN_FIELDS:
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


@dataclass(frozen=True)
class JudgeUsage:
    """Running totals for a Task without a request budget.

    An attempt counts from dispatch. One that is in flight, failed, or was lost with its
    Worker leaves the token totals partial, so an aggregate is null rather than zero.
    """

    attempts: int = 0
    finished_attempts: int = 0
    usage_known_attempts: dict[str, int] = field(default_factory=dict)
    known_token_totals: dict[str, int] = field(default_factory=dict)

    @classmethod
    def load(cls, stored: dict | None) -> JudgeUsage:
        known = stored or {}
        return cls(**{key: known[key] for key in cls.__dataclass_fields__ if key in known})

    def dispatched(self) -> dict:
        return asdict(self) | {"attempts": self.attempts + 1}

    def finished(self, tokens: Mapping[str, int]) -> dict:
        counts, totals = dict(self.usage_known_attempts), dict(self.known_token_totals)
        for key, value in tokens.items():
            counts[key] = counts.get(key, 0) + 1
            totals[key] = totals.get(key, 0) + value
        return asdict(self) | {
            "finished_attempts": self.finished_attempts + 1,
            "usage_known_attempts": counts,
            "known_token_totals": totals,
        }

    def summary(self) -> dict:
        counts = {key: self.usage_known_attempts.get(key, 0) for key in TOKEN_FIELDS}
        totals = {key: self.known_token_totals.get(key, 0) for key in TOKEN_FIELDS}
        return {
            "attempts": self.attempts,
            "finished_attempts": self.finished_attempts,
            "usage_known_attempts": counts,
            "known_token_totals": totals,
            **{
                key: totals[key] if self.attempts and counts[key] == self.attempts else None
                for key in TOKEN_FIELDS
            },
        }
