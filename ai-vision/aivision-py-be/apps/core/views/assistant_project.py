"""Browser ingestion, filtered project overview and private owner feedback."""

import re
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from ..models import TraceAssistantTrace
from ..permissions.constants import SPACE_SETTINGS_MANAGE, TELEMETRY_TRACE_READ
from ..permissions.space import require_space_permission
from ..services.assistant_project import (
    RETENTION_DAYS,
    SERVER_STATES,
    STATES,
    STEPS,
    UNAVAILABLE_SUMMARY_Q,
    VERIFIED_ANSWER_Q,
    WITHHELD_SUMMARY_Q,
    project_item,
    record_browser_turn,
    valid_browser_event,
    valid_id,
)
from .common import error_response, success_response

_PAGE_SIZE = 25
_RATINGS = {"helpful": True, "unhelpful": False, "unrated": None}


def _context(request, space_id, *, lock=False):
    return require_space_permission(
        user=request.user, space_id=space_id, permission=TELEMETRY_TRACE_READ, lock=lock
    )


def _private(data):
    response = success_response(data)
    response["Cache-Control"] = "private, no-store"
    return response


def _visible(ctx, *, days=RETENTION_DAYS, owner_only=False):
    traces = TraceAssistantTrace.objects.filter(
        space=ctx.space, gmt_create__gte=timezone.now() - timedelta(days=days)
    )
    if owner_only or SPACE_SETTINGS_MANAGE not in ctx.permissions:
        traces = traces.filter(user=ctx.user)
    return traces


def _filters(query):
    if not query.keys() <= {
        "page",
        "days",
        "mode",
        "rating",
        "state",
        "verdict",
        "session_id",
    }:
        return None
    if any(len(values) != 1 for _, values in query.lists()):
        return None
    if not re.fullmatch("[1-9][0-9]{0,8}", query.get("page", "1")):
        return None
    if query.get("days", "7") not in ("1", "7", "30"):
        return None
    filters = {}
    for name, allowed in (("mode", STEPS), ("state", STATES)):
        if name in query:
            if query[name] not in allowed:
                return None
            filters[name] = query[name]
    if "verdict" in query:
        if query["verdict"] not in SERVER_STATES:
            return None
        filters["server_state"] = query["verdict"]
    if "rating" in query:
        if query["rating"] not in _RATINGS:
            return None
        filters["helpful"] = _RATINGS[query["rating"]]
    if "session_id" in query:
        if not valid_id(query["session_id"]):
            return None
        filters["session_id"] = query["session_id"]
    return filters


class _ProjectView(APIView):
    throttle_classes = [ScopedRateThrottle]

    @property
    def throttle_scope(self):
        return "ava_trace_write" if self.request.method in ("POST", "PATCH") else None


class AssistantProjectView(_ProjectView):
    def get(self, request, space_id):
        ctx = _context(request, space_id)
        query = request.query_params
        filters = _filters(query)
        if filters is None:
            return error_response("Invalid AVA project filters", 4220, status=422)
        page = int(query.get("page", "1"))
        start = (page - 1) * _PAGE_SIZE
        traces = _visible(ctx, days=int(query.get("days", "7"))).filter(**filters)
        counts = traces.aggregate(
            **{state: Count("id", filter=Q(state=state)) for state in STATES},
            helpful_count=Count("id", filter=Q(helpful=True)),
            unhelpful=Count("id", filter=Q(helpful=False)),
            **{
                f"verdict_{state}": Count("id", filter=Q(server_state=state))
                for state in SERVER_STATES
            },
            verified_answers=Count("id", filter=VERIFIED_ANSWER_Q),
            verified_with_negative_verdict=Count(
                "id", filter=VERIFIED_ANSWER_Q & Q(server_state="insufficient")
            ),
            withheld=Count("id", filter=WITHHELD_SUMMARY_Q),
            unavailable=Count("id", filter=UNAVAILABLE_SUMMARY_Q),
        )
        summary = {
            **{state: counts[state] for state in STATES},
            "helpful": counts["helpful_count"],
            "unhelpful": counts["unhelpful"],
        }
        verdicts = {
            **{state: counts[f"verdict_{state}"] for state in SERVER_STATES},
            "verified_answers": counts["verified_answers"],
            "verified_with_negative_verdict": counts["verified_with_negative_verdict"],
            "withheld": counts["withheld"],
            "unavailable": counts["unavailable"],
        }
        stop = start + _PAGE_SIZE
        return _private(
            {
                "project": "ava",
                "space_wide": SPACE_SETTINGS_MANAGE in ctx.permissions,
                "page": page,
                "total": sum(summary[state] for state in STATES),
                "summary": summary,
                "verdicts": verdicts,
                "items": [
                    project_item(trace, ctx.user) for trace in traces[start:stop]
                ],
            }
        )

    def post(self, request, space_id):
        ctx = _context(request, space_id)
        if not valid_browser_event(request.data):
            return error_response("Invalid AVA trace", 4220, status=422)
        if not record_browser_turn(ctx, request.data):
            return error_response("AVA trace identifier unavailable", 4090, status=409)
        return _private({"trace_id": request.data["trace_id"]})


class AssistantProjectTraceView(_ProjectView):
    def get(self, request, space_id, trace_id):
        ctx = _context(request, space_id)
        trace = (
            _visible(ctx).filter(trace_id=trace_id).first()
            if valid_id(trace_id)
            else None
        )
        if trace is None:
            return error_response("AVA trace not found", 4040, status=404)
        return _private(project_item(trace, ctx.user))

    @transaction.atomic
    def patch(self, request, space_id, trace_id):
        ctx = _context(request, space_id, lock=True)
        data = request.data
        if not (
            isinstance(data, dict)
            and data.keys() == {"helpful"}
            and (data["helpful"] is None or type(data["helpful"]) is bool)
        ):
            return error_response("Invalid AVA trace feedback", 4220, status=422)
        trace = (
            _visible(ctx, owner_only=True)
            .select_for_update()
            .filter(trace_id=trace_id)
            .first()
            if valid_id(trace_id)
            else None
        )
        if trace is None:
            return error_response("AVA trace not found", 4040, status=404)
        trace.helpful = data["helpful"]
        trace.save(update_fields=["helpful", "gmt_modified"])
        return _private(project_item(trace, ctx.user))
