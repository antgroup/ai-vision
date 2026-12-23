"""Exact selections over server-authorized business rows."""

import re

_TRACE_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def validate_explicit_trace_ids(trace_ids):
    """Validate a finite exact selection without constructing execution policy."""
    if (
        not isinstance(trace_ids, list)
        or not 1 <= len(trace_ids) <= 10
        or any(not isinstance(value, str) or not _TRACE_ID.fullmatch(value) for value in trace_ids)
        or len(set(trace_ids)) != len(trace_ids)
    ):
        raise ValueError("invalid explicit diagnosis Trace selection")


def group_diagnosis_input_rows(rows, trace_ids):
    """After physical source filtering, require the entire selection."""
    grouped = {}
    for row in rows:
        grouped.setdefault(str(row.get("trace_id")), []).append(row)
    if set(grouped) != set(trace_ids):
        raise ValueError("diagnosis input selection is outside the authorized source scope")
    return grouped
