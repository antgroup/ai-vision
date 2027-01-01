"""Sample bounded native Trace pages for an already authorized Agent."""

import json

from requests.exceptions import RequestException

from apps.core.services.observation_subject_service import ObservationSubjectError
from apps.core.services.trace_query_service import (
    TraceProviderNotConfiguredError,
    TraceQueryServiceError,
    get_default_trace_query_service,
)
from apps.core.trace_query.memory_budget import query_memory_scope

MAX_SAMPLE_SIZE = 500
PAGE_SIZE = 100


class InsightSourceError(Exception):
    def __init__(self, key="source_unavailable"):
        self.key = key
        super().__init__(key)


def _sample(row):
    # Native previews select the last message and remove media before clipping.
    # Decode their envelope once, even when the selected message is itself JSON.
    preview = row["ioPreview"]
    if not isinstance(preview, dict) or preview.get("complete") is not True:
        raise InsightSourceError()
    start_ms = int(row["start_time_unix_nano"]) // 1_000_000
    end_ns = row.get("end_time_unix_nano")
    status = row.get("status_code")

    def body(field):
        raw = preview[field]
        if not raw:
            return "[redacted]" if preview[field + "Truncated"] else ""
        envelope = json.loads(raw)
        if not isinstance(envelope, dict) or not isinstance(
            envelope.get("content"), str
        ):
            raise InsightSourceError()
        if envelope.get("directionMismatch"):
            return "[redacted]"
        value = envelope["content"]
        if not value.strip() and preview[field + "Truncated"]:
            return "[redacted]"
        return value

    return {
        "trace_id": row["trace_id"],
        "start_ms": start_ms,
        "end_ms": int(end_ns) // 1_000_000 if end_ns is not None else start_ms,
        "input": body("input"),
        "output": body("output"),
        "truncated": preview["inputTruncated"] or preview["outputTruncated"],
        "is_error": status == 2 if status is not None else None,
        "duration_ms": row.get("duration_ms"),
        "total_tokens": row.get("total_tokens"),
    }


def sample_traces(*, space, user, agent, start_ms, end_ms, limit, errors_only=False):
    """Return the newest samples and the full matching count for [start_ms, end_ms)."""
    if (
        type(limit) is not int
        or not 1 <= limit <= MAX_SAMPLE_SIZE
        or type(start_ms) is not int
        or type(end_ms) is not int
        or start_ms >= end_ms
        or not agent.uuid
        or not agent.agent_product
        or agent.space_id != space.pk
    ):
        raise InsightSourceError()
    params = {
        "agent_product": agent.agent_product,
        "agent_uuid": str(agent.uuid),
        "from": start_ms,
        "to": end_ms,
        "limit": min(limit, PAGE_SIZE),
        "orderBy": "start_time_unix_nano.desc",
        "fields": [
            "trace_id",
            "start_time_unix_nano",
            "end_time_unix_nano",
            "status_code",
            "duration_ms",
            "total_tokens",
            "ioPreview",
        ],
    }
    if errors_only:
        params["filters"] = [{"field": "status_code", "op": "=", "value": 2}]
    try:
        samples = []
        seen = set()
        matched = None
        service = get_default_trace_query_service()
        for offset in range(0, limit, PAGE_SIZE):
            # Apply the same concurrency and byte budget as foreground reads.
            with query_memory_scope():
                result = service.list_traces(
                    space=space,
                    user=user,
                    query_params={**params, "page": offset // PAGE_SIZE + 1},
                    source_system_override="signoz",
                )
            rows, meta = result["data"], result["meta"]
            total = meta["totalItems"]
            if (
                meta.get("complete") is not True
                or meta.get("agent_uuid") != str(agent.uuid)
                or type(total) is not int
                or total < 0
                or (matched is not None and total != matched)
                or len(rows) != min(total - offset, params["limit"])
            ):
                raise InsightSourceError()
            matched = total
            for row in rows[: limit - offset]:
                # Reject an unstable page boundary before sending any excerpts.
                if row["trace_id"] in seen:
                    raise InsightSourceError()
                seen.add(row["trace_id"])
                samples.append(_sample(row))
            if len(samples) >= min(matched, limit):
                break
        return samples, matched
    except TraceProviderNotConfiguredError:
        raise InsightSourceError("unsupported_source") from None
    except (
        TraceQueryServiceError,
        RequestException,
        ObservationSubjectError,
        KeyError,
        TypeError,
        ValueError,
    ):
        raise InsightSourceError() from None
