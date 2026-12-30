"""Metadata-only observations for the built-in AVA project in each Space."""

import hashlib
import re
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ..models import TraceAssistantTrace

RETENTION_DAYS = 30
STATES = ("answered", "insufficient", "failed", "stopped")
SERVER_STATES = ("answered", "insufficient", "failed")
SERVER_SUMMARIES = ("available", "withheld", "unavailable", "none")
VERIFIED_DISPLAY_RESULTS = (
    "verified_answer",
    "verified_withheld",
    "verified_unavailable",
)
_VERIFIED_DISPLAY_TO_SUMMARY = {
    "verified_answer": "available",
    "verified_withheld": "withheld",
    "verified_unavailable": "unavailable",
}
DISPLAY_RESULTS = (*STATES, *VERIFIED_DISPLAY_RESULTS)
VERIFIED_ANSWER_Q = Q(
    mode="model",
    display_result="verified_answer",
    server_summary="available",
    server_state__in=("answered", "insufficient"),
) & ~Q(state__in=("failed", "stopped"))
WITHHELD_SUMMARY_Q = Q(
    mode="model",
    display_result="verified_withheld",
    server_summary="withheld",
    server_state__in=("answered", "insufficient"),
) & ~Q(state__in=("failed", "stopped"))
UNAVAILABLE_SUMMARY_Q = Q(
    mode="model",
    display_result="verified_unavailable",
    server_summary="unavailable",
    server_state__in=("answered", "insufficient"),
) & ~Q(state__in=("failed", "stopped"))
STEPS = {
    "local": ("ava.analyze", "answer.local"),
    "model": ("ava.analyze", "context.sample", "model.request"),
    "period": ("period.fetch", "ava.analyze"),
}
_TOPICS = (
    "latency",
    "errors",
    "tokens",
    "sequence",
    "overview",
    "skills",
    "media",
    "compare",
    "recovery",
    "other",
)
_SOURCES = ("signoz", "langfuse")
_IDENTITY = (
    "session_id",
    "turn",
    "scope",
    "mode",
    "topic",
    "source",
    "total_rows",
    "attached",
)
_RESULTS = ("state", "sample_rows", "citation_count", "elapsed_ms")
_ROOT = "assistant.turn"


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch("[a-f0-9]{32}", value))


def _integer(value, maximum=2**31 - 1, minimum=0):
    return type(value) is int and minimum <= value <= maximum


def _valid_steps(data):
    steps = data["steps"]
    names = STEPS[data["mode"]]
    if not isinstance(steps, list) or not 1 <= len(steps) <= len(names):
        return False
    terminal = data["state"] if data["state"] in ("failed", "stopped") else "ok"
    if terminal == "ok" and len(steps) != len(names):
        return False
    end = 0
    for index, step in enumerate(steps):
        if not (
            isinstance(step, dict)
            and step.keys() == {"name", "offset_ms", "duration_ms", "state"}
            and step["name"] == names[index]
            and step["state"] == (terminal if index + 1 == len(steps) else "ok")
            and _integer(step["offset_ms"])
            and _integer(step["duration_ms"])
            and step["offset_ms"] >= end
        ):
            return False
        end = step["offset_ms"] + step["duration_ms"]
    return end <= data["elapsed_ms"]


def valid_browser_event(data):
    required = {"trace_id", *_IDENTITY, *_RESULTS, "steps"}
    if not (
        isinstance(data, dict)
        and (data.keys() == required or data.keys() == (required | {"display_result"}))
        and valid_id(data["trace_id"])
        and valid_id(data["session_id"])
        and _integer(data["turn"], 1_000_000, 1)
        and data["scope"] in ("traces", "spans", "session")
        and data["mode"] in tuple(STEPS)
        and data["source"] in _SOURCES
        and data["state"] in STATES
        and type(data["attached"]) is bool
        and _integer(data["elapsed_ms"])
    ):
        return False
    model = data["mode"] == "model"
    period = data["mode"] == "period"
    if "display_result" in data:
        display_result = data["display_result"]
        if not (isinstance(display_result, str) and display_result in DISPLAY_RESULTS):
            return False
        if display_result in VERIFIED_DISPLAY_RESULTS:
            if not (model and data["scope"] == "spans" and not data["attached"]):
                return False
            if display_result == "verified_answer":
                if data["state"] not in ("answered", "insufficient"):
                    return False
            elif data["state"] != "insufficient":
                return False
        elif display_result != data["state"]:
            return False
    total = data["total_rows"]
    return (
        (not period or data["scope"] == "traces")
        and (data["topic"] == "period" if period else data["topic"] in _TOPICS)
        and (not data["attached"] or (model and data["scope"] == "spans"))
        and _integer(total, 2**53 - 1, 0 if period else 1)
        and _integer(data["citation_count"], min(total, 100))
        and (
            data["sample_rows"] is None
            or (model and _integer(data["sample_rows"], min(total, 100)))
        )
        and _valid_steps(data)
    )


def _correlation(headers):
    trace_id = headers.get("X-AVA-Trace-Id")
    session_id = headers.get("X-AVA-Session-Id")
    turn = headers.get("X-AVA-Turn", "")
    source = headers.get("X-AVA-Source")
    topic = headers.get("X-AVA-Topic")
    if (
        valid_id(trace_id)
        and valid_id(session_id)
        and re.fullmatch("[1-9][0-9]{0,6}", turn)
        and int(turn) <= 1_000_000
        and source in _SOURCES
        and topic in _TOPICS
    ):
        return dict(
            trace_id=trace_id,
            session_id=session_id,
            turn=int(turn),
            source=source,
            topic=topic,
        )
    return dict(
        trace_id=uuid4().hex,
        session_id=uuid4().hex,
        turn=1,
        source=None,
        topic="other",
    )


def _session(ctx, raw):
    # A client-chosen value cannot group different members' turns in the admin view.
    key = f"{ctx.space.uuid}:{ctx.user.uuid}:{raw}".encode()
    return hashlib.sha256(key).hexdigest()[:32]


def _classify_server_summary(answer):
    if not answer:
        return None
    summary = answer.get("token_summary")
    if summary is None:
        return "none"
    scope = summary.get("scope")
    if scope == "loaded":
        status = summary.get("subtotal_status")
        if status == "available" and summary.get("reported_model_tokens") is not None:
            return "available"
        if status in ("overlap", "missing_parent"):
            return "withheld"
        return "unavailable"
    if scope == "call":
        return "available" if summary.get("tokens") is not None else "unavailable"
    return "unavailable"


def _is_verified_answer(trace):
    return (
        trace.mode == "model"
        and trace.display_result == "verified_answer"
        and trace.server_summary == "available"
        and trace.server_state in ("answered", "insufficient")
        and trace.state not in ("failed", "stopped")
    )


def _resolve_state(
    *,
    mode,
    browser_state,
    display_result,
    has_server,
    server_state,
    server_summary,
):
    if browser_state in ("failed", "stopped"):
        return browser_state
    if mode != "model":
        return browser_state
    if not has_server:
        # Browser-first verified display claims remain unpromoted until
        # corroborated by matching server evidence.
        if display_result in VERIFIED_DISPLAY_RESULTS:
            return "insufficient"
        return browser_state
    if server_state == "failed":
        return "failed"
    if display_result in VERIFIED_DISPLAY_RESULTS:
        if display_result == "verified_answer" and server_summary == "available":
            return "answered"
        return "insufficient"
    return server_state


@transaction.atomic
def _merge(ctx, trace_id, fields):
    fields = dict(fields)
    fields["session_id"] = _session(ctx, fields["session_id"])
    browser = "browser_steps" in fields
    initial_fields = dict(fields)
    if browser:
        initial_fields["state"] = _resolve_state(
            mode=fields["mode"],
            browser_state=fields["state"],
            display_result=fields.get("display_result"),
            has_server=False,
            server_state=None,
            server_summary=None,
        )
    else:
        initial_fields["state"] = _resolve_state(
            mode=fields["mode"],
            browser_state=None,
            display_result=None,
            has_server=True,
            server_state=fields["server_state"],
            server_summary=fields["server_summary"],
        )
    trace, created = TraceAssistantTrace.objects.select_for_update().get_or_create(
        space=ctx.space,
        trace_id=trace_id,
        defaults={"user": ctx.user, **initial_fields},
    )
    if created:
        return True
    if trace.user_id != ctx.user.pk or any(
        getattr(trace, key) != fields[key] for key in _IDENTITY
    ):
        return False

    # Each producer gets one terminal write. Browser cancellation does not
    # imply that AgentLens stopped, and a retry must not clear existing feedback.
    if browser and trace.browser_steps is not None:
        # Validated server metrics can supersede the counts in an earlier
        # browser receipt, even when that receipt is retried byte-for-byte.
        if trace.browser_steps != fields["browser_steps"]:
            return False
        incoming_display = fields.get("display_result")
        if trace.display_result == incoming_display:
            return True
        if trace.display_result is None and incoming_display is not None:
            # Allow a single matching display confirmation after an initial
            # browser report without display_result, while preserving terminal
            # states and rejecting conflicting transitions.
            expected_summary = _VERIFIED_DISPLAY_TO_SUMMARY.get(
                incoming_display
            )
            if trace.state in ("failed", "stopped"):
                if (
                    fields["state"] != trace.state
                    or incoming_display != trace.state
                ):
                    return False
            elif fields["state"] in ("failed", "stopped"):
                return False
            elif (
                trace.mode == "model"
                and trace.server_steps is not None
                and expected_summary is not None
                and expected_summary != trace.server_summary
            ):
                return False
            elif fields["state"] != trace.state and not (
                trace.mode == "model"
                and trace.server_steps is not None
                and expected_summary is not None
                and expected_summary == trace.server_summary
            ):
                return False
            trace.display_result = incoming_display
            trace.state = _resolve_state(
                mode=trace.mode,
                browser_state=fields["state"],
                display_result=trace.display_result,
                has_server=trace.server_steps is not None,
                server_state=trace.server_state,
                server_summary=trace.server_summary,
            )
            trace.save(update_fields=["display_result", "state", "gmt_modified"])
            return True
        return False
    if not browser and trace.server_steps is not None:
        return True

    if browser:
        trace.browser_steps = fields["browser_steps"]
        trace.elapsed_ms = fields["elapsed_ms"]
        trace.display_result = fields.get("display_result")
        browser_state = fields["state"]
    else:
        browser_state = trace.state if trace.browser_steps is not None else None
        trace.version = fields["version"]
        trace.server_steps = fields["server_steps"]
        trace.server_state = fields["server_state"]
        trace.server_summary = fields["server_summary"]
        trace.sample_rows = fields["sample_rows"]
        trace.citation_count = fields["citation_count"]

    trace.state = _resolve_state(
        mode=trace.mode,
        browser_state=browser_state,
        display_result=trace.display_result,
        has_server=trace.server_steps is not None,
        server_state=trace.server_state,
        server_summary=trace.server_summary,
    )
    trace.save()
    return True


def _prune():
    # Purge a bounded batch even for Spaces that have since become inactive.
    cutoff = timezone.now() - timedelta(days=RETENTION_DAYS)
    expired = TraceAssistantTrace.objects.filter(gmt_create__lt=cutoff)
    ids = list(expired.order_by("gmt_create").values_list("pk", flat=True)[:100])
    if ids:
        expired.filter(pk__in=ids).delete()


def record_browser_turn(ctx, data):
    fields = {key: data[key] for key in (*_IDENTITY, *_RESULTS)}
    if "display_result" in data:
        fields["display_result"] = data["display_result"]
    recorded = _merge(ctx, data["trace_id"], {**fields, "browser_steps": data["steps"]})
    _prune()
    return recorded


def record_model_turn(
    ctx, request, started, received, finished, answer, timed_out, template
):
    """Read only bounded measurements after the request passed trial validation."""
    payload = request.data
    elapsed = (finished - started) // 1_000_000
    response_ms = elapsed if received is None else (received - started) // 1_000_000
    trial_state = "timeout" if timed_out else "failed" if received is None else "ok"
    steps = [
        dict(
            name="model.trial",
            offset_ms=0,
            duration_ms=response_ms,
            state=trial_state,
        )
    ]
    if received is not None:
        steps.append(
            dict(
                name="answer.validate",
                offset_ms=response_ms,
                duration_ms=elapsed - response_ms,
                state="ok" if answer else "failed",
            )
        )
    status = "failed"
    citations = 0
    if answer:
        status = "answered" if answer["supported"] else "insufficient"
        citations = len(set(re.findall(r"\[([0-9]+)\]", answer["answer"])))
    fields = dict(
        # Only the fixed, application-owned prompt, never rendered input.
        version="ava-v1-" + hashlib.sha256(template.encode()).hexdigest()[:8],
        mode="model",
        scope=payload["scope"],
        total_rows=payload["total_rows"],
        sample_rows=len(payload["rows"]),
        attached="excerpts" in payload,
        citation_count=citations,
        state=status,
        server_state=status,
        server_summary=_classify_server_summary(answer),
        server_steps=steps,
        elapsed_ms=elapsed,
    )
    correlation = _correlation(request.headers)
    trace_id = correlation.pop("trace_id")
    if not _merge(ctx, trace_id, {**correlation, **fields}):
        # A collision cannot associate a trial with another user's trace.
        _merge(ctx, uuid4().hex, {**correlation, **fields})
    _prune()


def _spans(trace):
    def identifier(name):
        return hashlib.sha256(f"{trace.trace_id}:{name}".encode()).hexdigest()[:16]

    browser = trace.browser_steps or []
    root_state = trace.state if trace.state in ("failed", "stopped") else "ok"
    spans = [
        dict(
            span_id=identifier(_ROOT),
            parent_span_id=None,
            name=_ROOT,
            origin="browser" if browser else "server",
            offset_ms=0,
            duration_ms=trace.elapsed_ms,
            state=root_state,
        )
    ]
    parent, offset = _ROOT, 0
    for step in browser:
        spans.append(
            dict(
                **step,
                origin="browser",
                span_id=identifier(step["name"]),
                parent_span_id=identifier(_ROOT),
            )
        )
        if step["name"] == "model.request":
            parent, offset = step["name"], step["offset_ms"]
    # Anchor server-relative measurements to the request start. Network
    # latency is unknown and the browser may have stopped before the server.
    for step in trace.server_steps or []:
        spans.append(
            {
                **step,
                "origin": "server",
                "offset_ms": offset + step["offset_ms"],
                "span_id": identifier(step["name"]),
                "parent_span_id": identifier(parent),
            }
        )
    return spans


def project_item(trace, user):
    return {
        **{key: getattr(trace, key) for key in (*_IDENTITY, *_RESULTS)},
        "trace_id": trace.trace_id,
        "server_state": trace.server_state,
        "server_summary": trace.server_summary,
        "display_result": trace.display_result,
        "verified_answer": _is_verified_answer(trace),
        "created_at": trace.gmt_create.isoformat(),
        "version": trace.version,
        "helpful": trace.helpful,
        "can_rate": trace.user_id == user.pk,
        "spans": _spans(trace),
    }
