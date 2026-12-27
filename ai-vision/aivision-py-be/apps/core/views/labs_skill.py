"""Labs Skill observability API views.

Skill call statistics are aggregated from a bounded, complete window of
storage-recalled skill candidate spans. This module only persists the static
skill metadata users import (SKILL.md content) so the overview can render
descriptions and references across sessions and devices.
"""

import logging
import math
from datetime import UTC, datetime, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from ..models import SkillConfig, Space, SpaceMember
from ..services.trace_query_service import (
    TraceQueryServiceError,
    get_default_trace_query_service,
)
from ..trace_query.semantics.normalizers import coerce_datetime
from ..trace_query.semantics.skill_recognition import (
    _attribute_text,
    _is_codex_shell,
    _native_skill_name,
    _otel_skill_load_name,
    _skill_read_outcome,
    _skill_span_info,
)
from .common import check_space_access_or_error, error_response, success_response
from .labs_import_guard import (
    IMPORT_CONFLICT_MESSAGE,
    INVALID_OVERWRITE_MESSAGE,
    ImportPayloadError,
    ImportWriteGuard,
    conflict_matches,
    managed_config_space,
)
from .labs_scan import call_status_stats, collect_span_window, tool_span_outcome

logger = logging.getLogger(__name__)


MAX_CONFIGS_PER_REQUEST = 50
MAX_SKILL_NAME_LENGTH = 128
# Storage span page ceiling for the skill scan, mirroring the MCP page size.
MAX_SKILL_SPAN_PAGE_SIZE = 500
MAX_SKILL_SCAN_SPANS = 10_000
MAX_SKILL_SOURCE_BATCH_SIZE = 200
MAX_SKILL_SOURCE_BATCHES = 200
SKILL_LINK_LOOKBACK = timedelta(hours=24)
SKILL_LINK_LOOKAHEAD = timedelta(minutes=6)


def _span_parent_id(span: dict) -> str:
    """The span's parent id; native records vary in the exact key."""
    for key in ("parent_span_id", "parentSpanId", "parentObservationId"):
        value = span.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _has_linked_named_load(span: dict, name: str) -> bool:
    linked_loads = span.get("linked_skill_loads")
    return isinstance(linked_loads, list) and any(
        isinstance(attributes, dict)
        and _otel_skill_load_name(attributes) == name
        and _native_skill_name(attributes) == name
        for attributes in linked_loads
    )


def _span_time_ms(value: object) -> float:
    timestamp = coerce_datetime(value)
    return timestamp.timestamp() * 1_000 if timestamp else 0.0


def _span_interval_ms(span: dict) -> tuple[float, float] | None:
    """Best-effort [start, end] ms interval for the usage merge. The reported
    tool duration backs the end when no usable end timestamp is present."""
    attributes = span.get("attributes") or {}
    if coerce_datetime(span.get("start_time_unix_nano")) is None:
        return None
    start = _span_time_ms(span.get("start_time_unix_nano"))
    end = _span_time_ms(span.get("end_time_unix_nano"))
    if end <= start:
        try:
            end = start + float(attributes.get("agentic.tool.duration_ms"))
        except (TypeError, ValueError):
            end = start
    return start, max(start, end)


def _intervals_overlap(
    first: tuple[float, float] | None, second: tuple[float, float] | None
) -> bool:
    if first is None or second is None:
        return False
    a_start, a_end = first
    b_start, b_end = second
    return a_start <= b_end and b_start <= a_end


def _skill_call(
    span: dict,
    agent_product: str,
    trace_id: str,
    info: tuple[str, bool],
    *,
    failed_read: bool = False,
) -> dict:
    name, derived = info
    attributes = span.get("attributes") or {}
    span_status = span.get("status") if isinstance(span.get("status"), dict) else {}
    status_message = str(span_status.get("message") or "")
    outcome = "error" if failed_read else tool_span_outcome(
        span, codex_shell=_is_codex_shell(span, attributes, agent_product)
    )

    start_time = coerce_datetime(span.get("start_time_unix_nano"))
    end_time = coerce_datetime(span.get("end_time_unix_nano"))
    duration_ms = None
    reported_duration = attributes.get("agentic.tool.duration_ms")
    if not isinstance(reported_duration, bool):
        try:
            candidate = float(reported_duration)
            if math.isfinite(candidate) and candidate >= 0:
                duration_ms = candidate
        except (TypeError, ValueError):
            pass
    if duration_ms is None and start_time is not None and end_time is not None and end_time >= start_time:
        duration_ms = (end_time - start_time).total_seconds() * 1000
    reported_version = attributes.get("gen_ai.skill.version")
    version = reported_version.strip() if isinstance(reported_version, str) else ""
    return {
        "name": name,
        **({"version": version} if version and not failed_read else {}),
        "derived": derived or failed_read,
        "failedRead": failed_read,
        "traceId": str(span.get("trace_id") or trace_id or ""),
        "spanId": str(span.get("span_id") or ""),
        "agentProduct": str(span.get("agent_product") or agent_product or "").strip(),
        "sourceSystem": "signoz",
        "status": outcome,
        "durationMs": round(duration_ms) if duration_ms is not None else None,
        "timestamp": start_time.isoformat().replace("+00:00", "Z") if start_time is not None else None,
        # The source trace provides the raw shell error to authorized readers.
        "lastError": status_message if outcome == "error" and not failed_read else "",
    }


def _call_time_key(call: dict, *, newest: bool = True) -> tuple:
    timestamp = coerce_datetime(call.get("timestamp"))
    value = timestamp.timestamp() if timestamp is not None else 0.0
    return (timestamp is None, -value if newest else value, call["traceId"], call["spanId"])


def _skill_version_observations(spans: list, agent_product: str, name: str) -> list[dict]:
    """Collect explicit version reports independently of the usage merge."""
    calls = []
    for span in spans:
        if not isinstance(span, dict):
            continue
        attributes = span.get("attributes")
        if not isinstance(attributes, dict):
            continue
        version = attributes.get("gen_ai.skill.version")
        if not isinstance(version, str) or not version.strip():
            continue
        if not span.get("trace_id") or not span.get("span_id"):
            continue
        info = _skill_span_info(span)
        if not info or info[0] != name:
            continue
        if _skill_read_outcome(
            span,
            info,
            reported=_native_skill_name(attributes) is not None,
            agent_product=agent_product,
        ) in {"error", "unknown"}:
            continue
        calls.append(_skill_call(span, agent_product, "", info))
    return calls


def _percentile(values: list[int], percentile: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil(len(ordered) * percentile) - 1)
    return ordered[index]


def _linked_span_ids(marker: dict, trace_id: str) -> list[str]:
    links = marker.get("links")
    if (
        not trace_id
        or not isinstance(links, list)
        or marker.get("trace_id", trace_id) != trace_id
    ):
        return []
    return list(dict.fromkeys(
        span_id
        for link in links
        if isinstance(link, dict)
        and (link.get("trace_id") or link.get("traceId")) == trace_id
        and isinstance(span_id := link.get("span_id") or link.get("spanId"), str)
        and span_id
        and span_id != marker.get("span_id")
    ))


def _producer_read_call_id(attributes: dict) -> str | None:
    call_id = _attribute_text(attributes, "gen_ai.tool.call.id") or ""
    prefix = "skill-load-"
    if (
        attributes.get("gen_ai.tool.name") == "Skill"
        and attributes.get("agentic.tool.raw_name") == "read"
        and call_id.startswith(prefix)
    ):
        return call_id[len(prefix):] or None
    return None


def _is_producer_read(span: dict, source_call_id: str) -> bool:
    attributes = span.get("attributes") or {}
    return (
        attributes.get("gen_ai.span.kind") == "TOOL"
        and attributes.get("gen_ai.tool.name") == "read"
        and attributes.get("agentic.tool.type") == "builtin"
        and attributes.get("gen_ai.tool.call.id") == source_call_id
        and tool_span_outcome(span) == "ok"
    )


def _producer_marker_source_call_id(span: dict) -> str | None:
    attributes = span.get("attributes") or {}
    source_call_id = _producer_read_call_id(attributes)
    if (
        source_call_id
        and str(attributes.get("agentic.tool.derived")).strip().lower() in {"true", "1"}
        and _native_skill_name(attributes) is not None
        and tool_span_outcome(span) == "ok"
    ):
        return source_call_id
    return None


def _window_span_start(span: dict) -> datetime | None:
    value = span.get("start_time_unix_nano")
    if type(value) is int or isinstance(value, str) and value.isdigit():
        seconds, nanos = divmod(int(value), 1_000_000_000)
        return datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=nanos // 1_000)
    return coerce_datetime(value)


def _scan_skill_window(
    traces: list[dict],
    agent_product: str,
    recent_limit: int | None = 200,
    *,
    summary: bool = False,
    linked_reads: dict[tuple[str, str], dict] | None = None,
    time_window: tuple[datetime, datetime] | None = None,
    lookahead_ids: set[tuple[str, str]] | None = None,
) -> dict:
    """Aggregate skill calls and containment edges from a native window.

    A relation edge links a skill span to the nearest recognized ancestor
    present in the recalled spans. The candidate-span endpoint omits ordinary
    intermediate spans, so a chain crossing one cannot establish a relation.
    """
    by_skill: dict[str, dict] = {}
    edges: dict[tuple[str, str], dict] = {}
    all_calls: list[dict] = []
    native_seen: set[str | None] = set()
    seen_calls: set[tuple[str, str]] = set()

    for trace in traces:
        if not isinstance(trace, dict):
            continue
        spans = trace.get("spans")
        if not isinstance(spans, list):
            continue
        trace_id = str(trace.get("trace_id") or "")
        span_by_id: dict[str, dict] = {}
        for span in spans:
            if isinstance(span, dict):
                span_by_id[str(span.get("span_id") or "")] = span

        recognized: dict[str, tuple[tuple[str, bool], bool, bool]] = {}
        merged_markers: set[str] = set()
        lookahead_markers = {
            span_id for span_id in span_by_id if lookahead_ids and (trace_id, span_id) in lookahead_ids
        }
        linked_names: dict[str, str] = {}
        info_by_id: dict[str, tuple[str, bool]] = {}
        derived_intervals: dict[str, list[tuple[float, float] | None]] = {}
        named_loads: dict[str, str] = {}
        linked_entries: set[tuple[str, str]] = set()
        for span_id, span in span_by_id.items():
            info = _skill_span_info(span)
            if not info or not info[0]:
                continue
            reported = _native_skill_name(span["attributes"]) is not None
            read = _skill_read_outcome(
                span, info, reported=reported, agent_product=agent_product
            )
            if read == "unknown":
                continue
            recognized[span_id] = (info, reported, read == "error")
            if (
                reported and read != "error" and span_id and span_id not in lookahead_markers
                and _otel_skill_load_name(span["attributes"]) == info[0]
            ):
                named_loads[span_id] = info[0]
                linked_entries.update(
                    (target_id, info[0]) for target_id in _linked_span_ids(span, trace_id)
                )

        for marker_id, (info, reported, failed_read) in recognized.items():
            name, derived = info
            if not (reported and derived) or failed_read:
                continue
            marker = span_by_id[marker_id]
            if marker_id in named_loads:
                continue
            target_ids = _linked_span_ids(marker, trace_id)
            source_call_id = _producer_read_call_id(marker["attributes"])
            matches = []
            for target_id in target_ids:
                target = span_by_id.get(target_id)
                if target is None and linked_reads:
                    target = linked_reads.get((trace_id, target_id))
                if not target or target.get("trace_id", trace_id) != trace_id:
                    continue
                if source_call_id:
                    matches_read = (
                        tool_span_outcome(marker) == "ok"
                        and _is_producer_read(target, source_call_id)
                    )
                else:
                    target_info = recognized.get(target_id)
                    matches_read = (
                        target_info == ((name, True), False, False)
                        and tool_span_outcome(target) == "ok"
                    )
                if matches_read:
                    matches.append(target)
            if len(matches) != 1:
                continue
            target = matches[0]
            target_id = target["span_id"]
            if marker_id in lookahead_markers or target_id not in span_by_id:
                start = _window_span_start(target)
                marker_start = _window_span_start(marker)
                if start is None or marker_start is None or time_window is None or start > marker_start:
                    continue
                within_lookahead = marker_start - start < SKILL_LINK_LOOKAHEAD
                if marker_id in lookahead_markers and not within_lookahead:
                    continue
                if not time_window[0] <= start < time_window[1]:
                    if within_lookahead:
                        merged_markers.add(marker_id)
                    elif (target_info := _skill_span_info(target)) and target_info[0]:
                        read_outcome = _skill_read_outcome(
                            target, target_info, agent_product=agent_product,
                            reported=_native_skill_name(target["attributes"]) is not None,
                        )
                        if read_outcome not in ("unknown", "error"):
                            merged_markers.add(marker_id)
                    continue
            merged_markers.add(marker_id)
            if source_call_id:
                linked_names[target_id] = name
                span_by_id[target_id] = target

        for span_id, name in linked_names.items():
            recognized[span_id] = ((name, True), False, False)

        owned_entries = set()
        for span_id, (info, reported, failed_read) in recognized.items():
            if failed_read or span_id in lookahead_markers:
                continue
            span = span_by_id[span_id]
            name = info[0]
            info_by_id[span_id] = info
            if not reported and (
                _has_linked_named_load(span, name)
                or (span_id, name) in linked_entries
                or any(named_loads.get(target_id) == name for target_id in _linked_span_ids(span, trace_id))
            ):
                owned_entries.add(span_id)
                continue
            if reported:
                if not info[1]:
                    native_seen.add(name)
            else:
                derived_intervals.setdefault(name, []).append(_span_interval_ms(span))

        for span_id, (info, reported, failed_read) in recognized.items():
            if span_id in merged_markers or span_id in lookahead_markers or span_id in owned_entries:
                continue
            span = span_by_id[span_id]
            name, derived = info
            if reported and not failed_read and _otel_skill_load_name(span["attributes"]) != name:
                links = span.get("links")
                if not (derived and isinstance(links, list) and links):
                    interval = _span_interval_ms(span)
                    if any(
                        _intervals_overlap(interval, read_interval)
                        for read_interval in derived_intervals.get(name, [])
                    ):
                        continue
            call = _skill_call(span, agent_product, trace_id, info, failed_read=failed_read)
            identity = (call["traceId"], call["spanId"])
            if all(identity) and identity in seen_calls:
                continue
            seen_calls.add(identity)
            name = call["name"]
            skill = by_skill.setdefault(
                name,
                {
                    "name": name,
                    "history": [],
                    "sourceAgents": [],
                },
            )
            skill["history"].append(call)
            if (
                call["agentProduct"]
                and call["agentProduct"] not in skill["sourceAgents"]
            ):
                skill["sourceAgents"].append(call["agentProduct"])

            if failed_read:
                continue
            all_calls.append(call)

            # Nearest skill ancestor on the parent chain = direct nesting.
            ancestor_id = _span_parent_id(span)
            visited: set[str] = set()
            while ancestor_id and ancestor_id not in visited:
                visited.add(ancestor_id)
                ancestor = span_by_id.get(ancestor_id)
                if ancestor is None:
                    break
                ancestor_info = info_by_id.get(ancestor_id)
                if ancestor_info is not None and ancestor_info[0] != name:
                    edge = edges.setdefault(
                        (ancestor_info[0], name),
                        {"from": ancestor_info[0], "to": name, "calls": 0, "traces": set()},
                    )
                    edge["calls"] += 1
                    edge["traces"].add(trace_id)
                    break
                ancestor_id = _span_parent_id(ancestor)

    skills = []
    for skill in by_skill.values():
        history = sorted(skill["history"], key=_call_time_key)
        calls = [row for row in history if not row["failedRead"]]
        durations = [call["durationMs"] for call in calls if call["durationMs"] is not None]
        skills.append(
            {
                "name": skill["name"],
                # A non-derived report keeps the badge off even when its
                # native period merged into reads. Plugin-inferred loads
                # explicitly marked derived keep the badge on.
                "derived": skill["name"] not in native_seen,
                "calls": len(calls),
                "failedReads": len(history) - len(calls),
                "provenance": {
                    "inferred": sum(call["derived"] for call in calls),
                    "reported": sum(not call["derived"] for call in calls),
                },
                **call_status_stats(call["status"] for call in calls),
                "totalMs": sum(durations) if len(durations) == len(calls) else None,
                "measuredCalls": len(durations),
                "p50Ms": _percentile(durations, 0.5),
                "p95Ms": _percentile(durations, 0.95),
                "lastSeen": calls[0]["timestamp"] if calls else None,
                "sourceAgents": skill["sourceAgents"],
            }
        )
        if not summary:
            skills[-1]["recentCalls"] = (
                history if recent_limit is None else history[:recent_limit]
            )
    skills.sort(key=lambda item: -item["calls"])

    result = {
        "overview": {
            "skillCount": len(skills),
            "relationCount": len(edges),
            "calls": len(all_calls),
            "failedReads": sum(skill["failedReads"] for skill in skills),
            "provenance": {
                "inferred": sum(call["derived"] for call in all_calls),
                "reported": sum(not call["derived"] for call in all_calls),
            },
            **call_status_stats(call["status"] for call in all_calls),
            # "Slowest P95/P50" mirror the MCP overview: the max per-skill
            # percentiles, not the pooled ones — a high-volume fast skill
            # must not mask a slow one with few calls.
            "p50Ms": max((skill["p50Ms"] for skill in skills if skill["p50Ms"] is not None), default=None),
            "p95Ms": max((skill["p95Ms"] for skill in skills if skill["p95Ms"] is not None), default=None),
            "measuredCalls": sum(call["durationMs"] is not None for call in all_calls),
        },
        "skills": skills,
    }
    if not summary:
        result["relations"] = sorted(
            ({**edge, "traces": len(edge["traces"])} for edge in edges.values()),
            key=lambda item: -item["calls"],
        )
    return result


def _group_spans_by_trace(spans: list) -> list[dict]:
    """Rebuild the per-trace grouping the scan expects from the storage span
    page (native rows already match the collect-time span shape)."""
    grouped: dict[str, list] = {}
    for span in spans:
        if not isinstance(span, dict):
            continue
        grouped.setdefault(str(span.get("trace_id") or ""), []).append(span)
    return [
        {"trace_id": trace_id, "spans": group}
        for trace_id, group in grouped.items()
    ]


def _span_total(scan: object) -> int:
    """Candidate span count reported by the storage page (0 when absent)."""
    meta = scan.get("spanMeta") if isinstance(scan, dict) else None
    if isinstance(meta, dict):
        try:
            return int(meta.get("totalItems") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def _collect_skill_spans(service, *, space, user, query_params: dict, source_system: str | None = None) -> dict:
    """Read a complete bounded candidate window, refusing inconsistent pages."""
    def fetch_page(**kwargs):
        if source_system:
            kwargs["source_system_override"] = source_system
        return service.list_skill_spans(**kwargs)

    return collect_span_window(
        fetch_page,
        space=space,
        user=user,
        query_params=query_params,
        label="skill",
        page_size=MAX_SKILL_SPAN_PAGE_SIZE,
        max_spans=MAX_SKILL_SCAN_SPANS,
        limit_code=3027,
        max_workers=1,
    )


def _skill_window_boundary(value: str) -> datetime | None:
    if value.strip().isdigit():
        return coerce_datetime(int(value) * 1_000_000)
    boundary = coerce_datetime(value)
    if boundary is None:
        return None
    return boundary.replace(microsecond=boundary.microsecond // 1000 * 1000)


def _collect_skill_lookahead(
    service, *, space, user, query_params: dict, source_system: str | None, end: datetime,
) -> list[dict]:
    """Return only lookahead markers that can still resolve to an earlier read."""
    now = timezone.now()
    lookahead_end = min(end + SKILL_LINK_LOOKAHEAD, now.replace(microsecond=now.microsecond // 1000 * 1000))
    if end >= lookahead_end:
        return []
    scan = _collect_skill_spans(
        service, space=space, user=user, source_system=source_system,
        query_params={**query_params, "from": _wire_boundary(end), "to": _wire_boundary(lookahead_end)},
    )
    recalled = {
        (span["trace_id"], span["span_id"]): span
        for span in scan["spans"]
        if (start := _window_span_start(span)) is not None and end <= start < lookahead_end
    }
    markers = []
    for (trace_id, _), marker in recalled.items():
        source_call_id = _producer_marker_source_call_id(marker)
        if not source_call_id:
            continue
        targets = _linked_span_ids(marker, trace_id)
        if not targets or any(
            (read := recalled.get((trace_id, target))) is not None
            and _is_producer_read(read, source_call_id)
            for target in targets
        ):
            continue
        markers.append(marker)
    return markers


def _wire_boundary(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _collect_linked_skill_reads(
    service, spans: list[dict], *, space, user, query_params: dict, source_system: str | None,
    time_window: tuple[datetime, datetime], lookahead_ids: set[tuple[str, str]],
) -> dict[tuple[str, str], dict]:
    """Resolve missing OpenClaw sources using the same Space and Agent scope."""
    recalled = {(span["trace_id"], span["span_id"]) for span in spans}
    pending: dict[tuple[str, datetime, datetime], set[str]] = {}
    for marker in spans:
        if not _producer_marker_source_call_id(marker):
            continue
        trace_id = marker["trace_id"]
        missing = {
            target for target in _linked_span_ids(marker, trace_id)
            if (trace_id, target) not in recalled
        }
        start = _window_span_start(marker)
        if not missing or start is None:
            continue
        end = start.astimezone(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        begin = end - SKILL_LINK_LOOKBACK
        if (trace_id, marker["span_id"]) in lookahead_ids:
            begin = max(begin, time_window[0], time_window[1] - SKILL_LINK_LOOKAHEAD)
            end = min(end, time_window[1])
        if begin < end:
            pending.setdefault((trace_id, begin, end), set()).update(missing)

    scope = {key: query_params[key] for key in ("agent_product", "agent_uuid") if key in query_params}
    linked_reads: dict[tuple[str, str], dict] = {}
    batches = 0
    for (trace_id, begin, end), targets in pending.items():
        remaining = sorted(span_id for span_id in targets if (trace_id, span_id) not in linked_reads)
        for offset in range(0, len(remaining), MAX_SKILL_SOURCE_BATCH_SIZE):
            if batches >= MAX_SKILL_SOURCE_BATCHES:
                raise TraceQueryServiceError("Skill source lookup limit exceeded; narrow the time range", 3027)
            batches += 1
            batch = remaining[offset:offset + MAX_SKILL_SOURCE_BATCH_SIZE]
            try:
                result = service.get_skill_source_spans(
                    space=space, user=user, trace_id=trace_id, span_ids=batch,
                    query_params={**scope, "from": _wire_boundary(begin), "to": _wire_boundary(end)},
                    source_system_override=source_system,
                )
            except TraceQueryServiceError as exc:
                if exc.code != 3019:
                    raise
                continue
            for span in result.get("spans", []):
                if span.get("trace_id") == trace_id and span.get("span_id") in batch:
                    linked_reads[(trace_id, span["span_id"])] = span
    return linked_reads


def _serialize_config(config: SkillConfig, *, summary: bool = False) -> dict:
    return {
        "name": config.name,
        "description": config.description,
        "path": config.path,
        "source": config.source,
        **({} if summary else {"raw": config.raw}),
        "allowedTools": config.allowed_tools,
        "license": config.license,
        "compatibility": config.compatibility,
        "importedAt": config.imported_at.isoformat(),
    }


def _sanitize_incoming(value: object) -> dict | None:
    if not isinstance(value, dict):
        return None
    name = str(value.get("name", "")).strip()
    if not name or len(name) > MAX_SKILL_NAME_LENGTH:
        return None
    description = str(value.get("description") or "")
    path = str(value.get("path") or "")
    # Agent Skills caps front matter descriptions at 1024 chars.
    if len(description) > 1024 or len(path) > 1024:
        return None
    raw = value.get("raw")
    if raw is not None and not isinstance(raw, dict):
        return None
    allowed_tools = value.get("allowedTools", [])
    if not isinstance(allowed_tools, list) or not all(
        isinstance(item, str) for item in allowed_tools
    ):
        return None
    return {
        "name": name,
        "description": description,
        "path": path,
        "source": str(value.get("source") or "")[:64],
        "raw": raw if isinstance(raw, dict) else {},
        "allowedTools": [item for item in allowed_tools if item.strip()],
        "license": str(value.get("license") or "")[:128],
        "compatibility": str(value.get("compatibility") or "")[:256],
    }


def _check_skill_admin(user, space):
    if not SpaceMember.objects.filter(
        space=space, user=user, role=1, gmt_deleted__isnull=True
    ).exists():
        return error_response(
            "Only space administrators can manage skill configs", 3102, 403
        )
    return None


class SkillConfigListView(APIView):
    """List, preview conflicts, upsert, or delete static skill configs for a space."""

    permission_classes = [IsAuthenticated]

    def get(self, request, space_id: str):
        try:
            space = Space.objects.get(uuid=space_id, status=1, gmt_deleted__isnull=True)
        except Space.DoesNotExist:
            return error_response("Space not found", 3001, 404)
        denied = check_space_access_or_error(request.user, space)
        if denied:
            return denied
        view = request.query_params.get("view")
        rows = SkillConfig.objects.filter(space=space, gmt_deleted__isnull=True)
        if view == "detail":
            config = rows.filter(name=request.query_params.get("name")).first()
            if config is None:
                return error_response("Config not found", 3104, 404)
            return success_response(_serialize_config(config))
        summary = view == "summary"
        if summary:
            rows = rows.defer("raw")
        return success_response(
            [_serialize_config(row, summary=summary) for row in rows.order_by("name")]
        )

    def post(self, request, space_id: str):
        if request.query_params.get("view") != "conflicts":
            return self.http_method_not_allowed(request)
        space, denied = managed_config_space(request, space_id, _check_skill_admin)
        if denied:
            return denied
        names = request.data.get("names") if isinstance(request.data, dict) else None
        try:
            matches = conflict_matches(
                SkillConfig.objects.filter(space=space, gmt_deleted__isnull=True),
                names,
                "name",
                "gmt_modified",
                MAX_CONFIGS_PER_REQUEST,
            )
        except ImportPayloadError as exc:
            return error_response(exc.public_message, 3101)
        except ValueError:
            return error_response("Failed to check configuration names", 3101)
        return success_response(matches)

    def delete(self, request, space_id: str):
        name = request.query_params.get("name")
        if name is None:
            return self.http_method_not_allowed(request)
        return _delete_config(request, space_id, name)

    def put(self, request, space_id: str):
        space, denied = managed_config_space(request, space_id, _check_skill_admin)
        if denied:
            return denied

        skills = (
            request.data.get("skills") if isinstance(request.data, dict) else None
        )
        if not isinstance(skills, list) or not skills:
            return error_response("skills must be a non-empty list", 3101)
        if len(skills) > MAX_CONFIGS_PER_REQUEST:
            return error_response(
                f"At most {MAX_CONFIGS_PER_REQUEST} skills per request", 3103
            )

        sanitized = []
        for item in skills:
            parsed = _sanitize_incoming(item)
            if parsed is None:
                return error_response("Invalid skill config payload", 3101)
            sanitized.append(parsed)

        guard = None
        if "overwrites" in request.data:
            try:
                guard = ImportWriteGuard(
                    request.data["overwrites"],
                    {item["name"] for item in sanitized},
                    "name",
                    "gmt_modified",
                )
            except ImportPayloadError as exc:
                return error_response(exc.public_message, 3101)
            except ValueError:
                return error_response(INVALID_OVERWRITE_MESSAGE, 3101)

        return_receipts = request.query_params.get("response") == "receipts"
        receipts = []
        with transaction.atomic():
            for item in sanitized:
                fields = {
                    "description": item["description"],
                    "path": item["path"],
                    "source": item["source"],
                    "raw": item["raw"],
                    "allowed_tools": item["allowedTools"],
                    "license": item["license"],
                    "compatibility": item["compatibility"],
                    "gmt_deleted": None,
                }
                config, created = SkillConfig.objects.select_for_update().get_or_create(
                    space=space, name=item["name"], defaults=fields
                )
                if guard is not None:
                    conflict = guard.check(item["name"], config, created)
                    if conflict is not None:
                        transaction.set_rollback(True)
                        return error_response(
                            IMPORT_CONFLICT_MESSAGE, 3105, 409, conflict
                        )
                if not created:
                    # Use an explicit UPDATE to retain a monotonic version even
                    # if the application clock stalls or goes backwards.
                    modified = max(
                        timezone.now(), config.gmt_modified + timedelta(microseconds=1)
                    )
                    SkillConfig.objects.filter(pk=config.pk).update(
                        **fields, gmt_modified=modified
                    )
                if return_receipts:
                    receipts.append({"requestedName": item["name"], "name": config.name})
        if return_receipts:
            return success_response(receipts)
        rows = SkillConfig.objects.filter(
            space=space, gmt_deleted__isnull=True
        ).order_by("name")
        return success_response([_serialize_config(row) for row in rows])


class SkillConfigDetailView(APIView):
    """DELETE a single skill config by name (soft delete)."""

    permission_classes = [IsAuthenticated]

    def delete(self, request, space_id: str, name: str):
        return _delete_config(request, space_id, name)


def _delete_config(request, space_id: str, name: str):
    space, denied = managed_config_space(request, space_id, _check_skill_admin)
    if denied:
        return denied
    now = timezone.now()
    updated = SkillConfig.objects.filter(
        space=space,
        name=name,
        gmt_deleted__isnull=True,
    ).update(gmt_deleted=now)
    if not updated:
        return error_response("Config not found", 3104, 404)
    return success_response(None)


class SkillObservabilityView(APIView):
    """Aggregate skill calls from storage-recalled skill spans.

    The storage backend recalls candidate spans in a paginated window (native skill
    reports plus argument payloads naming a SKILL.md path); the Python scan
    below re-judges and aggregates them, replacing the per-trace collect.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, space_id: str):
        try:
            space = Space.objects.get(uuid=space_id, status=1, gmt_deleted__isnull=True)
        except Space.DoesNotExist:
            return error_response("Space not found", 3001, 404)
        denied = check_space_access_or_error(request.user, space)
        if denied:
            return denied

        from_ts = request.query_params.get("fromTimestamp", "")
        to_ts = request.query_params.get("toTimestamp", "")
        if not from_ts or not to_ts:
            return error_response("fromTimestamp and toTimestamp are required", 3101)
        agent_product = str(request.query_params.get("agent_product", "")).strip()
        source_system = request.query_params.get("source_system")
        if source_system and source_system not in {"signoz", "langfuse"}:
            return error_response("Invalid source_system", 3101)

        history_skill = request.query_params.get("history_skill")
        history_options = None
        if history_skill is not None:
            try:
                page = int(request.query_params.get("page", "1"))
                limit = int(request.query_params.get("limit", "5"))
            except (TypeError, ValueError):
                return error_response("Invalid history pagination", 3101)
            status = request.query_params.get("status", "all")
            provenance = request.query_params.get("provenance", "all")
            order = request.query_params.get("sort", "recent")
            if not history_skill.strip() or page < 1 or not 1 <= limit <= 100 or status not in {"all", "ok", "error", "unknown"} or provenance not in {"all", "inferred", "reported"} or order not in {"recent", "oldest", "duration_desc"}:
                return error_response("Invalid skill history filters", 3101)
            history_options = (page, limit, status, provenance, order)

        versions_only = history_options is not None and request.query_params.get("history_versions") == "true"
        try:
            service = get_default_trace_query_service()
            query_params = {
                "from": from_ts,
                "to": to_ts,
                "page": 1,
                "limit": MAX_SKILL_SPAN_PAGE_SIZE,
                **({"agent_product": agent_product} if agent_product else {}),
                **({"agent_uuid": request.query_params["agent_uuid"]} if request.query_params.get("agent_uuid") else {}),
            }
            scan = _collect_skill_spans(
                service,
                space=space,
                user=request.user,
                query_params=query_params,
                source_system=source_system,
            )
            spans = scan["spans"]
            if not versions_only:
                start = _skill_window_boundary(from_ts)
                end = _skill_window_boundary(to_ts)
                if start is None or end is None or start >= end:
                    return error_response("Invalid skill time boundary", 3101)
                time_window = (start, end)
                lookahead = _collect_skill_lookahead(
                    service, space=space, user=request.user, query_params=query_params,
                    source_system=source_system, end=end,
                )
                lookahead_ids = {(span["trace_id"], span["span_id"]) for span in lookahead}
                spans = [*spans, *lookahead]
                linked_reads = _collect_linked_skill_reads(
                    service, spans, space=space, user=request.user, query_params=query_params,
                    source_system=source_system, time_window=time_window, lookahead_ids=lookahead_ids,
                )
        except TraceQueryServiceError as exc:
            logger.warning("Skill trace scan failed", exc_info=True)
            return error_response(exc.message, exc.code)
        except Exception:
            logger.warning("Skill trace scan request failed", exc_info=True)
            return error_response("Failed to scan skill traces", 3111)

        if versions_only:
            calls = _skill_version_observations(spans, agent_product, history_skill)
        else:
            result = _scan_skill_window(
                _group_spans_by_trace(spans),
                agent_product,
                recent_limit=None if history_options else 200,
                summary=not history_options and request.query_params.get("view") == "summary",
                linked_reads=linked_reads,
                time_window=time_window,
                lookahead_ids=lookahead_ids,
            )
        if history_options:
            page, limit, status, provenance, order = history_options
            if not versions_only:
                skill = next((skill for skill in result["skills"] if skill["name"] == history_skill), None)
                calls = skill["recentCalls"] if skill else []
            unfiltered_total = len(calls)
            calls = [call for call in calls if (status == "all" or call["status"] == status) and (provenance == "all" or call["derived"] == (provenance == "inferred"))]
            if versions_only:
                by_version = {}
                for call in sorted(calls, key=_call_time_key):
                    by_version.setdefault(call["version"], call)
                calls = list(by_version.values())
                unfiltered_total = len(calls)
            elif order == "oldest":
                calls.sort(key=lambda call: _call_time_key(call, newest=False))
            elif order == "duration_desc":
                calls.sort(key=lambda call: (call["durationMs"] is None, -(call["durationMs"] or 0), *_call_time_key(call)))
            total = len(calls)
            return success_response({"calls": calls[(page - 1) * limit:page * limit], "page": page, "limit": limit, "total": total, "unfilteredTotal": unfiltered_total, "totalPages": max(1, math.ceil(total / limit)), "complete": True, "spanCount": _span_total(scan), "from": from_ts, "to": to_ts, "agentProduct": agent_product})
        result["overview"]["scanned"] = _span_total(scan)
        result["overview"]["availableTraces"] = len(
            {
                span["trace_id"]
                for span in [*spans, *linked_reads.values()]
                if isinstance(span.get("trace_id"), str) and span["trace_id"]
            }
        )
        return success_response(result)
