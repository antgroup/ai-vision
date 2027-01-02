"""Complete bounded storage snapshots, merging clean summaries and dirty raw spans.

The storage service reads both halves in one repeatable-read transaction. An
old backend can decline the capability; a malformed success, authentication or
transport failure must never silently select another path.
"""
from __future__ import annotations

from apps.core.services.model_pricing import get_space_model_prices

from ..content import parse_content_filter
from ..memory_budget import admit_query
from ..native_query import (
    FIELDS,
    TRACE_FIELDS,
    NativeTraceWindow,
    _decode,
    requests_input_evidence,
)
from ..semantics.observations import timestamp_ns
from ..types import BaseTraceQuery, TraceQueryServiceError
from .read_model import PATH, _validate_summary, projection_context, valid_preview

CONTRACT = "native-trace-window-v1"
MAX_TRACES = 50000
METRICS_CONTRACT = 'native-trace-metrics-window-v1'


def metrics_need_content(params):
    if params.get('input_keyword') or (params.get('keyword') and params.get('searchType', params.get('search_type')) in {'input', 'output'}):
        return True
    filters = _decode(params.get('filters') or [])
    if isinstance(filters, dict):
        filters = [filters] if 'field' in filters else [{'field': key} for key in filters]
    return isinstance(filters, list) and any(isinstance(item, dict) and item.get('field') in {
        'attributes.gen_ai.input.messages', 'attributes.gen_ai.output.messages', 'ioPreview',
    } for item in filters)


def invalid(message):
    raise TraceQueryServiceError("Invalid complete Trace snapshot: " + message, 3035)


def matches_agent_scope(agent_uuid, identities):
    """Only a single known foreign Agent can prove exclusion from a scoped query."""
    if not agent_uuid:
        return True
    identity = None
    for value in identities:
        if not isinstance(value, str) or not value.strip() or (identity is not None and value != identity):
            invalid("missing or mixed Agent identity")
        identity = value
    if identity is None:
        invalid("missing Agent identity")
    return identity == agent_uuid


def needs_raw_observations(params):
    if (params.get("purpose") == "diagnosis_input" or params.get("entry_only")
            or requests_input_evidence(params) or parse_content_filter(params).active):
        return True
    order = params.get("orderBy", params.get("order_by", "start_time_unix_nano.desc"))
    if not isinstance(order, str) or order.removeprefix("-").removesuffix(".desc").removesuffix(".asc") not in FIELDS:
        return True
    fields = _decode(params.get("fields"))
    if isinstance(fields, str):
        fields = [item.strip() for item in fields.split(",")]
    if fields is not None and (not isinstance(fields, list) or any(not isinstance(field, str) or field not in FIELDS for field in fields)):
        return True
    filters = _decode(params.get("filters") or [])
    if isinstance(filters, dict):
        filters = [filters] if "field" in filters else [{"field": field} for field in filters]
    return not isinstance(filters, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("field"), str) or item["field"] not in TRACE_FIELDS
        for item in filters)


def query_snapshot_window(provider, query, *, raw=False, physical_user=None, include_metrics=False, _prices=None,
                          pricing_inventory=False, pricing_context=False, raw_spans_only=False):
    raw = raw or raw_spans_only or (include_metrics and metrics_need_content(query.query_params))
    compact = include_metrics and not raw
    client, config = provider._context(query)
    prices = get_space_model_prices(query.space) if _prices is None else _prices
    # SDK task user is a canonical predicate, not the physical authorization
    # subject of a business Space. Match the indexed adapters.
    scope_params = {key: value for key, value in provider._freeze_window_params(query).items() if key != "username"}
    params = provider._params(BaseTraceQuery(query.space, query.user, scope_params), config, agent_filter=False)
    wire = {key: value for key, value in params.items()
            if key in {"from", "to", "space_id", "user", "agent_product"}}
    # Only internal callers with an already verified subject may narrow the
    # physical scope. Public username remains a canonical SDK dimension.
    if physical_user is not None:
        wire["user"] = physical_user
    wire.update(agent_uuid=query.agent_uuid or "", projection_context=projection_context(prices), raw="true" if raw else "false")

    def read():
        return _read_snapshot(
            provider, query, client, wire, raw=raw, compact=compact,
            physical_user=physical_user, include_metrics=include_metrics, prices=prices,
            pricing_inventory=pricing_inventory, pricing_context=pricing_context,
            raw_spans_only=raw_spans_only,
        )
    if compact:
        from apps.core.services.trace_deletion import trace_deletion_visibility_required

        if trace_deletion_visibility_required():
            return read()
        from .snapshot_inflight import read_once, scope_key
        # Each HTTP consumer retains and processes the shared snapshot. Admit
        # followers too, even when only the owner performs a storage read.
        admit_query()
        key = scope_key(client, wire)
        if pricing_inventory or pricing_context:
            key = ('pricing-inventory', pricing_inventory, bool(pricing_context), key)
        return read_once(key, read)
    if raw_spans_only:
        admit_query()
    return read()


def _read_snapshot(provider, query, client, wire, *, raw, compact, physical_user, include_metrics, prices,
                   pricing_inventory=False, pricing_context=False, raw_spans_only=False):
    def raw_snapshot():
        return query_snapshot_window(provider, query, raw=True, physical_user=physical_user,
                                     include_metrics=include_metrics, _prices=prices,
                                     pricing_inventory=pricing_inventory, pricing_context=pricing_context,
                                     raw_spans_only=raw_spans_only)

    try:
        options = {}
        if pricing_inventory:
            options['pricing_inventory'] = pricing_inventory
        if pricing_context:
            options['pricing_context'] = True
        payload = client.get(PATH + ('/metrics-window' if compact else '/window'), params=wire, **options)
    except TraceQueryServiceError as exc:
        if exc.code == 3019:
            if compact:
                return raw_snapshot()
            return None
        raise
    if payload.get("supported") is False:
        if not isinstance(payload.get("reason"), str) or not payload["reason"]:
            invalid("unsupported response needs a reason")
        if compact:
            return raw_snapshot()
        return None
    if compact and pricing_inventory is True:
        from ..pricing_inventory import CONTRACT as PRICING_CONTRACT
        from ..pricing_inventory import (
            MIXED_CONTRACT,
            decode_pricing_inventory,
            read_mixed_pricing,
        )
        if payload.get('contract') == MIXED_CONTRACT:
            result = read_mixed_pricing(
                payload, wire, query, provider, prices, allow_pricing_context=bool(pricing_context),
            )
            if result is None:
                # A residual amount exceeds the exact-integer contract. Let the
                # original calculator see every individual call in one snapshot.
                return query_snapshot_window(provider, query, physical_user=physical_user,
                                             include_metrics=True, _prices=prices,
                                             pricing_inventory='observations', pricing_context=pricing_context)
            return None, {'pricingInventory': result}
        if payload.get('contract') == PRICING_CONTRACT:
            return None, {'pricingInventory': decode_pricing_inventory(
                payload, wire, allow_pricing_context=bool(pricing_context),
            )}
    meta, rows, details = payload.get("meta"), payload.get("rows"), payload.get("raw")
    if (payload.get("supported") is not True or payload.get("complete") is not True
            or payload.get("contract") != (METRICS_CONTRACT if compact else CONTRACT) or not isinstance(meta, dict)
            or not isinstance(rows, list) or not isinstance(details, list)):
        invalid("missing complete snapshot contract")
    if compact and meta.get('representation') != 'metrics-v1':
        invalid('missing metrics representation')
    for key in ("from", "to", "space_id", "user", "agent_product", "agent_uuid", "projection_context"):
        if key in {"from", "to"}:
            if type(meta.get(key)) is not int or meta[key] != wire.get(key):
                invalid("time window differs from request")
        elif (meta.get(key) or "") != (wire.get(key) or ""):
            invalid("authorized scope/context differs from request")
    if type(meta.get("raw")) is not bool or raw and (not meta["raw"] or rows):
        invalid("raw recovery used derived summaries")
    omitted = meta.get("omittedAgentTraceCount")
    if type(omitted) is not int or omitted < 0 or not query.agent_uuid and omitted:
        invalid("invalid omitted Agent count")
    counts = {"traceCount": len(rows) + len(details) + omitted,
              "projectedTraceCount": len(rows) + omitted, "rawTraceCount": len(details)}
    for key, value in counts.items():
        if type(meta.get(key)) is not int or meta[key] != value:
            invalid("inconsistent " + key)
    if counts["traceCount"] > MAX_TRACES:
        invalid("snapshot exceeds Trace limit")
    if (type(meta.get("spanCount")) is not int or meta["spanCount"] < 0
            or type(meta.get("rawSpanCount")) is not int or meta["rawSpanCount"] < 0):
        invalid("invalid Span count")
    has_pricing_context = "pricingContext" in meta or "contextSpanCount" in meta
    if not pricing_context:
        if has_pricing_context:
            invalid("unexpected pricing context metadata")
        expected_context_spans = None
    elif has_pricing_context:
        expected_context_spans = meta.get("contextSpanCount")
        if (meta.get("pricingContext") != "v1"
                or type(expected_context_spans) is not int
                or not 0 <= expected_context_spans <= 500000 - meta["spanCount"]):
            invalid("invalid pricing context metadata")
    else:
        expected_context_spans = None
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            invalid("summary is not an object")
        _validate_summary(row, include_content=not compact)
        if compact:
            from ..metrics_projection import ROW_FIELDS
            if set(row) - ROW_FIELDS - {'sourceRevision'}:
                invalid('unexpected full content in metrics representation')
        identifier = row.get("trace_id")
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            invalid("duplicate or missing Trace identity")
        seen.add(identifier)
        if (row.get("resource.attributes.aivision.space.id") != str(query.space.uuid)
                or query.agent_uuid and row.get("resource.attributes.aivision.agent.id") != query.agent_uuid
                or type(row.get("sourceRevision")) is not int or row["sourceRevision"] < 1):
            invalid("summary scope/revision mismatch")
        if (type(row.get("span_count")) is not int or row["span_count"] < 1
                or type(row.get("status_code")) is not int or row["status_code"] not in (0, 1, 2)):
            invalid("invalid summary counts or status")
        for field in ("input", "output", "total", "cacheReadInput", "cacheWriteInput", "reasoning"):
            value = row["usage"].get(field)
            if value is not None and (type(value) is not int or value < 0):
                invalid("invalid canonical Token usage")
        if row.get("total_tokens") != row["usage"].get("total"):
            invalid("inconsistent canonical Token total")
        if not compact and not valid_preview(row.get("ioPreview"), row.get("rootObservationId")):
            invalid("invalid summary preview")
        if any(not isinstance(row.get(key), list) or any(not isinstance(item, str) for item in row[key])
               for key in ("_traceTags", "_sceneValues")):
            invalid("missing canonical supplements")
        if not wire["from"] * 1000000 <= int(row["start_time_unix_nano"]) < wire["to"] * 1000000:
            invalid("summary outside selected window")
    selected, span_count, context_span_count = [], 0, 0
    from_ns, to_ns = wire["from"] * 1000000, wire["to"] * 1000000
    for detail in details:
        if not isinstance(detail, dict) or not isinstance(detail.get("spans"), list) or not detail["spans"]:
            invalid("incomplete raw Trace group")
        identifier, spans = detail.get("traceId"), detail["spans"]
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            invalid("duplicate raw Trace identity")
        seen.add(identifier)
        if has_pricing_context:
            if "contextSpans" not in detail or not isinstance(detail["contextSpans"], list):
                invalid("missing pricing context Spans")
            context_spans = detail["contextSpans"]
        else:
            if "contextSpans" in detail:
                invalid("unexpected pricing context Spans")
            context_spans = []
        span_ids = [span.get("span_id") for span in spans if isinstance(span, dict)]
        if (len(span_ids) != len(spans) or any(not isinstance(value, str) or not value for value in span_ids)
                or len(set(span_ids)) != len(spans)):
            invalid("duplicate or missing raw Span identity")
        if any(span.get("trace_id", identifier) != identifier for span in spans):
            invalid("Span belongs to another Trace")
        for span in spans:
            start = timestamp_ns(span.get("start_time_unix_nano"))
            if start is None or not from_ns <= start < to_ns:
                invalid("raw Span outside selected window")
            if has_pricing_context:
                if not isinstance(span.get("attributes"), dict):
                    invalid("invalid raw Span attributes")
                if not isinstance(span.get("parent_span_id"), str):
                    invalid("invalid raw Span parent identity")
        all_span_ids = set(span_ids)
        for span in context_spans:
            if not isinstance(span, dict):
                invalid("invalid pricing context Span")
            sid = span.get("span_id")
            if not isinstance(sid, str) or not sid or sid in all_span_ids:
                invalid("duplicate or missing pricing context Span identity")
            all_span_ids.add(sid)
            if span.get("trace_id") != identifier:
                invalid("pricing context Span belongs to another Trace")
            start = timestamp_ns(span.get("start_time_unix_nano"))
            if start is None or not 0 <= start < 2**64 or from_ns <= start < to_ns:
                invalid("pricing context Span inside selected window")
            end_raw = span.get("end_time_unix_nano")
            if end_raw not in (None, ""):
                end = timestamp_ns(end_raw)
                if end is None or not 0 <= end < 2**64:
                    invalid("invalid pricing context Span end timestamp")
            if not isinstance(span.get("attributes"), dict):
                invalid("invalid pricing context Span attributes")
            if not isinstance(span.get("resource_attributes"), dict):
                invalid("invalid pricing context Span resource attributes")
            if not isinstance(span.get("parent_span_id"), str):
                invalid("invalid pricing context Span parent identity")
        span_count += len(spans)
        context_span_count += len(context_spans)
        all_spans = [*spans, *context_spans]
        provider._verify_scope(query, all_spans, verify_agent=False)
        identities = (provider._span_resource(span).get("aivision.agent.id") for span in all_spans)
        if not matches_agent_scope(query.agent_uuid, identities):
            continue
        provider._verify_scope(query, all_spans)
        selected.append(detail)
    if span_count != meta["rawSpanCount"]:
        invalid("incomplete raw Span collection")
    if has_pricing_context and context_span_count != expected_context_spans:
        invalid("incomplete pricing context Span collection")
    known_span_count = span_count + sum(row["span_count"] for row in rows)
    if (meta["spanCount"] < known_span_count or not omitted and meta["spanCount"] != known_span_count):
        invalid("incomplete total Span collection")
    if raw_spans_only:
        result_meta = {
            "complete": True,
            "from": wire["from"],
            "to": wire["to"],
            "queryMode": "raw_snapshot",
            "queryContract": CONTRACT,
            "rawTraceCount": len(details),
            "timeBoundary": "fromInclusiveToExclusive",
        }
        if pricing_context:
            if has_pricing_context:
                result_meta["pricingContext"] = "v1"
                result_meta["unverifiedRawTraceIds"] = frozenset()
            else:
                result_meta["unverifiedRawTraceIds"] = frozenset(detail["traceId"] for detail in selected)
        return selected, result_meta
    fields = _decode(query.query_params.get('fields'))
    if isinstance(fields, str):
        fields = [key.strip() for key in fields.split(',')]
    content_fields = {'attributes.gen_ai.input.messages', 'attributes.gen_ai.output.messages',
                      'attributes.gen_ai.tool.call.arguments', 'attributes.gen_ai.tool.call.result'}
    if (not compact and not raw and any(row.get('_contentComplete') is False for row in rows)
            and (not fields or content_fields.intersection(fields) or metrics_need_content(query.query_params))):
        return raw_snapshot()
    if include_metrics and any(not isinstance(row.get('_metrics'), dict)
                               or row['_metrics'].get('version') != 'native-trace-metrics-v1' for row in rows):
        # Older summaries can still serve lists. Metrics require complete facts;
        # use one bounded raw snapshot while the managed projector upgrades them.
        return raw_snapshot()
    try:
        window = NativeTraceWindow.from_summary_rows(rows, include_previews=not compact, include_metrics=include_metrics)
        window.operation_previews = {row['trace_id']: row['_operation_previews'] for row in rows
                                     if '_operation_previews' in row}
        if include_metrics and any(not wire['from'] * 1000000 <= timestamp_ns(item['startTime']) < wire['to'] * 1000000
                                   for trace in window.traces for item in trace['observations']):
            invalid('metrics observation outside selected window')
        raw_window = NativeTraceWindow(selected, project_id=str(query.space.uuid),
                                       prices=prices, include_previews=True)
        context_observations = []
        if pricing_context and has_pricing_context:
            from ..semantics.observations import project_observation
            for detail in selected:
                trace_id = detail["traceId"]
                for span in detail["contextSpans"]:
                    context_observations.append(
                        project_observation(span, project_id=str(query.space.uuid), trace_id=trace_id, prices=())
                    )
    except (ValueError, TypeError, KeyError, OverflowError, OSError) as exc:
        invalid(str(exc))
    window.rows.extend(raw_window.rows)
    window.traces.extend(raw_window.traces)
    window.observation_values.extend(raw_window.observation_values)
    window.fields.update(raw_window.fields)
    generation = meta.get('maintenance_generation')
    if rows and type(generation) is int and 1 <= generation < 2**63:
        # One-RR metrics/list reads need no split-step fence. Later hydration
        # must bind this private proof to every independently read source.
        window.maintenance_generation = generation
    result_meta = {"complete": True, "totalItems": len(window.rows), "from": wire["from"], "to": wire["to"],
                   "queryMode": "raw_snapshot" if meta["raw"] else "hybrid_snapshot", "queryContract": METRICS_CONTRACT if compact else CONTRACT,
                   "projectedTraceCount": len(rows), "rawTraceCount": len(details),
                   "timeBoundary": "fromInclusiveToExclusive"}
    if pricing_context:
        if has_pricing_context:
            result_meta["pricingContext"] = "v1"
            result_meta["pricingContextObservations"] = tuple(context_observations)
            result_meta["unverifiedRawTraceIds"] = frozenset()
        else:
            result_meta["pricingContextObservations"] = ()
            result_meta["unverifiedRawTraceIds"] = frozenset(detail["traceId"] for detail in selected)
    return window, result_meta
