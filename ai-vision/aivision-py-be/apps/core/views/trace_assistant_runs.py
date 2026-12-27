"""Explicit, owner-only saves. Inference and trace reads never write this table."""

import re

from django.db import transaction
from rest_framework.views import APIView

from ..models import DataSource, TraceAssistantRun
from ..permissions.constants import TELEMETRY_TRACE_READ
from ..permissions.space import SpaceAuthorizationError, require_space_permission
from ..services.agent_routing import resolve_space_agent_for_query
from ..trace_query.routing import TRACE_QUERY_ACTIVE_AGENT_STATUSES
from .common import error_response, success_response

_LIMIT = 40
_FIELDS = (
    "scope",
    "mode",
    "state",
    "question",
    "answer",
    "total_rows",
    "citation_count",
    "elapsed_ms",
)
# The client supplies free text. Block common accidental copies of credentials
# and record identifiers, even when the fields themselves are allowed.
_PRIVATE_TEXT = re.compile(
    r"[\x00\ud800-\udfff]"
    r"|(?<![a-f0-9])(?:[a-f0-9]{16}|[a-f0-9]{32}|[a-f0-9]{64}|"
    r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})(?![a-f0-9])"
    r"|\b(?:sk-|pk-lf-|gh[pousr]_|github_pat_)[a-z0-9_-]{6,}"
    r"|\b(?:bearer|basic)\s+[a-z0-9._+/=-]{8,}"
    r"|\beyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+"
    r"|data:[^\s,]{0,100};base64,"
    r"|(?:api[ _-]?key|password|secret|(?:access|refresh)[ _-]?token|"
    r"(?:trace|span|observation|session)[ _-]?id)['\"]?\s*[:=：]"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.IGNORECASE,
)


def _valid_text(value, limit):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and value.strip()
        and not _PRIVATE_TEXT.search(value)
    )


def _valid_run(data):
    # The page omits both question and answer for excerpt turns. Also require
    # an explicit declaration here. This cannot authenticate arbitrary prose.
    return (
        isinstance(data, dict)
        and data.keys() == {*_FIELDS, "attached"}
        and data["attached"] is False
        and data["scope"] in ("traces", "spans", "session")
        and data["mode"] in ("local", "model")
        and data["state"] in ("answered", "insufficient")
        and _valid_text(data["question"], 1000)
        and _valid_text(data["answer"], 4000)
        and type(data["total_rows"]) is int
        and 1 <= data["total_rows"] < 2**53
        and type(data["citation_count"]) is int
        and 0 <= data["citation_count"] <= min(100, data["total_rows"])
        and type(data["elapsed_ms"]) is int
        and 0 <= data["elapsed_ms"] < 2**31
    )


def _owner(request, space_id, agent_uuid, source):
    ctx = require_space_permission(
        user=request.user,
        space_id=space_id,
        permission=TELEMETRY_TRACE_READ,
        lock=request.method in ("POST", "PATCH", "DELETE"),
    )
    agent = resolve_space_agent_for_query(
        ctx.space,
        None,
        agent_uuid=agent_uuid,
        active_statuses=TRACE_QUERY_ACTIVE_AGENT_STATUSES,
    )
    if not agent or source not in ("signoz", "langfuse"):
        raise SpaceAuthorizationError("TRACE_ROUTE_NOT_FOUND", status=404)
    # Use the exact enabled data source, without loading any credentials.
    datasource_id = (
        DataSource.objects.filter(
            agent_type_id=agent.agent_type_id,
            source_system=source,
            datasource_type="traces",
            enabled=1,
            gmt_deleted__isnull=True,
        )
        .values_list("id", flat=True)
        .first()
    )
    if datasource_id is None:
        raise SpaceAuthorizationError("TRACE_ROUTE_NOT_FOUND", status=404)
    return {
        "user": ctx.user,
        "space": ctx.space,
        "agent": agent,
        "datasource_id": datasource_id,
    }


def _item(run):
    return {
        "uuid": run.uuid,
        "created_at": run.gmt_create.isoformat(),
        "helpful": run.helpful,
        **{field: getattr(run, field) for field in _FIELDS},
    }


def _private(data):
    response = success_response(data)
    response["Cache-Control"] = "private, no-store"
    return response


class TraceAssistantRunListView(APIView):
    def get(self, request, **route):
        runs = TraceAssistantRun.objects.filter(**_owner(request, **route))
        return _private(
            {"items": [_item(run) for run in runs[:_LIMIT]], "limit": _LIMIT}
        )

    @transaction.atomic
    def post(self, request, **route):
        # Serialize saves on the membership even when no runs exist yet.
        owner = _owner(request, **route)
        data = request.data
        if not _valid_run(data):
            return error_response(
                "Invalid or sensitive assistant run", 4220, status=422
            )
        if TraceAssistantRun.objects.filter(**owner).count() >= _LIMIT:
            return error_response(
                "Saved assistant run limit reached",
                4090,
                status=409,
                data={"error_key": "TRACE_ASSISTANT_LIMIT_REACHED", "limit": _LIMIT},
            )
        run = TraceAssistantRun.objects.create(
            **owner, **{field: data[field] for field in _FIELDS}
        )
        return _private(_item(run))


class TraceAssistantRunDetailView(APIView):
    @transaction.atomic
    def patch(self, request, run_uuid, **route):
        owner = _owner(request, **route)
        data = request.data
        if (
            not isinstance(data, dict)
            or data.keys() != {"helpful"}
            or (data["helpful"] is not None and type(data["helpful"]) is not bool)
        ):
            return error_response("Invalid assistant feedback", 4220, status=422)
        run = TraceAssistantRun.objects.filter(uuid=run_uuid, **owner).first()
        if run is None:
            return error_response("Assistant run not found", 4040, status=404)
        run.helpful = data["helpful"]
        run.save(update_fields=["helpful", "gmt_modified"])
        return _private(_item(run))

    @transaction.atomic
    def delete(self, request, run_uuid, **route):
        owner = _owner(request, **route)
        count, _ = TraceAssistantRun.objects.filter(uuid=run_uuid, **owner).delete()
        if not count:
            return error_response("Assistant run not found", 4040, status=404)
        return _private({})
