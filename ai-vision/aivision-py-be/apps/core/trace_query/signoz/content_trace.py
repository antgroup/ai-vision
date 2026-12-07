"""Read the one native Trace that can satisfy an exact-ID content query."""
from __future__ import annotations

import re
from dataclasses import replace

from apps.core.services.model_pricing import get_space_model_prices

from ..content import parse_content_filter
from ..native_query import FIELDS, NativeTraceWindow, _decode, validate_params
from ..semantics.observations import timestamp_ns
from ..types import TraceQueryServiceError


_TRACE_ID = re.compile(r"[a-fA-F0-9]{32}")


def _trace_id(params):
    if params.get("purpose") or not parse_content_filter(params).active:
        return None
    search = params.get("searchType", params.get("search_type", "traceId"))
    # Native ingestion writes exactly 32 lowercase hex digits. A whole ID
    # in the case-insensitive Trace ID search can only match that one ID.
    candidates = (params.get("trace_id"), params.get("traceId"),
                  params.get("keyword") if search == "traceId" else None)
    return next((candidate.lower() for candidate in candidates
                 if isinstance(candidate, str) and _TRACE_ID.fullmatch(candidate)), None)


def _known_fields(params, *, facets_only):
    # A compatibility window discovers fields from every trace. A field absent
    # from this candidate cannot prove that it is absent from that wider schema.
    filters = _decode(params.get("filters") or [])
    if isinstance(filters, dict):
        filters = [filters] if "field" in filters else [{"field": key} for key in filters]
    if not isinstance(filters, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("field"), str) or item["field"] not in FIELDS
        for item in filters
    ):
        return False
    if facets_only:
        return True
    fields = _decode(params.get("fields"))
    if isinstance(fields, str):
        fields = [field.strip() for field in fields.split(",")]
    order = params.get("orderBy", params.get("order_by", "start_time_unix_nano.desc"))
    return (isinstance(order, str) and order.removeprefix("-").removesuffix(".desc").removesuffix(".asc") in FIELDS
            and (fields is None or isinstance(fields, list)
                 and all(isinstance(field, str) and field in FIELDS for field in fields)))


def _count(client, path, scope, trace_id):
    result = client.get(path, params={**scope, "media_view": "1", "view": "count"})
    if result.get("traceId") == trace_id and result.get("view") == "count":
        return result.get("spanCount")
    if result.get("traceId") == trace_id and "view" not in result and isinstance(result.get("spans"), list):
        # Older SigNoz ignores the view selector. Use its independently
        # computed, exact-ID list count to verify the first body.
        result = client.get("/api/v1/ai-vision/traces", params={**scope, "trace_id": trace_id, "page": 1, "limit": 1})
        rows = result.get("data")
        if (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                and rows[0].get("trace_id") == trace_id):
            return rows[0].get("span_count")
    return None


def _read_candidate(provider, query, trace_id, scope, client):
    path = f"/api/v1/ai-vision/traces/{trace_id}"
    try:
        # Read full stored content (including attachment descriptors), with no
        # original attachment blob fetch or presentation-only outline/preview.
        detail = client.get(path, params={**scope, "media_view": "1"})
    except TraceQueryServiceError as exc:
        if exc.code == 3019:
            return []
        if exc.code == 3036:
            raise TraceQueryServiceError(
                "The selected Trace exceeds the content-filter data budget; narrow the time range", 3036,
            ) from exc
        raise
    spans = detail.get("spans")
    if (detail.get("traceId") != trace_id or "view" in detail or not isinstance(spans, list) or not spans
            or any(not isinstance(span, dict) or span.get("trace_id") != trace_id for span in spans)):
        raise TraceQueryServiceError("Invalid complete Trace detail; retry", 3035)
    ids = [span.get("span_id") for span in spans]
    if any(not isinstance(sid, str) or not sid for sid in ids) or len(set(ids)) != len(spans):
        raise TraceQueryServiceError("Invalid Trace span identities; retry", 3035)
    physical_columns = (("space_id", "space_id"), ("user", "user_id"), ("agent_product", "agent_product"))
    for span in spans:
        start = timestamp_ns(span.get("start_time_unix_nano"))
        if (start is None or not scope["from"] * 1000000 <= start < scope["to"] * 1000000
                or any(scope.get(key) and span.get(column) != scope[key] for key, column in physical_columns)):
            raise TraceQueryServiceError("Trace detail differs from the authorized scope or time range", 3035)
    provider._verify_scope(query, spans, verify_agent=False)
    try:
        count = _count(client, path, scope, trace_id)
    except TraceQueryServiceError as exc:
        if exc.code == 3019:
            raise TraceQueryServiceError("Trace changed before the completeness check; retry", 3035) from exc
        raise
    if type(count) is not int or len(spans) != count:
        raise TraceQueryServiceError("Incomplete Trace spans or storage row limit; narrow the time range or retry", 3035)
    if query.agent_uuid:
        agents = {str(provider._span_resource(span).get("aivision.agent.id") or "") for span in spans}
        if len(agents) != 1 or "" in agents:
            raise TraceQueryServiceError("Missing or mixed Agent identity in Trace detail; retry", 3035)
        if agents != {query.agent_uuid}:
            return []
    return [detail]


def query_exact_content_window(provider, query, *, facets_only=False):
    trace_id = _trace_id(query.query_params)
    if trace_id is None or not _known_fields(query.query_params, facets_only=facets_only):
        return None
    validate_params(query.query_params)
    # Route through the standard scoped client. Canonical predicates (including
    # public username) apply locally over every authorized span of the Trace.
    scope_keys = {"from", "to", "fromTimestamp", "toTimestamp", "agent_product", "agent_uuid"}
    scope_query = replace(query, query_params={key: value for key, value in query.query_params.items() if key in scope_keys})
    client, config = provider._context(scope_query)
    scope = provider._params(scope_query, config, agent_filter=False)
    details = _read_candidate(provider, query, trace_id, scope, client)
    prices = get_space_model_prices(query.space) if details else None
    try:
        window = NativeTraceWindow(details, project_id=str(query.space.uuid), prices=prices, include_previews=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise TraceQueryServiceError("Invalid native Trace detail", 3035) from exc
    return window, {"complete": True, "totalItems": len(details), "from": scope["from"], "to": scope["to"],
                    "timeBoundary": "fromInclusiveToExclusive", "queryMode": "exact_trace"}
