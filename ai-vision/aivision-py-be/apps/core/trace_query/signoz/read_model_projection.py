"""Bounded canonical projector for the versioned SigNoz Trace read model."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from contextvars import ContextVar, copy_context
import json
import threading
import time
from heapq import nlargest
from types import SimpleNamespace

from ..native_query import NativeTraceWindow, FIELDS
from ..native_projection import _display_preview
from ..metrics_projection import VERSION as METRICS_VERSION, project_metrics
from ..pricing_inventory import CONTRACT as PRICING_CONTRACT, project_pricing_groups
from ..statistics_projection import VERSION as STATISTICS_VERSION, project_statistics, decline_statistics
from ..semantics.observations import timestamp_ns
from ..semantics.usage import ambiguous_call_ids
from ..types import TraceDetailQuery, TraceQueryServiceError
from ..memory_budget import query_memory_scope, positive_setting
from .read_model import MODEL_FIELD, PATH, SEMANTICS_VERSION, projection_context


class ProjectionDeferred(Exception):
    """An unprojectable source remains dirty and forces the verified fallback."""


# Moving the pricing list into the existing nonempty statistics object adds
# exactly this marker to the default JSON encoding of the stored document.
_PRICING_MARKER_BYTES = len(', "_pricingInventoryV1": true')

# Keep room for the encoder's text and bytes copies. A single large projection
# can still use the full 16 MiB transport limit enforced by _publish_chunk.
_PUBLISH_TARGET_BYTES = 8 << 20


def _storage_projection(payload):
    row = payload.get('row', {})
    groups = row.get('_pricingInventoryV1')
    if not isinstance(groups, list):
        return payload
    # The public statistics receipt covers the original canonical facts.
    # Only the storage envelope shares their existing private JSON subtree.
    stored_row = {**row, '_pricingInventoryV1': True,
                  '_statistics': {**row['_statistics'], '_pricingInventoryV1': groups}}
    return {**payload, 'row': stored_row}


def _payload_size(payload):
    # Default ensure_ascii=True makes characters equal UTF-8 transport bytes.
    # Do not allocate a second whole-document bytes copy just to measure it.
    return len(json.dumps(payload, allow_nan=False))


def _oversized_attribute(value):
    # A JSON string needs at least its character count plus two quotes.
    # Avoid serializing giant IO and allocating its UTF-8 and lower-case copies
    # when the projection will discard that value anyway.
    if isinstance(value, str) and len(value) + 2 > 1 << 20:
        return True
    return len(json.dumps(value, ensure_ascii=False).encode()) > 1 << 20


def build_projection(snapshot, *, space_id, prices, include_topics=False):
    if (snapshot.get("supported") is not True or snapshot.get("contract") != "native-trace-source-v1"
            or snapshot.get("complete") is not True):
        raise ProjectionDeferred(snapshot.get("reason", "incomplete_snapshot"))
    trace_id, revision, spans = snapshot.get("trace_id"), snapshot.get("source_revision"), snapshot.get("spans")
    generation = snapshot.get("maintenance_generation")
    if type(generation) is not int or not 1 <= generation < 2**63:
        raise TraceQueryServiceError("Invalid projection maintenance generation", 3035)
    if (not isinstance(trace_id, str) or not trace_id or type(revision) is not int or revision < 1
            or not isinstance(spans, list) or not spans
            or type(snapshot.get("span_count")) is not int or snapshot["span_count"] != len(spans)):
        raise TraceQueryServiceError("Invalid projection source snapshot", 3035)
    ids = [span.get("span_id") for span in spans if isinstance(span, dict)]
    if len(ids) != len(spans) or any(not isinstance(sid, str) or not sid for sid in ids) or len(set(ids)) != len(ids):
        raise TraceQueryServiceError("Incomplete or duplicate projection source spans", 3035)
    from .provider import SignozTraceProvider
    resources = [SignozTraceProvider._span_resource(span) for span in spans]
    agents = {value.get("aivision.agent.id") for value in resources}
    if len(agents) != 1 or not all(isinstance(value, str) and value for value in agents):
        raise ProjectionDeferred("missing_or_mixed_agent_identity")
    agent_uuid = next(iter(agents))
    query = TraceDetailQuery(SimpleNamespace(uuid=space_id), None, {"agent_uuid": agent_uuid}, trace_id)
    try:
        SignozTraceProvider._verify_scope(query, spans)
    except TraceQueryServiceError as exc:
        # Valid stored telemetry can have missing/contradictory resource IDs.
        # Leave that source dirty (so reads fall back), but continue the batch.
        # Transport/authentication and malformed snapshot errors are outside
        # this narrow local validation block and still stop the worker.
        if exc.code not in (3019, 3035):
            raise
        raise ProjectionDeferred("invalid_resource_scope") from exc
    if snapshot.get("scope_valid") is not True:
        raise ProjectionDeferred("mixed_physical_scope")
    user_id, product = snapshot.get("source_user_id"), snapshot.get("source_agent_product")
    if not isinstance(user_id, str) or not user_id or not isinstance(product, str) or not product:
        raise ProjectionDeferred("missing_physical_scope")
    window = NativeTraceWindow([{"traceId": trace_id, "spans": spans}], project_id=space_id,
                               prices=prices, include_previews=True)
    trace, row = window.traces[0], dict(window.rows[0])
    tags = trace["tags"]
    scenes = sorted({str(value) for value in window.observation_values[0].get("resource.attributes.ant.agent.scene", [])
                     if value not in (None, "")})
    previews = {}
    # Every global latest-200 page can contain only the latest 200 operations
    # from any one complete Trace. Keep all numeric facts, but bound the
    # optional preview map independently of the Trace's total operation count.
    recent = nlargest(200, (item for item in trace['observations']
                           if item['type'] in {'GENERATION', 'EMBEDDING', 'TOOL'}),
                      key=lambda item: (timestamp_ns(item['startTime']) or 0, item['id']))
    for observation in recent:
        # An unrepresentable child name must not strand metadata projection.
        # Selecting such an operation explicitly retains the verified fallback.
        if len(observation['name']) > 512:
            continue
        values = {key: _display_preview(observation[key]) for key in ('input', 'output')}
        status = str(observation['otelStatus'].get('code', '0')).upper()
        previews[observation['id']] = {
            'name': observation['name'], 'latency': observation['latency'],
            'status': 2 if status in {'2', 'ERROR', 'STATUS_CODE_ERROR'} else 1 if status in {'1', 'OK', 'STATUS_CODE_OK'} else 0,
            **{key: value[0] for key, value in values.items()},
            **{key + '_truncated': value[1] for key, value in values.items()},
        }
    coverage = trace['usage']['costCoverage']
    ambiguous = set() if coverage['additive'] else ambiguous_call_ids(trace['observations'])
    row.update(_traceTags=tags, _sceneValues=scenes, _metrics=project_metrics(trace),
               _statistics=project_statistics(trace, ambiguous=ambiguous), _operation_previews=previews)
    # Large root messages must not prevent complete numeric/metadata indexes.
    # Original source remains lossless; content predicates/full-content callers
    # explicitly decline this document rather than search a truncated prefix.
    content_fields = ('attributes.gen_ai.input.messages', 'attributes.gen_ai.output.messages')
    oversized_attributes = {key for key in row if key.startswith(('attributes.', 'resource.attributes.'))
                            and _oversized_attribute(row[key])}
    # A publicly selectable metadata field cannot become a successful null.
    # Keep the existing explicit fallback for metadata outside index bounds.
    io_aliases = set(content_fields) | {'attributes.gen_ai.tool.call.arguments', 'attributes.gen_ai.tool.call.result'}
    if oversized_attributes.intersection(set(FIELDS) - io_aliases):
        raise ProjectionDeferred('metadata_value_outside_v1_bounds')
    if oversized_attributes or sum(len(str(row.get(key) or '').encode('utf-8')) for key in content_fields) > 2 << 20:
        row['_contentComplete'] = False
        for key in list(row):
            if key in content_fields or key in oversized_attributes:
                row[key] = None
    # Match NativeTraceWindow's existing literal, lower-normalized search bytes.
    text = lambda key: str(row.get(key) or "").lower()
    payload = {"space_id": str(space_id), "trace_id": trace_id, "source_revision": revision,
            "maintenance_generation": generation,
            "semantics_version": SEMANTICS_VERSION, "projection_context": projection_context(prices),
            "agent_uuid": agent_uuid, "agent_product": product, "user_id": user_id,
            "period": int(row["start_time_unix_nano"]) // 1000000,
            "duration": row["duration_ms"], "status": row["status_code"], "node_count": row["span_count"],
            "environment": row["environment"], "scene": row.get("resource.attributes.ant.agent.scene") or "",
            "scene_values": scenes, "username": row["userId"], "session_id": row["session_id"] or "",
            "name": row["name"] or "", "model": row.get("attributes.gen_ai.request.model") or "",
            "search_text": str(trace_id).lower(), "input_text": text("attributes.gen_ai.input.messages"),
            "output_text": text("attributes.gen_ai.output.messages"), "tags": tags, "row": row,
            "preview": row["ioPreview"]}
    # Sources outside this v1 index contract remain queryable via the legacy
    # path. Do not let one long SDK user/name or oversized document abort a
    # continuous worker before later, representable Traces are processed.
    for field in ("agent_uuid", "agent_product", "user_id", "environment", "scene", "username", "session_id", "model"):
        value = payload[field]
        if value is not None and (not isinstance(value, str) or len(value.encode("utf-8")) > 255):
            raise ProjectionDeferred("dimension_outside_v1_bounds")
    if not isinstance(payload["name"], str) or len(payload["name"].encode("utf-8")) > 512:
        raise ProjectionDeferred("name_outside_v1_bounds")
    for values in (tags, scenes):
        if len(values) > 1000 or any(not isinstance(value, str) or len(value.encode("utf-8")) > 1024 for value in values):
            raise ProjectionDeferred("dimension_values_outside_v1_bounds")
    try:
        # requests' JSON transport uses ASCII escaping and rejects NaN too.
        base_size = _payload_size(payload)
        if base_size > 16 * 1024 * 1024 - 4096:
            # Optional AP facts must not remove a previously representable
            # Trace/Session projection, nor leave missing facts enrolled forever.
            facts = row.pop('_statistics')
            if _payload_size(payload) > 16 * 1024 * 1024 - 4096:
                raise ProjectionDeferred("document_outside_v1_bounds")
            declined = decline_statistics(facts)
            if _payload_size(declined) > 1024:
                raise ProjectionDeferred("statistics_decline_outside_bounds")
            row['_statistics'] = declined
            # Reserve at least 2 KiB for batch framing. The bounded decline can
            # use part of the original 4 KiB reserve, preserving base documents
            # that were already exactly at their previous ordinary soft limit.
            base_size = _payload_size(payload)
            if base_size > 16 * 1024 * 1024 - 2048:
                raise ProjectionDeferred("document_outside_v1_bounds")
    except (TypeError, ValueError) as exc:
        raise ProjectionDeferred("unrepresentable_projection") from exc
    groups = project_pricing_groups(trace['observations'], ambiguous=ambiguous, trace_coverage=coverage)
    # Reserve the complete wire layout before accepting optional pricing facts.
    available = 16 * 1024 * 1024 - 2048 - base_size - len(', "_pricingInventoryV1": ') - _PRICING_MARKER_BYTES
    row['_pricingInventoryV1'] = groups if groups is not None and _payload_size(groups) <= min(65536, available) else None
    if include_topics:
        from .topic_index import project_topics
        topics = project_topics(trace)
        # Pricing and statistics retain their existing priority and budgets.
        remaining = available - _payload_size(row['_pricingInventoryV1']) - len(', "_contentIndexV1": ')
        if _payload_size(topics) > remaining:
            topics = {'mask': -1, 'sources': []}
        # Keep distinct model names independently of the first display
        # value. Missing evidence always falls back, including non-string SDK
        # values with provider-specific conversion semantics.
        models = set()
        for name in window.observation_values[0].get(MODEL_FIELD, ()):
            if name is None or name == '':
                continue
            if not isinstance(name, str) or len(name.encode()) > 255:
                break
            models.add(name)
            if len(models) > 128:
                break
        else:
            supplement = {**topics, 'models': sorted(models)}
            if _payload_size(supplement) <= min(32 << 10, remaining):
                topics = supplement
        row['_contentIndexV1'] = topics
    return payload


def _snapshot_chunk(client, space_id, identifiers, *, recover=True):
    if client.__dict__.get("_projection_batch_sources") is False:
        if not recover:
            return []
        return [_recover_source(client, space_id, identifier,
                client.get(PATH + "/snapshot", params={"space_id": str(space_id), "trace_id": identifier}))
                for identifier in identifiers]
    try:
        response = client.get(PATH + "/batch-snapshot", params={"space_id": str(space_id),
                              "trace_ids": json.dumps(identifiers, separators=(",", ":"))})
    except TraceQueryServiceError as exc:
        if exc.code != 3019:
            raise
        client._projection_batch_sources = False
        return _snapshot_chunk(client, space_id, identifiers, recover=recover)
    if response.get("supported") is False:
        if response.get("reason") == "source_batch_payload_limit":
            if not recover:
                return []
            if len(identifiers) > 1:
                middle = len(identifiers) // 2
                return _snapshot_chunk(client, space_id, identifiers[:middle]) + _snapshot_chunk(client, space_id, identifiers[middle:])
            return [_recover_source(client, space_id, identifiers[0],
                    {'supported': False, 'reason': 'source_snapshot_outside_batch_bounds', 'trace_id': identifiers[0]})]
        raise ProjectionDeferred(response.get("reason", "batch_snapshot_unavailable"))
    data = response.get("data")
    if (response.get("supported") is not True or response.get("contract") != "native-trace-source-batch-v1"
            or not isinstance(data, list) or len(data) != len(identifiers)):
        raise TraceQueryServiceError("Invalid source snapshot batch", 3035)
    if any(not isinstance(item, dict) or item.get("trace_id") != identifier for item, identifier in zip(data, identifiers)):
        raise TraceQueryServiceError("Snapshot batch belongs to another Trace", 3035)
    if not recover:
        # Never attach a paged giant source to a speculative list batch.
        return data
    return [_recover_source(client, space_id, identifier, item) for identifier, item in zip(identifiers, data)]



_PAGED_REASONS = {
    'source_snapshot_payload_limit', 'source_snapshot_outside_batch_bounds', 'source_batch_payload_limit',
}


def _needs_pages(snapshot):
    return snapshot.get('supported') is False and snapshot.get('reason') in _PAGED_REASONS


def _recover_source(client, space_id, identifier, snapshot):
    if _needs_pages(snapshot):
        from .source_pages import read_source_pages
        return read_source_pages(client, space_id=space_id, trace_id=identifier)
    return snapshot


# SigNoz server-side traceQuerySlots is hardcoded to 2
# (pkg/modules/aivision/trace_page.go:720), shared across online native trace
# reads and background batch-snapshot. Reserve 1 slot for online queries.
_DEFAULT_SIGNOZ_TRACE_QUERY_CAPACITY = 2
_snapshot_gate: ContextVar[threading.BoundedSemaphore | None] = ContextVar('projection_snapshot_gate', default=None)


def _snapshot_concurrency_limit():
    capacity = positive_setting('AIVISION_SIGNOZ_TRACE_QUERY_CAPACITY', _DEFAULT_SIGNOZ_TRACE_QUERY_CAPACITY)
    return max(1, capacity - 1)


def _bounded_snapshot_chunks(client, space_id, identifiers, *, paged=False):
    """Hold admission through publication, without joining split or paged sources."""
    snapshots = None
    large = []
    gate = _snapshot_gate.get()
    if gate is None:
        gate = nullcontext()
    try:
        with query_memory_scope(max_bytes=positive_setting(
                'AIVISION_TRACE_PROJECTION_MAX_BYTES', 192 * 1024 * 1024)):
            with gate:
                if paged:
                    from .source_pages import read_source_pages
                    snapshots = [read_source_pages(client, space_id=space_id, trace_id=identifiers[0])]
                elif len(identifiers) == 1 or client.__dict__.get('_projection_batch_sources') is False:
                    snapshots = _snapshot_chunk(client, space_id, identifiers)
                else:
                    # Never concatenate two multi-MiB halves into a single
                    # publication batch. An empty result requests a smaller retry.
                    snapshots = _snapshot_chunk(client, space_id, identifiers, recover=False)
                    if snapshots:
                        large = [row['trace_id'] for row in snapshots if _needs_pages(row)]
                        if large:
                            snapshots = [row for row in snapshots if not _needs_pages(row)]
            if snapshots:
                try:
                    yield ([row['trace_id'] for row in snapshots] if large else identifiers), snapshots
                finally:
                    snapshots = None
            elif not large:
                raise TraceQueryServiceError('Source batch requires splitting', 3036)
    except TraceQueryServiceError as exc:
        if exc.code != 3036:
            raise
    else:
        # Each oversized Trace has its own revision CAS. Publish ordinary
        # sources first, then decode only one complete paged Trace at a time.
        for identifier in large:
            yield from _bounded_snapshot_chunks(client, space_id, [identifier], paged=True)
        return
    # Split after leaving the exception handler so its traceback cannot
    # retain a failed load. An oversized singleton stays dirty for retry.
    if len(identifiers) > 1:
        middle = len(identifiers) // 2
        yield from _bounded_snapshot_chunks(client, space_id, identifiers[:middle])
        yield from _bounded_snapshot_chunks(client, space_id, identifiers[middle:])
    else:
        yield identifiers, [{'supported': False, 'reason': 'source_memory_budget', 'trace_id': identifiers[0]}]


def _strip_operation_previews(payload):
    row = payload.get('row')
    if not isinstance(row, dict) or '_operation_previews' not in row:
        return payload
    cleaned = dict(row)
    cleaned.pop('_operation_previews', None)
    return {**payload, 'row': cleaned}


def _publish_single_with_fallback(client, payload, **options):
    try:
        return client.post(PATH + "/publish", payload=payload, **options)
    except TraceQueryServiceError as exc:
        if (exc.reason == "invalid_projection_operation_preview"
                and isinstance(payload.get('row'), dict)
                and '_operation_previews' in payload['row']):
            return client.post(PATH + "/publish", payload=_strip_operation_previews(payload), **options)
        raise


def _publish_chunk(client, payloads, payload_sizes=None, *, pending_only=False):
    """Yield validated receipts in order before attempting the next write."""
    if not payloads:
        return
    stored = [_storage_projection(payload) for payload in payloads]
    if payload_sizes is not None:
        payload_sizes = [size + (_PRICING_MARKER_BYTES if wire is not original else 0)
                         for size, wire, original in zip(payload_sizes, stored, payloads)]
    payloads = stored
    # Bound the envelope too; each individual projection has its own smaller
    # validated limit. Splitting never changes per-source revision CAS.
    if len(payloads) > 1:
        if payload_sizes is None:
            payload_sizes = [_payload_size(payload) for payload in payloads]
        # requests uses default JSON separators: two bytes between members,
        # plus the exact empty envelope. Reuse the sizes measured at admission.
        size = sum(payload_sizes) + 2 * (len(payloads) - 1) + len('{"projections": []}')
        if size > 16 * 1024 * 1024:
            middle = len(payloads) // 2
            yield from _publish_chunk(client, payloads[:middle], payload_sizes[:middle], pending_only=pending_only)
            yield from _publish_chunk(client, payloads[middle:], payload_sizes[middle:], pending_only=pending_only)
            return
    # This precondition is safe only for pages acknowledged as pending.
    # Ordinary repairs may legitimately replace a clean projection.
    options = {"headers": {"X-AIVision-Require-Dirty": "1"}} if pending_only else {}
    if client.__dict__.get("_projection_batch_publish") is False:
        for payload in payloads:
            yield _publish_single_with_fallback(client, payload, **options)
        return
    try:
        response = client.post(PATH + "/batch-publish", payload={"projections": payloads}, **options)
    except TraceQueryServiceError as exc:
        if exc.code == 3019:
            client._projection_batch_publish = False
            yield from _publish_chunk(client, payloads, payload_sizes, pending_only=pending_only)
            return
        if (exc.reason == "invalid_projection_operation_preview"
                and any(isinstance(p.get('row'), dict) and '_operation_previews' in p['row'] for p in payloads)):
            # Validation precedes publication. Isolate the rejected Trace so
            # valid neighbours retain their previews and ordered receipts.
            if len(payloads) > 1:
                middle = len(payloads) // 2
                yield from _publish_chunk(client, payloads[:middle], payload_sizes[:middle], pending_only=pending_only)
                yield from _publish_chunk(client, payloads[middle:], payload_sizes[middle:], pending_only=pending_only)
                return
            stripped = [_strip_operation_previews(payloads[0])]
            response = client.post(PATH + "/batch-publish", payload={"projections": stripped}, **options)
        else:
            raise
    data = response.get("data")
    if (response.get("supported") is not True or response.get("contract") != "native-trace-publish-batch-v1"
            or not isinstance(data, list) or len(data) != len(payloads)):
        raise TraceQueryServiceError("Invalid projection publication batch", 3035)
    if any(not isinstance(item, dict) or item.get("trace_id") != payload["trace_id"] for item, payload in zip(data, payloads)):
        raise TraceQueryServiceError("Publication batch belongs to another Trace", 3035)
    yield from data


def project_batch(client, *, space_id, prices, limit=100, after_trace_id="", backfill=False,
                  pending_after_trace_id=None, workers=1):
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    workers = max(1, min(int(workers or 1), 8))
    counts = {"published": 0, "deferred": 0, "conflicts": 0, "errors": 0, "seen": 0, "capacity_busy": 0}
    if backfill:
        enrolled = client.post(PATH + "/backfill", payload={"space_id": str(space_id), "limit": limit})
        if enrolled.get("supported") is not True:
            raise ProjectionDeferred(enrolled.get("reason", "backfill_unavailable"))
        counts["backfillComplete"] = enrolled.get("complete") is True
        counts["enrolled"] = enrolled.get("enrolled", 0)
    params = {"space_id": str(space_id), "limit": limit, "after_trace_id": after_trace_id,
              "required_supplement": METRICS_VERSION, "required_statistics": STATISTICS_VERSION,
              "projection_context": projection_context(prices), "required_pricing": PRICING_CONTRACT,
              "required_topics": "v1"}
    if pending_after_trace_id is not None:
        params["pending_after_trace_id"] = pending_after_trace_id
    dirty = client.get(PATH + "/dirty", params=params)
    if dirty.get("supported") is not True:
        raise ProjectionDeferred(dirty.get("reason", "projector_unavailable"))
    if 'required_supplement' in dirty and dirty['required_supplement'] != METRICS_VERSION:
        raise TraceQueryServiceError('Invalid projection supplement acknowledgement', 3035)
    # Older data planes ignore the optional predicate. Keep their existing dirty
    # maintenance working; dashboards use raw recovery until facts are available.
    counts['supplementSupported'] = dirty.get('required_supplement') == METRICS_VERSION
    if 'required_statistics' in dirty and dirty['required_statistics'] != STATISTICS_VERSION:
        raise TraceQueryServiceError('Invalid statistics supplement acknowledgement', 3035)
    counts['statisticsSupported'] = dirty.get('required_statistics') == STATISTICS_VERSION
    rows = dirty.get("data")
    if not isinstance(rows, list) or len(rows) > limit:
        raise TraceQueryServiceError("Invalid dirty Trace page", 3035)
    # Older servers ignore the optional cursor and return the ordinary page.
    pending = dirty.get("pending_only", False)
    if type(pending) is not bool or (pending and (pending_after_trace_id is None or not rows)):
        raise TraceQueryServiceError("Invalid pending Trace acknowledgement", 3035)
    if pending_after_trace_id is not None:
        counts["pendingOnly"] = pending
    if pending:
        counts["alreadyProjected"] = 0
        counts["pendingHasMore"] = dirty.get("has_more") is True
    previous = pending_after_trace_id if pending else after_trace_id
    identifiers = []
    for item in rows:
        identifier = item.get("trace_id") if isinstance(item, dict) else None
        if not isinstance(identifier, str) or identifier <= previous:
            raise TraceQueryServiceError("Duplicate or unordered dirty Trace page", 3035)
        previous = identifier
        identifiers.append(identifier)
    snapshot_gate = threading.BoundedSemaphore(_snapshot_concurrency_limit())

    def _process_slice(slice_ids, *, defer_budget_retry=False):
        local_counts = {"published": 0, "deferred": 0, "conflicts": 0, "errors": 0, "seen": 0, "capacity_busy": 0}
        if pending:
            local_counts["alreadyProjected"] = 0
        budget_deferred = []
        completed_ids = set()
        seen_ids = set()

        def local_publish(payloads, payload_sizes):
            if not payloads:
                return
            receipts = (_publish_chunk(client, payloads, payload_sizes, pending_only=True)
                        if pending else _publish_chunk(client, payloads, payload_sizes))
            for payload, published in zip(payloads, receipts):
                tid = payload["trace_id"]
                if published.get("supported") is False and published.get("reason") in {"source_revision_changed", "maintenance_generation_changed", "source_already_projected"}:
                    local_counts["conflicts"] += 1
                    if pending and published["reason"] == "source_already_projected":
                        local_counts["alreadyProjected"] += 1
                    completed_ids.add(tid)
                elif published.get("supported") is not True:
                    raise ProjectionDeferred(published.get("reason", "publication_unavailable"))
                elif published.get("published") is not True or published.get("source_revision") != payload["source_revision"]:
                    raise TraceQueryServiceError("Invalid projection publication receipt", 3035)
                else:
                    local_counts["published"] += 1
                    completed_ids.add(tid)

        for attempt in range(3):
            remaining_ids = [tid for tid in slice_ids if tid not in completed_ids]
            if not remaining_ids:
                return local_counts, budget_deferred
            try:
                with closing(_bounded_snapshot_chunks(client, space_id, remaining_ids)) as batches:
                    for chunk, snapshots in batches:
                        payloads = []
                        payload_sizes = []
                        payload_bytes = 0
                        payload = snapshot = None
                        try:
                            for index, (identifier, snapshot) in enumerate(zip(chunk, snapshots)):
                                if identifier in completed_ids:
                                    snapshots[index] = None
                                    continue
                                if (defer_budget_retry
                                        and snapshot.get("supported") is False
                                        and snapshot.get("reason") == "source_memory_budget"):
                                    budget_deferred.append(identifier)
                                    completed_ids.add(identifier)
                                    snapshots[index] = None
                                    continue
                                if identifier not in seen_ids:
                                    seen_ids.add(identifier)
                                    local_counts["seen"] += 1
                                if snapshot.get("trace_id", identifier) != identifier:
                                    raise TraceQueryServiceError("Projection snapshot belongs to another Trace", 3035)
                                try:
                                    payload = build_projection(snapshot, space_id=space_id, prices=prices,
                                                               include_topics=dirty.get("required_topics") == "v1")
                                    if payload['row'].get('_contentComplete') is False:
                                        from .performance_capabilities import performance_capabilities
                                        if performance_capabilities(client).get('content_projection') != 'native-trace-content-v1':
                                            raise ProjectionDeferred('content_capability_unavailable')
                                    size = _payload_size(payload)
                                    if payloads and payload_bytes + size > _PUBLISH_TARGET_BYTES - 4096:
                                        local_publish(payloads, payload_sizes)
                                        payloads, payload_sizes, payload_bytes = [], [], 0
                                    payloads.append(payload)
                                    payload_sizes.append(size)
                                    payload_bytes += size
                                except ProjectionDeferred:
                                    local_counts["deferred"] += 1
                                    completed_ids.add(identifier)
                                finally:
                                    snapshots[index] = None
                                    snapshot = payload = None
                            local_publish(payloads, payload_sizes)
                        finally:
                            snapshots.clear()
                            payloads.clear()
                            snapshot = payload = snapshots = payloads = None
                return local_counts, budget_deferred
            except TraceQueryServiceError as exc:
                if exc.code != 3037:
                    raise
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                local_counts["capacity_busy"] += 1
                return local_counts, budget_deferred
        return local_counts, budget_deferred

    slices = [identifiers[offset:offset+100] for offset in range(0, len(identifiers), 100)]
    if workers > 1 and len(identifiers) > 1:
        stride = min(100, max(1, (len(identifiers) + workers - 1) // workers))
        slices = [identifiers[i:i+stride] for i in range(0, len(identifiers), stride)]
        active_workers = min(workers, len(slices))
        total_max_bytes = positive_setting('AIVISION_TRACE_PROJECTION_MAX_BYTES', 192 * 1024 * 1024)
        slice_max_bytes = max(1, total_max_bytes // active_workers)
        budget_retry_ids = []
        with query_memory_scope(max_bytes=slice_max_bytes, allow_child_budgets=True):
            gate_token = _snapshot_gate.set(snapshot_gate)
            try:
                with ThreadPoolExecutor(max_workers=active_workers) as pool:
                    futures = [pool.submit(copy_context().run, _process_slice, sl, defer_budget_retry=True) for sl in slices]
                    for fut in futures:
                        local_counts, deferred_ids = fut.result()
                        for k in local_counts:
                            counts[k] += local_counts[k]
                        budget_retry_ids.extend(deferred_ids)
            finally:
                _snapshot_gate.reset(gate_token)
        # Bounded serial retry under the full total_max_bytes cap for traces
        # that only deferred because the parallel per-worker slice budget was smaller.
        for tid in budget_retry_ids:
            local_counts, _ = _process_slice([tid], defer_budget_retry=False)
            for k in local_counts:
                counts[k] += local_counts[k]
    else:
        for sl in slices:
            local_counts, _ = _process_slice(sl, defer_budget_retry=False)
            for k in local_counts:
                counts[k] += local_counts[k]
    counts["afterTraceId"] = previous if (len(rows) == limit and dirty.get("has_more") is not False) else ""
    if pending and counts["capacity_busy"]:
        # An unfinished slice can contain IDs below the last row of this page.
        # Confirmed writes drop out of the next dirty scan automatically.
        counts["afterTraceId"] = pending_after_trace_id
    return counts
