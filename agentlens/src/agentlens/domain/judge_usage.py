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


_TOKEN_KEYS = ("input_tokens", "output_tokens", "total_tokens")
_UNBOUNDED_SUMMARY_KEYS = {
    "schema_version",
    "reserved_slots",
    "response_confirmed_attempts",
    "unknown_attempts",
    "request_error_attempts",
    "usage_known_attempts",
    "known_token_totals",
}


def new_unbounded_usage_summary() -> dict:
    return {
        "schema_version": 2,
        "reserved_slots": 0,
        "response_confirmed_attempts": 0,
        "unknown_attempts": 0,
        "request_error_attempts": 0,
        "usage_known_attempts": {key: 0 for key in _TOKEN_KEYS},
        "known_token_totals": {key: 0 for key in _TOKEN_KEYS},
    }


def record_unbounded_usage(summary: dict | None, observation: dict) -> dict:
    """Accumulate one completed LLM attempt into an O(1) bounded summary."""
    current = (
        new_unbounded_usage_summary() if summary is None else validate_unbounded_usage(summary)
    )
    outcome = observation.get("outcome")
    if outcome not in {"response", "request_error", "dispatch_unknown", "reserved"}:
        raise ValueError("invalid Judge observation outcome")
    current["reserved_slots"] += 1
    if outcome == "response":
        current["response_confirmed_attempts"] += 1
    else:
        current["unknown_attempts"] += 1
        if outcome == "request_error":
            current["request_error_attempts"] += 1
    usage = observation.get("usage", {})
    if not isinstance(usage, dict):
        raise ValueError("invalid Judge usage")
    known_fields = usage.get("known_fields", [])
    if (
        not isinstance(known_fields, list)
        or len(known_fields) != len(set(known_fields))
        or any(key not in _TOKEN_KEYS for key in known_fields)
    ):
        raise ValueError("invalid Judge usage coverage")
    for key in known_fields:
        value = usage.get(key)
        if type(value) is not int or not 0 <= value <= 2**63 - 1:
            raise ValueError("invalid Judge token count")
        current["usage_known_attempts"][key] += 1
        current["known_token_totals"][key] += value
    return current


def validate_unbounded_usage(summary: dict) -> dict:
    if (
        not isinstance(summary, dict)
        or set(summary) != _UNBOUNDED_SUMMARY_KEYS
        or summary["schema_version"] != 2
    ):
        raise ValueError("unsupported Judge usage summary")
    for count_key in (
        "reserved_slots",
        "response_confirmed_attempts",
        "unknown_attempts",
        "request_error_attempts",
    ):
        value = summary[count_key]
        if type(value) is not int or value < 0:
            raise ValueError("invalid Judge usage counter")
    reserved = summary["reserved_slots"]
    if summary["response_confirmed_attempts"] + summary["unknown_attempts"] != reserved:
        raise ValueError("inconsistent Judge attempt counts")
    if summary["request_error_attempts"] > summary["unknown_attempts"]:
        raise ValueError("inconsistent Judge error count")
    for map_key in ("usage_known_attempts", "known_token_totals"):
        mapping = summary[map_key]
        if not isinstance(mapping, dict) or set(mapping) != set(_TOKEN_KEYS):
            raise ValueError("invalid Judge token summary map")
        for key in _TOKEN_KEYS:
            value = mapping[key]
            if type(value) is not int or not 0 <= value <= 2**63 - 1:
                raise ValueError("invalid Judge token summary value")
            if map_key == "usage_known_attempts" and value > reserved:
                raise ValueError("invalid Judge usage coverage count")
    return {
        **summary,
        "usage_known_attempts": dict(summary["usage_known_attempts"]),
        "known_token_totals": dict(summary["known_token_totals"]),
    }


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
            or any(k not in _TOKEN_KEYS for k in fields)
        ):
            raise ValueError("invalid Judge usage coverage")
        for key in fields:
            value = usage.get(key)
            if type(value) is not int or not 0 <= value <= 2**63 - 1:
                raise ValueError("invalid Judge token count")
    return ledger


def judge_request_summary(ledger: dict | None) -> JudgeRequestSummary:
    if isinstance(ledger, dict) and ledger.get("schema_version") == 2:
        validated = validate_unbounded_usage(ledger)
        reserved = validated["reserved_slots"]
        counts = validated["usage_known_attempts"]
        known_totals = validated["known_token_totals"]
        aggregate = {
            key: known_totals[key] if reserved > 0 and counts[key] == reserved else None
            for key in _TOKEN_KEYS
        }
        return JudgeRequestSummary(
            reserved_slots=reserved,
            response_confirmed_attempts=validated["response_confirmed_attempts"],
            request_error_attempts=validated["request_error_attempts"],
            unknown_attempts=validated["unknown_attempts"],
            total_cap=None,
            per_case_cap=None,
            usage_known_attempts=counts,
            known_token_totals=known_totals,
            **aggregate,
        )
    entries = validate_ledger(ledger)["entries"]
    counts, known_totals, aggregate = {}, {}, {}
    for key in _TOKEN_KEYS:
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
