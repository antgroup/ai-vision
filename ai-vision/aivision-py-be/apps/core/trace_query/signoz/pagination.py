"""Versioned storage pagination, with canonical projection of this page only.

The storage endpoint selects whole traces (never a filtered subset of spans),
and computes the total and facets in the same database statement. Unsupported
queries retain the verified-window compatibility implementation.
"""

import json
import math

from apps.core.services.model_pricing import get_space_model_prices

from ..diagnosis_input import is_internal_output_trace
from ..memory_budget import request_byte_budget_exhausted
from ..native_query import (
    AGENT_TRACE_LIST_PURPOSE, ENVIRONMENT_SEMANTICS, SESSION_MEMBERS_PURPOSE, USER_IDENTITY_SEMANTICS, FIELDS,
    NativeTraceWindow, _decode, requests_input_evidence, selected_trace_ids, validate_params,
)
from ..semantics.observations import timestamp_ns
from ..types import TraceListQuery, TraceQueryServiceError

CONTRACT = "native-trace-page-v1"
MEMBER_BATCH_CONTRACT = "native-session-member-traces-v1"
MEMBER_BATCH_QUERY_MODE = "selected_trace_batches"
ORDER_FIELDS = {
    "trace_id", "start_time_unix_nano", "end_time_unix_nano",
    "duration_ms", "status_code", "span_count",
}
FILTER_FIELDS = ORDER_FIELDS | {
    "resource.attributes.ant.agent.env", "resource.attributes.ant.agent.scene",
    "resource.attributes.aivision.agent.id", "attributes.ant.username",
}
OP_ALIASES = {
    "eq": "=", "neq": "!=", "IN": "in", "NOT_IN": "not_in", "like": "LIKE",
    "is_null": "IS_NULL", "is_not_null": "IS_NOT_NULL",
}


def _invalid(message):
    raise TraceQueryServiceError(f"Invalid storage trace page: {message}", 3035)


def page_params(query):
    """Return a normalized supported request, or None for compatibility reads."""
    params = dict(query.query_params)
    validate_params(params)
    # Native predicates ignore falsey optional scalars. Drop them before the
    # GET mapper turns False/0 into strings or lets them shadow active aliases.
    for key in ("keyword", "input_keyword", "trace_id", "traceId",
                "session_id", "sessionId", "env", "scene", "username"):
        if not params.get(key):
            params.pop(key, None)
    if params.get("purpose") == "diagnosis_input" or params.get("input_keyword"):
        return None
    if params.get("username"):
        # Existing storage username predicates read the collector subject,
        # whereas this shortcut now follows the canonical SDK trace userId.
        # Use the explicit complete-window scan (maximum 10000 traces) until
        # the storage endpoint implements this public identity contract.
        return None
    if params.get("session_id") or params.get("sessionId"):
        return None
    if params.get("trace_id") and params.get("traceId") and params["trace_id"] != params["traceId"]:
        # Native treats both aliases as independent AND predicates; the legacy
        # transport parameter mapper can only forward one of them.
        return None
    if params.get("searchType", params.get("search_type", "traceId")) != "traceId":
        return None
    order = params.get("orderBy", params.get("order_by", "start_time_unix_nano.desc"))
    if not isinstance(order, str):
        raise TraceQueryServiceError("orderBy must be a string", 3027)
    field = order.removeprefix("-").removesuffix(".desc").removesuffix(".asc")
    if field not in ORDER_FIELDS:
        return None
    fields = _decode(params.get("fields"))
    if isinstance(fields, str):
        fields = [field.strip() for field in fields.split(",")]
    # Dynamic fields are discovered from a full window by the legacy contract.
    # A field absent on this page cannot prove it is absent in the whole window.
    if isinstance(fields, list) and any(not isinstance(f, str) or f not in FIELDS for f in fields):
        return None
    filters = _decode(params.get("filters") or [])
    if isinstance(filters, dict):
        filters = [filters] if "field" in filters else [
            {"field": field, "op": "=", "value": value} for field, value in filters.items()
        ]
    if not isinstance(filters, list) or not all(isinstance(item, dict) for item in filters):
        raise TraceQueryServiceError("filters must be an array of objects", 3027)
    if any(not isinstance(item.get("field"), str) or item["field"] not in FILTER_FIELDS for item in filters):
        return None
    validator = NativeTraceWindow([], project_id=str(query.space.uuid))
    # Reuse public validation, including strict page sizes, operator types and
    # nanosecond integers, before making a storage request.
    validator.list(params)
    # This storage contract derives status from every span, while public Trace
    # status follows only the canonical root. A page cannot prove which matches
    # were omitted or establish global root-status order. Keep those requests
    # on the verified window until storage provides canonical status semantics.
    # Projecting status from complete page spans remains safe.
    if field == "status_code" or any(item["field"] == "status_code" for item in filters):
        return None
    normalized = []
    for item in filters:
        op = item.get("op", item.get("operator", "="))
        op = OP_ALIASES.get(op, op)
        value = item.get("value")
        if op in {"in", "not_in"}:
            value = [validator._value(item["field"], v) for v in value]
        elif op not in {"IS_NULL", "IS_NOT_NULL"}:
            value = validator._value(item["field"], value)
        if (FIELDS[item["field"]] in {"integer", "nanoseconds"}
                and op not in {"IS_NULL", "IS_NOT_NULL"}):
            operands = value if op in {"in", "not_in"} else [value]
            if any(v is not None and not -(2 ** 63) <= v < 2 ** 63 for v in operands):
                # The canonical query accepts wider integers than SigNoz's
                # int64 parser. Preserve that behavior via the complete window.
                return None
        normalized.append({"field": item["field"], "op": op, "value": value})
    params.update(page=int(params.get("page", 1)), limit=int(params.get("limit", 50)),
                  orderBy=order, filters=normalized)
    tags = _decode(params.get("tags", params.get("tag", [])))
    params["tags"] = [tags] if isinstance(tags, str) else tags or []
    return params


def _validate_page_payload(
    provider, query, params, storage_params, payload, *, complete_window=False, prices=None,
):
    if payload.get("supported") is False:
        reason = payload.get("reason")
        if not isinstance(reason, str) or not reason:
            _invalid("unsupported response lacks a reason")
        if (storage_params.get("purpose") == AGENT_TRACE_LIST_PURPOSE
                and reason == "unsupported trace page parameter: purpose"):
            from .query_control import AgentTraceListScopeUnsupported
            raise AgentTraceListScopeUnsupported
        return None

    meta, details, facets = payload.get("meta"), payload.get("data"), payload.get("facets")
    if not isinstance(meta, dict) or meta.get("contract") != CONTRACT or meta.get("complete") is not True:
        _invalid("missing version or completeness proof")
    agent_trace_list = storage_params.get("purpose") == AGENT_TRACE_LIST_PURPOSE
    if agent_trace_list and meta.get("purpose") != AGENT_TRACE_LIST_PURPOSE:
        _invalid("missing Agent Trace list purpose")
    for key in ("page", "limit", "totalItems", "totalPages"):
        if type(meta.get(key)) is not int:
            _invalid(f"{key} must be an integer")
    page, limit, total = meta["page"], meta["limit"], meta["totalItems"]
    if page != params["page"] or limit != params["limit"] or total < 0:
        _invalid("pagination does not match the request")
    if meta["totalPages"] != math.ceil(total / limit):
        _invalid("inconsistent totalPages")
    for key in ("from", "to", "space_id", "agent_product", "user", "agent_uuid"):
        expected = storage_params.get(key)
        actual = meta.get(key)
        if key in {"from", "to"}:
            if type(actual) is not int or actual != expected:
                _invalid(f"{key} does not match the frozen window")
        elif (actual or "") != (expected or ""):
            _invalid(f"{key} does not match the authorized scope")
    expected_rows = max(0, min(limit, total - (page - 1) * limit))
    if not isinstance(details, list) or len(details) != expected_rows:
        _invalid("incomplete page")
    if complete_window and (page != 1 or len(details) != total):
        if page == 1 and limit == 1 and 1 < total <= 200:
            # Concurrent writes can change the total. The second page must
            # independently prove completeness using its own frozen snapshot.
            full = TraceListQuery(query.space, query.user, {**query.query_params, "page": 1, "limit": 200})
            return ("retry_complete", full)
        return None
    ids = []
    for detail in details:
        if not isinstance(detail, dict):
            _invalid("trace must be an object")
        trace_id, spans, count = detail.get("traceId"), detail.get("spans"), detail.get("spanCount")
        if not isinstance(trace_id, str) or not trace_id or trace_id in ids:
            _invalid("duplicate or missing trace ID")
        if type(count) is not int or count < 1 or not isinstance(spans, list) or len(spans) != count:
            _invalid("incomplete trace spans")
        span_ids = [span.get("span_id") for span in spans if isinstance(span, dict)]
        if (len(span_ids) != count or any(not isinstance(sid, str) or not sid for sid in span_ids)
                or len(set(span_ids)) != count):
            _invalid("duplicate or missing span ID")
        provider._verify_scope(query, spans)
        if agent_trace_list and is_internal_output_trace(spans):
            _invalid("Agent Trace list contains internal diagnosis output")
        if complete_window:
            for span in spans:
                stamp = timestamp_ns(span.get("start_time_unix_nano"))
                if (span.get("trace_id", trace_id) != trace_id or stamp is None
                        or not meta["from"] * 1000000 <= stamp < meta["to"] * 1000000):
                    _invalid("span belongs to a different Trace or time window")
        ids.append(trace_id)
    if not isinstance(facets, dict) or set(facets) != {"env", "scene", "username", "tags"}:
        _invalid("missing complete-window facets")
    for dimension, values in facets.items():
        if not isinstance(values, list):
            _invalid(f"{dimension} facets must be an array")
        seen = set()
        for item in values:
            if (not isinstance(item, dict) or not isinstance(item.get("value"), str)
                    or type(item.get("count")) is not int or not 0 < item["count"] <= total
                    or item["value"] in seen):
                _invalid(f"invalid {dimension} facet")
            seen.add(item["value"])
        facets[dimension] = sorted(values, key=lambda item: item["value"])
    environment_facets_complete = meta.get("environmentSemantics") == ENVIRONMENT_SEMANTICS
    user_identity_facets_complete = meta.get("userIdentitySemantics") == USER_IDENTITY_SEMANTICS
    legacy_environment_filter = bool(params.get("env")) and not environment_facets_complete
    if not environment_facets_complete:
        # Preserve ordinary storage pagination, including windows above the
        # compatibility scan limit. The caller can request canonical facets
        # independently; raw any-span counts must not masquerade as root counts.
        facets = {key: values for key, values in facets.items() if key != "env"}
    if not user_identity_facets_complete:
        # Raw collector/employee subjects are not public SDK user candidates.
        # Keep ordinary storage pagination; callers can request canonical
        # identity facets independently through the bounded complete window.
        facets = {key: values for key, values in facets.items() if key != "username"}
    try:
        window = NativeTraceWindow(
            details, project_id=str(query.space.uuid),
            prices=get_space_model_prices(query.space) if prices is None else prices,
            include_previews=True,
        )
        # Project all records in the received page. Reapplying the public
        # predicate/order is an independent check, never a second global page.
        local = {**params, "page": 1, "limit": 200}
        check_params = {**local, "fields": ["trace_id"]}
        if legacy_environment_filter:
            # Validate the legacy page against its declared raw predicate before
            # falling back; malformed successful responses must still fail.
            check_params.update(env=None, filters=[*params["filters"], {
                "field": "resource.attributes.ant.agent.env", "op": "=", "value": params["env"],
            }])
        checked = window.list(check_params)
        if [row["trace_id"] for row in checked["data"]] != ids:
            _invalid("storage filtering or ordering differs from native semantics")
        if legacy_environment_filter:
            # A legacy resource predicate can omit canonical matches entirely.
            # Even an empty, valid page cannot establish the canonical answer.
            return None
        return window, meta, facets, environment_facets_complete, user_identity_facets_complete
    except ValueError as exc:
        _invalid(str(exc))


def _build_page_result(
    query, result, *, page, limit, total, total_pages, from_ms, to_ms, facets,
    environment_facets_complete, user_identity_facets_complete,
    query_mode="storage", query_contract=CONTRACT, single_snapshot=None,
):
    result["meta"] = {
        "page": page, "limit": limit, "totalItems": total, "totalPages": total_pages,
        "complete": True, "from": from_ms, "to": to_ms,
        "timeBoundary": "fromInclusiveToExclusive", "filters": query.get_param("filters", []),
        "agent_uuid": query.agent_uuid, "agent_product": query.agent_product,
        "queryMode": query_mode, "queryContract": query_contract,
        **({"singleSnapshot": single_snapshot} if single_snapshot is not None else {}),
        **({"ioPreviewComplete": True} if result["meta"].get("ioPreviewComplete") else {}),
        "environmentFacetsComplete": environment_facets_complete,
        **({"environmentSemantics": ENVIRONMENT_SEMANTICS} if environment_facets_complete else {}),
        "userIdentityFacetsComplete": user_identity_facets_complete,
        **({"userIdentitySemantics": USER_IDENTITY_SEMANTICS} if user_identity_facets_complete else {}),
    }
    result["facets"] = facets
    return result


def _recover_single_source_page(
    provider, client, query, storage_params, trace_id, prices, original_exc,
):
    """Recover a single oversized trace via bounded source-page fragments."""
    from .source_pages import read_source_pages

    source = read_source_pages(client, space_id=str(query.space.uuid), trace_id=trace_id)
    if source.get("supported") is False:
        raise original_exc
    if source.get("supported") is not True or source.get("contract") != "native-trace-source-v1":
        _invalid("invalid paged trace source contract")
    spans = source.get("spans")
    if not isinstance(spans, list) or not spans or len(spans) != source.get("span_count"):
        _invalid("incomplete paged trace source spans")
    provider._verify_scope(query, spans, verify_agent=False)
    for key, field in (("user", "source_user_id"), ("agent_product", "source_agent_product")):
        expected = storage_params.get(key)
        if expected and source.get(field) != expected:
            return None
    from_ns = storage_params["from"] * 1_000_000
    to_ns = storage_params["to"] * 1_000_000
    starts = [timestamp_ns(span.get("start_time_unix_nano")) for span in spans]
    if any(at is None for at in starts):
        _invalid("missing paged trace source span timestamp")
    in_window_spans = [span for span, at in zip(spans, starts) if from_ns <= at < to_ns]
    if not in_window_spans:
        return None
    if query.agent_uuid:
        identities = {
            str(provider._span_resource(span).get("aivision.agent.id") or "")
            for span in in_window_spans
        }
        if len(identities) != 1 or "" in identities:
            _invalid("missing or mixed Agent identity")
        if identities != {query.agent_uuid}:
            return None
    try:
        return NativeTraceWindow(
            [{"traceId": trace_id, "spans": in_window_spans}],
            project_id=str(query.space.uuid),
            prices=prices,
            include_previews=True,
        )
    except ValueError as exc:
        _invalid(str(exc))


def _recover_selected_trace_page(
    provider, client, query, params, storage_params, target_ids, *, original_exc=None,
):
    """Recover a trace_id-bounded query by splitting chunks instead of full-window reads."""
    prices = get_space_model_prices(query.space)
    combined = NativeTraceWindow([], project_id=str(query.space.uuid), prices=prices, include_previews=True)
    seen_ids = set()
    env_complete = True
    user_complete = True
    other_filters = [
        item for item in params["filters"]
        if not (item["field"] == "trace_id" and item["op"] in {"=", "in"})
    ]

    keep_observations = requests_input_evidence(params)

    def merge_window(window, *, env_ok, user_ok):
        nonlocal env_complete, user_complete
        env_complete = env_complete and env_ok
        user_complete = user_complete and user_ok
        combined.fields.update(window.fields)
        for row, trace, obs_vals in zip(window.rows, window.traces, window.observation_values):
            tid = row["trace_id"]
            if tid not in seen_ids:
                seen_ids.add(tid)
                combined.rows.append(row)
                combined.traces.append(
                    trace if keep_observations else {"id": trace["id"], "tags": trace["tags"]}
                )
                combined.observation_values.append(obs_vals)

    def fetch_chunk(chunk):
        if len(chunk) > 200:
            for offset in range(0, len(chunk), 200):
                if not fetch_chunk(chunk[offset:offset + 200]):
                    return False
            return True

        if request_byte_budget_exhausted():
            raise TraceQueryServiceError(
                "Trace request exceeds the byte budget; narrow the time range or page size",
                3036,
            )
        sub_filters = [*other_filters, {"field": "trace_id", "op": "in", "value": chunk}]
        sub_params = {
            key: value for key, value in params.items() if key not in {"trace_id", "traceId"}
        }
        sub_params.update(filters=sub_filters, page=1, limit=len(chunk))
        sub_storage = {
            key: value for key, value in storage_params.items() if key != "trace_id"
        }
        sub_storage.update(
            page=1,
            limit=len(chunk),
            filters=json.dumps(sub_filters, ensure_ascii=False, separators=(",", ":")),
        )
        try:
            payload = client.get("/api/v1/ai-vision/traces/page", params=sub_storage)
        except TraceQueryServiceError as exc:
            if exc.code == 3019:
                return False
            if exc.code == 3036 and not request_byte_budget_exhausted():
                if len(chunk) > 1:
                    mid = len(chunk) // 2
                    return fetch_chunk(chunk[:mid]) and fetch_chunk(chunk[mid:])
                window = _recover_single_source_page(
                    provider, client, query, storage_params, chunk[0], prices, exc,
                )
                if window is not None:
                    merge_window(window, env_ok=True, user_ok=True)
                return True
            raise

        validated = _validate_page_payload(
            provider, query, sub_params, sub_storage, payload, prices=prices,
        )
        if validated is None:
            return False
        chunk_window, _, _, chunk_env_ok, chunk_user_ok = validated
        merge_window(chunk_window, env_ok=chunk_env_ok, user_ok=chunk_user_ok)
        return True

    if target_ids:
        if original_exc is None:
            if not fetch_chunk(target_ids):
                return None
        elif len(target_ids) == 1:
            window = _recover_single_source_page(
                provider, client, query, storage_params, target_ids[0], prices, original_exc,
            )
            if window is not None:
                merge_window(window, env_ok=True, user_ok=True)
        else:
            mid = len(target_ids) // 2
            if not (fetch_chunk(target_ids[:mid]) and fetch_chunk(target_ids[mid:])):
                return None

    result = combined.list(params)
    facets = combined.facets(params)
    if not env_complete:
        facets = {key: values for key, values in facets.items() if key != "env"}
    if not user_complete:
        facets = {key: values for key, values in facets.items() if key != "username"}
    return _build_page_result(
        query, result,
        page=result["meta"]["page"],
        limit=result["meta"]["limit"],
        total=result["meta"]["totalItems"],
        total_pages=result["meta"]["totalPages"],
        from_ms=storage_params["from"],
        to_ms=storage_params["to"],
        facets=facets,
        environment_facets_complete=env_complete,
        user_identity_facets_complete=user_complete,
        query_mode=MEMBER_BATCH_QUERY_MODE,
        query_contract=MEMBER_BATCH_CONTRACT,
        single_snapshot=False,
    )


def query_trace_page(provider, query, *, complete_window=False):
    params = page_params(query)
    if params is None:
        return None
    params = provider._freeze_window_params(TraceListQuery(query.space, query.user, params))
    frozen = TraceListQuery(query.space, query.user, params)
    client, config = provider._context(frozen)
    # A business-space username is a trace predicate, not an authorization
    # restriction on physical spans. Legacy _params maps it to storage user;
    # keep those two roles separate on this endpoint.
    scope_params = {key: value for key, value in params.items() if key != "username"}
    storage_params = provider._params(
        TraceListQuery(query.space, query.user, scope_params), config, agent_filter=False,
    )
    if params.get("username"):
        storage_params["username"] = params["username"]
    storage_params.pop("fields", None)
    if params.get("purpose") == AGENT_TRACE_LIST_PURPOSE:
        storage_params["purpose"] = AGENT_TRACE_LIST_PURPOSE
    if query.agent_uuid:
        storage_params["agent_uuid"] = query.agent_uuid
    session_members = not complete_window and params.get("purpose") == SESSION_MEMBERS_PURPOSE
    target_ids = selected_trace_ids(params) if session_members else None
    has_oversized_trace_in = session_members and any(
        item["field"] == "trace_id" and item["op"] == "in" and len(item["value"]) > 200
        for item in params["filters"]
    )
    if target_ids is not None and (len(target_ids) > 200 or has_oversized_trace_in):
        return _recover_selected_trace_page(
            provider, client, query, params, storage_params, target_ids,
        )
    try:
        payload = client.get("/api/v1/ai-vision/traces/page", params=storage_params)
    except TraceQueryServiceError as exc:
        if exc.code == 3019:
            # Older SigNoz versions do not expose this endpoint. Do not treat
            # transport failures or malformed successful responses as fallback.
            return None
        if exc.code == 3036 and not request_byte_budget_exhausted() and target_ids is not None:
            return _recover_selected_trace_page(
                provider, client, query, params, storage_params, target_ids, original_exc=exc,
            )
        raise

    validated = _validate_page_payload(
        provider, query, params, storage_params, payload, complete_window=complete_window,
    )
    if validated is None:
        return None
    if isinstance(validated, tuple) and validated[0] == "retry_complete":
        return query_trace_page(provider, validated[1], complete_window=True)
    window, meta, facets, environment_facets_complete, user_identity_facets_complete = validated
    if complete_window:
        return window, meta
    result = window.list({**params, "page": 1, "limit": 200})
    return _build_page_result(
        query, result,
        page=meta["page"],
        limit=meta["limit"],
        total=meta["totalItems"],
        total_pages=meta["totalPages"],
        from_ms=meta["from"],
        to_ms=meta["to"],
        facets=facets,
        environment_facets_complete=environment_facets_complete,
        user_identity_facets_complete=user_identity_facets_complete,
    )
