"""Project a bounded, single-snapshot Span stream into an ordinary Trace page."""

from collections import defaultdict
from contextlib import closing

from apps.core.services.model_pricing import get_space_model_prices

from ..native_query import (
    ENVIRONMENT_SEMANTICS, USER_IDENTITY_SEMANTICS, FIELDS,
    NativeTraceWindow, _decode, requests_input_evidence,
)
from ..semantics.usage import indexed_model_prices
from .session_recovery import _verified_traces, invalid

CONTRACT = "native-trace-recovery-v1"


def supports_recovery(params):
    # Diagnosis/evidence and Session member reads retain their own contracts.
    if params.get("purpose") or requests_input_evidence(params) or params.get("entry_only"):
        return False
    order = params.get("orderBy", params.get("order_by", "start_time_unix_nano.desc"))
    if not isinstance(order, str) or order.removeprefix("-").removesuffix(".asc").removesuffix(".desc") not in FIELDS:
        return False
    filters = _decode(params.get("filters") or [])
    if isinstance(filters, dict):
        filters = [filters] if "field" in filters else [{"field": key} for key in filters]
    return isinstance(filters, list) and all(isinstance(item, dict) and item.get("field") in FIELDS for item in filters)


def trace_frames(frames):
    """Regroup contiguous Span records without requiring one huge JSON record.

    The consumer validates every group and the final scope/count proof. No page
    is returned until that proof is received and the stream ends normally.
    """
    identifier, spans = None, []
    for frame in frames:
        if frame.get("kind") != "span":
            if frame.get("kind") not in {"complete", "error"}:
                invalid("unexpected Span stream record")
            if identifier is not None:
                yield {"kind": "trace", "traceId": identifier, "spans": spans}
                identifier, spans = None, []
            yield frame
            continue
        current = frame.get("traceId")
        if not isinstance(current, str) or not current:
            invalid("missing Trace identity")
        if identifier is not None and current != identifier:
            if current <= identifier:
                invalid("unordered Trace identity")
            yield {"kind": "trace", "traceId": identifier, "spans": spans}
            spans = []
        identifier = current
        spans.append(frame.get("span"))
        if len(spans) > 100000:
            invalid("Trace exceeds Span limit")
    if identifier is not None:
        # Delivering this group is safe: _verified_traces still rejects the
        # missing footer before the caller can publish a successful page.
        yield {"kind": "trace", "traceId": identifier, "spans": spans}


def recover_list(provider, query):
    prices = indexed_model_prices(get_space_model_prices(query.space))
    combined = NativeTraceWindow([], project_id=str(query.space.uuid), prices=prices, include_previews=True)
    facets = {key: defaultdict(int) for key in ("env", "scene", "username", "tags")}
    with closing(_verified_traces(provider, query, span_frames=True)) as stream:
        for detail in stream:
            try:
                window = NativeTraceWindow((detail,), project_id=str(query.space.uuid), prices=prices, include_previews=True)
            except (ValueError, TypeError, KeyError):
                invalid("malformed Trace")
            # Evaluate full-content and any-observation predicates before
            # releasing this Trace's raw observations. Only rows survive.
            for name, values in window.facets(query.query_params).items():
                for value in values:
                    facets[name][value["value"]] += value["count"]
            for key, kind in window.fields.items():
                combined.fields.setdefault(key, kind)
            if window._filtered(query.query_params):
                combined.rows.extend(window.rows)
                combined.traces.append({"tags": window.traces[0]["tags"]})
                combined.observation_values.append({})
    page_params = {key: value for key, value in query.query_params.items()
                   if key in {"fields", "orderBy", "order_by", "page", "limit", "include_cost"}}
    result = combined.list(page_params)
    result["facets"] = {name: [{"value": value, "count": count} for value, count in sorted(values.items())]
                        for name, values in facets.items()}
    result["meta"].update(
        complete=True, queryMode="streamed_trace_recovery", queryContract=CONTRACT, singleSnapshot=True,
        timeBoundary="fromInclusiveToExclusive",
        **{"from": query.get_param("from", query.get_param("fromTimestamp")),
           "to": query.get_param("to", query.get_param("toTimestamp"))},
        filters=query.get_param("filters", []), agent_uuid=query.agent_uuid, agent_product=query.agent_product,
    )
    result["meta"].update(environmentFacetsComplete=True, environmentSemantics=ENVIRONMENT_SEMANTICS,
                          userIdentityFacetsComplete=True, userIdentitySemantics=USER_IDENTITY_SEMANTICS)
    return result
