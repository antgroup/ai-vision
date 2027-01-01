"""Public budget observations, kept independent of quality and TaskStats."""

from __future__ import annotations

from dataclasses import dataclass, field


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


_TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")


def new_window_usage() -> dict:
    """普通任务只累计计数，保留待收尾的票据，避免账本随样本数线性增长。"""
    return {
        "schema_version": "window_usage_v1",
        "pending": [],
        "responses": 0,
        "errors": 0,
        "counts": dict.fromkeys(_TOKEN_FIELDS, 0),
        "totals": dict.fromkeys(_TOKEN_FIELDS, 0),
    }


def _window_summary(ledger: dict) -> JudgeRequestSummary:
    responses, errors = ledger["responses"], ledger["errors"]
    counts, totals = ledger["counts"], ledger["totals"]
    pending = ledger["pending"]
    if (
        not isinstance(pending, list)
        or not all(isinstance(ticket, str) for ticket in pending)
        or len(set(pending)) != len(pending)
        or not isinstance(counts, dict)
        or not isinstance(totals, dict)
        or set(counts) != set(_TOKEN_FIELDS)
        or set(totals) != set(_TOKEN_FIELDS)
        or any(
            type(n) is not int or n < 0
            for n in (responses, errors, *counts.values(), *totals.values())
        )
        or any(n > responses for n in counts.values())
    ):
        raise ValueError("invalid window request usage")
    total = len(pending) + responses + errors
    return JudgeRequestSummary(
        reserved_slots=total,
        response_confirmed_attempts=responses,
        unknown_attempts=len(pending) + errors,
        request_error_attempts=errors,
        total_cap=None,
        per_case_cap=None,
        usage_known_attempts=counts,
        known_token_totals=totals,
        **{key: totals[key] if total and counts[key] == total else None for key in _TOKEN_FIELDS},
    )


def judge_request_summary(ledger: dict | None) -> JudgeRequestSummary:
    if isinstance(ledger, dict) and ledger.get("schema_version") == "window_usage_v1":
        return _window_summary(ledger)
    entries = validate_ledger(ledger)["entries"]
    counts, known_totals, aggregate = {}, {}, {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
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
