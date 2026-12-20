import hashlib
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import permutations, product
from uuid import uuid4

import requests
from django.conf import settings
from django.db import DatabaseError, transaction
from django.http import JsonResponse
from django.utils import timezone
from google.protobuf.message import DecodeError
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView

from apps.core.models.observation import PilotForwardReceipt, PilotHttpReceipt
from apps.core.services.agent_installation import active_ingest_agents
from apps.core.services.ingest_token import IngestTokenError, build_ingest_token
from apps.core.services.key_cache import key_cache
from apps.core.services.signoz_integration import current_ingest_org_id
from apps.core.trace_query.semantics.pilot import PilotTool, pilot_tool_fields
from apps.core.trace_query.semantics.usage import STANDARD
from apps.core.views.langfuse_ingest import (
    _PILOT_APP_ALIASES,
    _PILOT_APP_ID,
    _PILOT_HEADER_PREFIX,
    _lookup_basic_space_key,
    _upstream_endpoint,
    native_agent_product_filter,
    pilot_project_route,
)

logger = logging.getLogger(__name__)

_REQUESTS = {"llm.request", "gen_ai.model.request"}
_RESPONSES = {"llm.response", "gen_ai.model.response"}
_TOOL_RESULTS = {"tool.result", "gen_ai.tool.result"}
_CALL_ID_FIELDS = ("gen_ai.request.id", "gen_ai.step.id", "opencode.message.id")
_FORWARD_MAX_RECORDS = 100
_FORWARD_MAX_BYTES = 8 * 1024 * 1024
_FORWARD_TIMEOUT_SECONDS = 3
_FORWARD_BUDGET_SECONDS = 8
_PARTIAL_UNKNOWN = "collector_partial_unknown"
_OPENCODE_BUILTIN_TOOLS = {
    "apply_patch",
    "bash",
    "edit",
    "glob",
    "grep",
    "list",
    "read",
    "task",
    "todowrite",
    "webfetch",
    "write",
}
_EVENT_NAMES = {"agent.input": "user_prompt", "tool.approve": "tool_decision"}
_TEXT_FIELDS = {
    "gen_ai.session.id": "session.id",
    "gen_ai.turn.id": "gen_ai.turn.id",
    "gen_ai.step.id": "gen_ai.step.id",
    "gen_ai.request.id": "gen_ai.request.id",
    "gen_ai.request.model": "model",
    "gen_ai.provider.name": "provider",
    "gen_ai.tool.name": "tool_name",
    "gen_ai.tool.call.id": "gen_ai.tool.call.id",
    "mcp.server_id": "mcp.server_id",
    "mcp.tool_name": "mcp.tool_name",
    "error.type": "error.type",
    "error.message": "error.message",
}
_USAGE_FIELDS = {
    "input": ("input_tokens", "input_token_count"),
    "output": ("output_tokens", "output_token_count"),
    "cacheReadInput": ("cache_read_tokens", "cached_token_count"),
    "cacheWriteInput": ("cache_creation_tokens", None),
    "reasoning": ("agentic.usage.reasoning_tokens", "reasoning_token_count"),
}
_USAGE_ALIASES = {
    field: tuple(
        dict.fromkeys(
            (
                *STANDARD[field],
                *(name for name in names if name),
            )
        )
    )
    for field, names in _USAGE_FIELDS.items()
}


def _json(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def _uint(value, bits=63):
    if (
        isinstance(value, str)
        and len(value) <= 20
        and value.isascii()
        and value.isdigit()
    ):
        value = int(value)
    if type(value) is int and 0 <= value < (1 << bits):
        return value
    return None


def _http_status(entry):
    status = _uint(entry.get("http.response.status_code"))
    return status if status is not None and 100 <= status <= 599 else None


def _hex_id(value, size):
    if isinstance(value, str) and re.fullmatch(rf"[0-9a-fA-F]{{{size * 2}}}", value):
        decoded = bytes.fromhex(value)
        if any(decoded):
            return decoded
    return b""


def _attributes(target, values):
    for key, value in values.items():
        if isinstance(value, str) and value:
            target.add(key=key).value.string_value = value
        elif type(value) is int:
            target.add(key=key).value.int_value = value
        elif type(value) is float and math.isfinite(value):
            target.add(key=key).value.double_value = value


def _model_call_attributes(entries, app):
    """Match from strongest to weakest identity within a session and turn."""
    calls_by_identity = defaultdict(dict)
    for entry in entries:
        event = entry["event.name"]
        if event not in _REQUESTS and event not in _RESPONSES:
            continue
        session = entry.get("gen_ai.session.id")
        turn = entry.get("gen_ai.turn.id") or entry.get("trace_id")
        if not session or not turn:
            continue
        identity = (
            entry["event.id"],
            entry["time_unix_nano"],
            entry.get("http.response.status_code"),
        )
        for field in _CALL_ID_FIELDS:
            if value := entry.get(field):
                calls_by_identity[field, session, turn, value][identity] = entry

    matches = {}
    paired = set()
    for index, field in enumerate(_CALL_ID_FIELDS):
        for key, candidates in calls_by_identity.items():
            if key[0] != field or len(candidates) != 2:
                continue
            pair = list(candidates.values())
            if pair[0]["event.name"] in _RESPONSES:
                pair.reverse()
            start, end = pair
            if (
                start["event.name"] not in _REQUESTS
                or end["event.name"] not in _RESPONSES
            ):
                continue
            if start["event.id"] in paired or end["event.id"] in paired:
                continue
            if any(
                start.get(field)
                and end.get(field)
                and start[field] != end[field]
                for field in ("trace_id", "gen_ai.agent.id")
            ):
                continue
            # A weaker shared ID must not override a conflict in stronger IDs.
            if any(
                start.get(stronger)
                and end.get(stronger)
                and start[stronger] != end[stronger]
                for stronger in _CALL_ID_FIELDS[:index]
            ):
                continue
            started_at = int(start["time_unix_nano"])
            ended_at = int(end["time_unix_nano"])
            if ended_at <= started_at:
                continue
            fields = {
                "duration_ms": (ended_at - started_at) / 1_000_000,
                "pilot.operation.started_at_unix_nano": str(started_at),
                "pilot.operation.ended_at_unix_nano": str(ended_at),
            }
            target = start if app == "codex" else end
            if _http_status(target) is None:
                status = _http_status(end)
                if status is not None:
                    fields["http.response.status_code"] = status
            matches[target["event.id"]] = fields
            paired.update((start["event.id"], end["event.id"]))
    return matches


def _turn_call_attributes(entries):
    """Attach an elapsed interval to the closing event, never to a model/tool duration."""
    boundaries = defaultdict(lambda: (set(), set()))
    for entry in entries:
        session, turn = entry.get("gen_ai.session.id"), entry.get("gen_ai.turn.id")
        if not session or not turn:
            continue
        is_start = entry.get("gen_ai.turn.start") == "true"
        is_end = entry.get("gen_ai.turn.end") == "true"
        if not is_start and not is_end:
            continue
        starts, ends = boundaries[session, turn]
        if is_start:
            starts.add(entry["time_unix_nano"])
        if is_end:
            ends.add((entry["event.id"], entry["time_unix_nano"]))
    intervals = {}
    for starts, ends in boundaries.values():
        if len(starts) != 1 or len(ends) != 1:
            continue
        start = int(next(iter(starts)))
        event_id, end_text = next(iter(ends))
        end = int(end_text)
        if end > start:
            intervals[event_id] = {
                "pilot.turn.started_at_unix_nano": str(start),
                "pilot.turn.ended_at_unix_nano": str(end),
                "pilot.turn.elapsed_ms": (end - start) / 1_000_000,
            }
    return intervals


def _tool_call_attributes(entries, *, project=None, require_evidence=False):
    results = [entry for entry in entries if entry["event.name"] in _TOOL_RESULTS]
    if not results:
        return {}
    counts = Counter(entry["event.id"] for entry in entries)
    tools = []
    for entry in results:
        end = int(entry["time_unix_nano"])
        duration = _uint(entry.get("gen_ai.tool.call.duration"))
        start = end - (duration or 0) * 1_000_000
        tools.append(PilotTool(entry, _hex_id(entry.get("trace_id"), 16), start, end))
    tool_fields = pilot_tool_fields(tools, project=project, require_evidence=require_evidence)
    return {
        entry["event.id"]: fields
        for entry, fields in zip(results, tool_fields, strict=True)
        if counts[entry["event.id"]] == 1
    }


def _uid(project, app, entry):
    return hashlib.sha256(_json([*project, app, entry["event.id"]]).encode()).hexdigest()


@dataclass
class _Claims:
    lease: datetime
    context: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    fresh: set = field(default_factory=set)
    unresolved: dict = field(default_factory=dict)
    repair: dict = field(default_factory=dict)
    copies: Counter = field(default_factory=Counter)
    replayed: int = 0
    busy: int = 0

    def begin(self, uids):
        attempt = uuid4()
        with transaction.atomic():
            updated = PilotHttpReceipt.objects.filter(
                pk__in=uids, lease_until=self.lease, lease_until__gt=timezone.now(),
                attempt__isnull=True,
            ).update(attempt=attempt)
            if updated != len(uids):
                transaction.set_rollback(True)
                return None
        return attempt

    def finish(self, uids, *, attempt=None, delivered=False, unsent=False,
               partial_unknown=False, permanently_rejected=False):
        owned = PilotHttpReceipt.objects.filter(pk__in=uids, lease_until=self.lease, attempt=attempt)
        if unsent:
            owned.filter(pk__in=self.fresh.intersection(uids)).delete()
        return owned.update(
            delivered=delivered,
            evidence_pending=delivered,
            attempt=attempt if partial_unknown else None,
            partial_unknown=partial_unknown,
            permanently_rejected=permanently_rejected,
            lease_until=None if delivered or partial_unknown or permanently_rejected else timezone.now(),
        )


def _legacy_topic_forms(entry):
    raw = _json(entry)
    yield raw
    budget = min(720, 1024 * 1024 // len(raw))
    if budget < 2:
        return
    objects = []
    stack = [entry]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            if len(value) > 1:
                for factor in range(2, len(value) + 1):
                    budget //= factor
                    if not budget:
                        return
                objects.append(value)
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)

    def ordered(value):
        if isinstance(value, dict):
            return {key: ordered(value[key]) for key in keys.get(id(value), value)}
        if isinstance(value, list):
            return [ordered(item) for item in value]
        return value

    orders = product(*(permutations(obj) for obj in objects))
    next(orders)
    for order in orders:
        keys = {id(obj): fields for obj, fields in zip(objects, order, strict=True)}
        yield _json(ordered(entry))


def _legacy_receipts(events, project, topic):
    active = PilotForwardReceipt.objects.filter(expires_at__gt=timezone.now())
    if topic and not active.exists():
        return {}
    keys = {}
    for uid, _, entry in events:
        values = _legacy_topic_forms(entry) if topic else (entry["event.id"],)
        for value in values:
            seed = [str(project[1]), "topic" if topic else "event", value]
            keys[hashlib.sha256(_json(seed).encode()).hexdigest()] = uid
    states = {}
    for key, row in active.in_bulk(keys).items():
        uid = keys[key]
        if states.get(uid) != PilotForwardReceipt.State.SETTLED:
            states[uid] = row.state
    return states


def _claim_events(group, project, app, topic, rejected):
    candidates = {}
    events = []
    for entry in group:
        uid = _uid(project, app, entry)
        content = entry if topic else {
            key: value for key, value in entry.items() if key != "observed_time_unix_nano"
        }
        canonical = json.dumps([bool(topic), content], sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        candidates.setdefault(uid, PilotHttpReceipt(uid=uid, digest=digest))
        events.append((uid, digest, entry))

    with transaction.atomic():
        receipts = PilotHttpReceipt.objects
        for uid, state in _legacy_receipts(events, project, topic).items():
            if state == PilotForwardReceipt.State.SETTLED:
                candidates[uid].delivered = True
            else:
                del candidates[uid]
        receipts.bulk_create([candidates[key] for key in sorted(candidates)], ignore_conflicts=True)
        rows = receipts.select_for_update().order_by("uid").in_bulk(candidates)
        now = timezone.now()
        claims = _Claims(now + timedelta(seconds=3 * _FORWARD_BUDGET_SECONDS))
        for uid, digest, entry in events:
            if uid not in rows:
                claims.busy += 1
                continue
            row = rows[uid]
            if row.digest != digest:
                rejected[app, "event_id_conflict"] += 1
                continue
            if row.permanently_rejected:
                rejected[app, "collector_rejected_records"] += 1
                continue
            if not row.partial_unknown and row.lease_until and row.lease_until > now:
                claims.busy += 1
                continue
            claims.context.setdefault(uid, entry)
            if row.partial_unknown:
                rejected[app, _PARTIAL_UNKNOWN] += 1
                claims.unresolved[uid] = (entry["event.id"], row.attempt)
            elif row.delivered:
                claims.replayed += 1
                if row.evidence_pending:
                    claims.repair[uid] = entry
            elif row.attempt:
                receipts.filter(pk=uid).update(partial_unknown=True, lease_until=None)
                claims.unresolved[uid] = (entry["event.id"], row.attempt)
                rejected[app, _PARTIAL_UNKNOWN] += 1
            else:
                if row.lease_until is None:
                    claims.fresh.add(uid)
                claims.pending.setdefault(uid, entry)
                claims.copies[uid] += 1
        receipts.filter(pk__in=claims.pending).update(lease_until=claims.lease)
    return claims


def _log_record(
    records, entry, *, project, product_filter, app, topic, call_attributes
):
    codex = app == "codex"
    event = "pilot.raw" if topic else entry["event.name"]
    name = event if topic else _EVENT_NAMES.get(event, f"pilot.{event}")
    raw = _json(entry) if topic else None
    fields = {
        "pilot.event.name": event,
        "event.id": entry["event.id"],
        "log.record.uid": _uid(project, app, entry),
        "product": product_filter,
    }
    if topic:
        fields["pilot.raw_event"] = raw
        fields["pilot.topic"] = topic
    else:
        for source, target in _TEXT_FIELDS.items():
            fields[target] = entry.get(source)
        for boundary in ("gen_ai.turn.start", "gen_ai.turn.end"):
            if entry.get(boundary) == "true":
                fields[boundary] = "true"
        fields.update(call_attributes.get(entry["event.id"], {}))
        if event in _REQUESTS or event in _RESPONSES:
            status = _http_status(entry)
            if status is not None:
                fields["http.response.status_code"] = status
            if event in (_REQUESTS if codex else _RESPONSES):
                fields["pilot.duration_state"] = (
                    "measured" if "duration_ms" in fields else "unknown"
                )
        if event in _REQUESTS and codex:
            name = "api_request"
        elif event in _RESPONSES:
            if codex:
                name = "sse_event"
                fields["event.kind"] = (
                    "response.failed"
                    if entry.get("error.type")
                    else "response.completed"
                )
            else:
                # Common dashboards filter their model and usage panels to
                # api_request rows. The response is the single counted call;
                # its matching request remains available as a separate event.
                name = "api_request"
            fields["model"] = entry.get("gen_ai.response.model") or fields["model"]
            for field, names in _USAGE_FIELDS.items():
                count = next(
                    (
                        value
                        for key in _USAGE_ALIASES[field]
                        if (value := _uint(entry.get(key))) is not None
                    ),
                    None,
                )
                if count is not None:
                    fields[STANDARD[field][0]] = count
                    fields[names[1] if codex and names[1] else names[0]] = count
            if app == "claude-code" and "input_tokens" in fields:
                # Claude's existing dashboard adds cache usage to its legacy
                # input_tokens field. Pilot's canonical input already includes it.
                cached = fields.get("cache_read_tokens", 0) + fields.get(
                    "cache_creation_tokens", 0
                )
                if cached <= fields["input_tokens"]:
                    fields["input_tokens"] -= cached
        elif event in _TOOL_RESULTS:
            name = "tool_result"
            duration = _uint(entry.get("gen_ai.tool.call.duration"))
            fields["duration_ms"] = duration
            fields["pilot.duration_state"] = (
                "measured" if duration is not None else "unknown"
            )
            ended_at = int(entry["time_unix_nano"])
            if duration is not None and duration * 1_000_000 <= ended_at:
                fields["pilot.operation.started_at_unix_nano"] = str(
                    ended_at - duration * 1_000_000
                )
                fields["pilot.operation.ended_at_unix_nano"] = str(ended_at)
            tool_type = (
                fields.get("agentic.tool.type")
                or entry.get("agentic.tool.type")
                or entry.get("gen_ai.tool.type")
                or ""
            ).strip().lower()
            tool_name = fields.get("tool_name") or ""
            if not tool_type or tool_type == "unknown":
                if tool_name.startswith("mcp__") or (
                    fields.get("mcp.server_id") and fields.get("mcp.tool_name")
                ):
                    tool_type = "mcp"
                elif app == "opencode" and tool_name in _OPENCODE_BUILTIN_TOOLS:
                    tool_type = "builtin"
            if tool_type == "built-in":
                tool_type = "builtin"
            fields["agentic.tool.type"] = tool_type or "unknown"
        if event == "tool.approve" and entry.get("gen_ai.guardrail.action") in (
            "allow",
            "block",
        ):
            fields["decision"] = entry["gen_ai.guardrail.action"]
        if codex and name in {
            "api_request",
            "sse_event",
            "tool_result",
            "tool_decision",
            "user_prompt",
        }:
            name = f"codex.{name}"
    fields["event.name"] = name

    record = records.add()
    record.time_unix_nano = _uint(entry.get("time_unix_nano"), 64) or 0
    observed = _uint(entry.get("observed_time_unix_nano"), 64)
    record.observed_time_unix_nano = observed or (time.time_ns() if topic else 0)
    record.trace_id = _hex_id(entry.get("trace_id"), 16)
    record.span_id = _hex_id(entry.get("span_id"), 8)
    record.body.string_value = name
    _attributes(record.attributes, fields)


def _export_batch(entries, *, project, product_filter, app, topic, call_attributes):
    request = ExportLogsServiceRequest()
    # One resource per distinct host/service combination; the gateway stamps
    # organization and user independently of Pilot's original identity fields.
    scopes = {}
    for entry in entries:
        dimensions = tuple(
            entry.get(key) if isinstance(entry.get(key), str) else ""
            for key in (
                "service.name",
                "host.name",
                "host.ip",
                "gen_ai.agent.name",
                "gen_ai.agent.id",
            )
        )
        if dimensions not in scopes:
            service, host, ip, agent_name, agent_instance = dimensions
            resource = request.resource_logs.add()
            _attributes(
                resource.resource.attributes,
                {
                    "service.name": service or f"loongsuite-pilot-{app}",
                    "ant.agent.product": product_filter,
                    "host.name": host,
                    "host.ip": ip,
                    "gen_ai.agent.name": agent_name,
                    "gen_ai.agent.id": agent_instance,
                },
            )
            scopes[dimensions] = resource.scope_logs.add()
            scopes[dimensions].scope.name = "loongsuite-pilot.http"
        _log_record(
            scopes[dimensions].log_records,
            entry,
            project=project,
            product_filter=product_filter,
            app=app,
            topic=topic,
            call_attributes=call_attributes,
        )
    return request


def _parse_batch(request):
    if request.content_type != "application/json":
        raise ValueError("expected Pilot HTTP JSON")
    if request.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise ValueError("unsupported content encoding")
    length = request.META.get("CONTENT_LENGTH", "")
    limit = settings.AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES
    if not length.isdecimal() or len(length) > 12 or int(length) > limit:
        raise OverflowError
    body = request.stream.read(int(length))
    if len(body) != int(length):
        raise ValueError("incomplete Pilot request")
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("expected a Pilot HTTP object")
    # Reject non-JSON numbers and unpaired surrogates before building protobufs.
    json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    topic = payload.get("topic")
    if "entries" not in payload and isinstance(topic, str) and 0 < len(topic) <= 255:
        event_id = payload.get("event.id")
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 255:
            raise ValueError("invalid Pilot topic event identity")
        return [payload], topic
    entries = payload.get("entries")
    if set(payload) != {"entries"} or not isinstance(entries, list) or not entries:
        raise ValueError("expected a nonempty Pilot entries array")
    for entry in entries:
        if not isinstance(entry, dict) or any(
            not isinstance(value, str) for value in entry.values()
        ):
            raise ValueError("expected string-valued Pilot event fields")
        if not all(
            entry.get(key, "").strip() and len(entry[key]) <= 255
            for key in ("event.id", "event.name")
        ):
            raise ValueError("Pilot event identity is missing or too long")
        if not _uint(entry.get("time_unix_nano"), 64):
            raise ValueError("invalid Pilot event timestamp")
    return entries, None


def _chunks(entries, **kwargs):
    payload = _export_batch(entries, **kwargs)
    if payload.ByteSize() <= _FORWARD_MAX_BYTES or len(entries) == 1:
        yield entries, payload
    else:
        middle = len(entries) // 2
        yield from _chunks(entries[:middle], **kwargs)
        yield from _chunks(entries[middle:], **kwargs)


def _prepare_chunks(claims, project, app, topic, product_filter, rejected):
    while claims.pending:
        group = list(claims.pending.values())
        with transaction.atomic():
            attributes = {}
            if not topic:
                context = claims.context.values()
                attributes = _model_call_attributes(context, app)
                attributes.update(_tool_call_attributes(group, project=project))
                for event_id, fields in _turn_call_attributes(context).items():
                    attributes.setdefault(event_id, {}).update(fields)
            chunks = []
            oversized = []
            for offset in range(0, len(group), _FORWARD_MAX_RECORDS):
                for chunk, payload in _chunks(
                    group[offset : offset + _FORWARD_MAX_RECORDS],
                    project=project, product_filter=product_filter, app=app,
                    topic=topic, call_attributes=attributes,
                ):
                    uids = [_uid(project, app, entry) for entry in chunk]
                    if payload.ByteSize() > _FORWARD_MAX_BYTES:
                        oversized.extend(uids)
                    else:
                        chunks.append((uids, payload))
            transaction.set_rollback(True)
        if not oversized:
            return chunks
        claims.finish(oversized, unsent=True)
        for uid in oversized:
            del claims.context[uid], claims.pending[uid]
            rejected[app, "event_too_large"] += claims.copies.pop(uid)
    return []


def _repair_evidence(entries, project, topic):
    if not entries:
        return 0
    try:
        with transaction.atomic():
            rows = PilotHttpReceipt.objects.select_for_update().filter(
                pk__in=entries, delivered=True, evidence_pending=True
            ).order_by("uid")
            pending = list(rows.values_list("pk", flat=True))
            if pending and not topic:
                _tool_call_attributes(
                    [entries[uid] for uid in pending], project=project, require_evidence=True
                )
            if pending:
                rows.update(evidence_pending=False)
    except DatabaseError:
        logger.exception("Pilot HTTP delivery confirmed; evidence repair pending")
        return len(entries)
    return 0


def _forward_logs(endpoint, token, payload, deadline):
    body = payload.SerializeToString()
    for _ in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            response = requests.post(
                endpoint,
                data=body,
                timeout=min(_FORWARD_TIMEOUT_SECONDS, remaining),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/x-protobuf",
                },
                allow_redirects=False,
            )
            if 200 <= response.status_code < 300:
                receipt = ExportLogsServiceResponse.FromString(response.content)
                refused = receipt.partial_success.rejected_log_records
                if not refused:
                    return None
                total = sum(
                    len(scope.log_records)
                    for resource in payload.resource_logs for scope in resource.scope_logs
                )
                if refused < 0 or refused > total:
                    logger.warning("Pilot HTTP collector returned out-of-range rejected_log_records=%s", refused)
                return "permanent_rejection" if refused == total else _PARTIAL_UNKNOWN
            if response.status_code >= 500:
                return _PARTIAL_UNKNOWN
            if response.status_code != 429:
                return "permanent_rejection"
        except (requests.RequestException, DecodeError):
            return _PARTIAL_UNKNOWN
    return "upstream_unavailable"


class PilotHttpIngestView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        route_headers = [
            name.lower().removeprefix(_PILOT_HEADER_PREFIX)
            for name in request.headers
            if name.lower().startswith(_PILOT_HEADER_PREFIX)
        ]
        if not route_headers or request.headers.get("Authorization"):
            return JsonResponse(
                {"message": "Pilot project route credentials required"}, status=401
            )
        try:
            entries, topic = _parse_batch(request)
        except OverflowError:
            return JsonResponse({"message": "Pilot request exceeds ingestion limit"}, status=413)
        except (ValueError, RecursionError):
            return JsonResponse({"message": "invalid Pilot HTTP payload"}, status=400)

        groups = defaultdict(list)
        rejected = Counter()
        for entry in entries:
            app = entry.get("gen_ai.agent.type") or entry.get("agent.type")
            if not app and topic and len(route_headers) == 1:
                app = route_headers[0]
            if (
                not isinstance(app, str)
                or len(app) > 80
                or not _PILOT_APP_ID.fullmatch(app)
            ):
                rejected["", "invalid_application"] += 1
                continue
            groups[_PILOT_APP_ALIASES.get(app, app)].append(entry)

        endpoint = _upstream_endpoint("logs")
        if not endpoint:
            return JsonResponse(
                {"message": "OTLP ingest endpoint is not configured"}, status=503
            )

        authenticated = False
        unresolved = []
        evidence_pending = 0
        accepted = 0
        retryable = 0
        deadline = time.monotonic() + _FORWARD_BUDGET_SECONDS
        for app, group in groups.items():
            route_app, authorization = pilot_project_route(request.headers, app)
            if not authorization:
                rejected[app, "missing_route"] += len(group)
                continue
            agent_uuid, space_key = _lookup_basic_space_key(authorization)
            if space_key is None:
                rejected[app, "invalid_credential"] += len(group)
                continue
            authenticated = True
            agent = (
                active_ingest_agents(space_key.space).filter(uuid=agent_uuid).first()
            )
            if agent is None or not space_key.permits_ingest_agent(agent):
                rejected[app, "inactive_or_unauthorized_project"] += len(group)
                continue
            guide = agent.agent_type.config_guide
            pilot = guide.get("pilot") if isinstance(guide, dict) else None
            if not isinstance(pilot, dict) or pilot.get("agent_id") != route_app:
                rejected[app, "application_mismatch"] += len(group)
                continue
            product_filter = native_agent_product_filter(agent)
            if not product_filter:
                retryable += len(group)
                continue
            try:
                token, _ = build_ingest_token(
                    space_uuid=space_key.space.uuid,
                    org_id=current_ingest_org_id(),
                    subject_id=agent.observation_subject_binding.subject_id,
                    key_id=space_key.key_alias or str(space_key.id),
                    agent_uuid=agent.uuid,
                    agent_product=agent.agent_product,
                    ttl_seconds=settings.AIVISION_INGEST_TOKEN_TTL_SECONDS,
                    forwarded_by_backend=True,
                )
            except IngestTokenError:
                logger.exception("Failed to mint Pilot HTTP ingest token")
                retryable += len(group)
                continue
            key_cache.mark_space_key_used(space_key.id)
            project = (str(space_key.space.uuid), str(agent.uuid))
            try:
                claims = _claim_events(group, project, app, topic, rejected)
            except DatabaseError:
                logger.exception("Could not claim Pilot HTTP receipts")
                retryable += len(group)
                continue
            accepted += claims.replayed
            retryable += claims.busy
            evidence_pending += _repair_evidence(claims.repair, project, topic)
            for uids, payload in _prepare_chunks(
                claims, project, app, topic, product_filter, rejected
            ):
                if time.monotonic() >= deadline:
                    retryable += sum(claims.copies.values())
                    claims.finish(claims.copies, unsent=True)
                    break
                count = sum(claims.copies.pop(uid) for uid in uids)
                try:
                    attempt = claims.begin(uids)
                    if not attempt:
                        retryable += count
                        continue
                    outcome = _forward_logs(endpoint, token, payload, deadline)
                    updated = claims.finish(
                        uids, attempt=attempt, delivered=outcome is None,
                        partial_unknown=outcome == _PARTIAL_UNKNOWN,
                        permanently_rejected=outcome == "permanent_rejection",
                    )
                except DatabaseError:
                    logger.exception("Could not persist Pilot HTTP delivery state")
                    retryable += count + sum(claims.copies.values())
                    if claims.copies:
                        try:
                            claims.finish(claims.copies, unsent=True)
                        except DatabaseError:
                            logger.exception("Could not release unsent Pilot HTTP receipts")
                    break
                if updated != len(uids):
                    retryable += count
                    continue
                if outcome is None:
                    evidence_pending += _repair_evidence(
                        {uid: claims.pending[uid] for uid in uids}, project, topic
                    )
                    accepted += count
                elif outcome == "permanent_rejection":
                    rejected[app, "collector_rejected_records"] += count
                elif outcome == _PARTIAL_UNKNOWN:
                    for uid in uids:
                        claims.unresolved[uid] = (claims.pending[uid]["event.id"], attempt)
                    rejected[app, outcome] += count
                else:
                    retryable += count
            unresolved.extend(
                {"app": app, "event.id": event_id, "uid": uid, "attempt": str(attempt)}
                for uid, (event_id, attempt) in claims.unresolved.items()
            )

        if not authenticated:
            return JsonResponse(
                {"message": "invalid Pilot project credential"}, status=401
            )
        receipt = {"accepted": accepted}
        if evidence_pending:
            receipt["evidence_pending"] = evidence_pending
        if unresolved:
            receipt["unresolved"] = unresolved
        if rejected:
            receipt["rejected"] = [
                {"app": app, "reason": reason, "count": count}
                for (app, reason), count in rejected.items()
            ]
            logger.warning(
                "Pilot HTTP rejected route or events: %s", receipt["rejected"]
            )
        if retryable:
            receipt["retryable"] = retryable
            logger.warning("Pilot HTTP collector did not confirm %s records", retryable)
        if retryable or unresolved or evidence_pending:
            return JsonResponse(receipt, status=503, headers={"Retry-After": "5"})
        return JsonResponse(receipt)
