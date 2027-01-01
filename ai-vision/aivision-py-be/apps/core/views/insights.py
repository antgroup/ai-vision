"""Private Insight reports under a Space and a specific Agent instance."""

import re

from django.db import transaction
from rest_framework.views import APIView

from apps.core.models import Insight
from apps.core.services.insight_source import MAX_SAMPLE_SIZE
from apps.core.services.insights import (
    InsightError,
    atomic_insight_snapshot,
    authorize,
    calendar_window,
    change_state,
)

from .common import error_response, success_response

PAGE_SIZE = 20
RUN_PAGE_SIZE = 10
DISPLAY_LIMIT = 1000
FIELDS = (
    "uuid",
    "question",
    "direction",
    "model_connection_uuid",
    "node_model_connections",
    "interval_minutes",
    "days",
    "period",
    "time_zone",
    "window_start_ms",
    "window_end_ms",
    "sample_size",
    "errors_only",
    "record_execution",
    "investigate",
    "state",
    "error",
    "through_ms",
    "matched",
    "sampled",
    "analyzed",
    "summary",
    "summary_at",
    "gmt_create",
)


def _connection_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value)


def _config(body):
    fields = {
        "question",
        "model_connection_uuid",
        "interval_minutes",
        "days",
        "sample_size",
        "errors_only",
    }
    if (
        not isinstance(body, dict)
        or set(body)
        - {
            "direction",
            "record_execution",
            "investigate",
            "period",
            "time_zone",
            "node_model_connections",
        }
        != fields
        or body.get("direction", Insight.Direction.USAGE)
        not in Insight.Direction.values
        or not isinstance(body["question"], str)
        or not 1 <= len(body["question"].strip()) <= 500
        or "\x00" in body["question"]
        or not _connection_id(body["model_connection_uuid"])
        or (
            body["interval_minutes"] is not None
            and (
                type(body["interval_minutes"]) is not int
                or body["interval_minutes"] not in (15, 60, 1440)
            )
        )
        or type(body["days"]) is not int
        or body["days"] not in (1, 7, 14, 30)
        or type(body["sample_size"]) is not int
        or not 1 <= body["sample_size"] <= MAX_SAMPLE_SIZE
        or type(body["errors_only"]) is not bool
        or type(body.get("record_execution", False)) is not bool
        or type(body.get("investigate", False)) is not bool
        or (body.get("investigate") and body.get("direction", "usage") == "usage")
    ):
        raise InsightError("invalid_config")
    nodes = body.get("node_model_connections", {})
    allowed = {"discover", "classify"}
    if body.get("direction", Insight.Direction.USAGE) != Insight.Direction.USAGE:
        allowed.add("assess")
        if body.get("investigate"):
            allowed.update({"plan", "review"})
    if (
        not isinstance(nodes, dict)
        or not nodes.keys() <= allowed
        or any(
            not _connection_id(value)
            or value.startswith(("sk-", "ghp_", "github_pat_"))
            for value in nodes.values()
        )
    ):
        raise InsightError("invalid_config")
    config = {**body, "question": body["question"].strip()}
    period = body.get("period", Insight.Period.ROLLING)
    if period == Insight.Period.ROLLING:
        if "time_zone" in body:
            raise InsightError("invalid_config")
    else:
        if body["interval_minutes"] is not None:
            raise InsightError("invalid_config")
        config.update(calendar_window(period, body["days"], body.get("time_zone")))
    return config


def _public(job, *, detail=False):
    data = {field: getattr(job, field) for field in FIELDS}
    data["due_at"] = job.due_at if job.state == Insight.State.ACTIVE else None
    if detail:
        data["categories"] = job.categories
        data["investigation"] = job.investigation
        data["traces"] = list(
            job.traces.order_by("-start_ms", "-id").values(
                "trace_id",
                "start_ms",
                "end_ms",
                "is_error",
                "duration_ms",
                "total_tokens",
                "truncated",
                "outcome",
                "reason",
                "comparison_id",
                "category",
                "subcategory",
            )[:DISPLAY_LIMIT]
        )
    return data


def _offset(request, page_size):
    page = request.query_params.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,5}", page):
        raise InsightError("invalid_page")
    return (int(page) - 1) * page_size


class InsightView(APIView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.ctx, self.agent = authorize(
            request.user, kwargs["space_id"], request.query_params.get("agent_uuid", "")
        )
        self.jobs = Insight.objects.filter(
            user=request.user,
            space=self.ctx.space,
            agent=self.agent,
        ).defer("pending_decisions")

    def handle_exception(self, exc):
        if isinstance(exc, InsightError):
            return error_response(exc.key, exc.status * 10, status=exc.status)
        return super().handle_exception(exc)

    def _get(self, uuid, *, lock=False):
        jobs = self.jobs.select_for_update() if lock else self.jobs
        job = jobs.filter(uuid=uuid).first()
        if not job:
            raise InsightError("not_found", 404)
        return job


class InsightListView(InsightView):
    def get(self, request, space_id):
        offset = _offset(request, PAGE_SIZE)
        jobs = self.jobs.defer("categories", "investigation").order_by("-id")[
            offset : offset + PAGE_SIZE
        ]
        return success_response(
            {"items": [_public(job) for job in jobs], "total": self.jobs.count()}
        )

    def post(self, request, space_id):
        job = Insight.objects.create(
            space=self.ctx.space,
            user=request.user,
            agent=self.agent,
            **_config(request.data),
        )
        return success_response(_public(job))


class InsightRunListView(InsightView):
    def get(self, request, space_id, uuid):
        job = self._get(uuid)
        if not job.record_execution:
            raise InsightError("not_found", 404)
        offset = _offset(request, RUN_PAGE_SIZE)
        runs = job.runs.order_by("-id")
        items = list(
            runs.values(
                "trace_id",
                "started_at",
                "finished_at",
                "state",
                "error",
                "matched",
                "sampled",
                "analyzed",
                "spans",
            )[offset : offset + RUN_PAGE_SIZE]
        )
        for item in items:
            item["trace"] = {"traceId": item["trace_id"], "spans": item.pop("spans")}
        return success_response({"items": items, "total": runs.count()})


class InsightDetailView(InsightView):
    @atomic_insight_snapshot
    def get(self, request, space_id, uuid):
        # Hold the same report lock as publication until evidence is materialized.
        return success_response(_public(self._get(uuid, lock=True), detail=True))

    @transaction.atomic
    def patch(self, request, space_id, uuid):
        body = request.data
        if (
            not isinstance(body, dict)
            or set(body) != {"action"}
            or not isinstance(body["action"], str)
        ):
            raise InsightError("invalid_action")
        job = self._get(uuid, lock=True)
        change_state(job, body["action"])
        return success_response(_public(job))

    @transaction.atomic
    def delete(self, request, space_id, uuid):
        self._get(uuid, lock=True).delete()
        return success_response({})
