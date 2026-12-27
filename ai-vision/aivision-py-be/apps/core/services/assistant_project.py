"""Metadata-only observations for the built-in AVA project in each Space."""

import hashlib
import re
from datetime import timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from ..models import TraceAssistantTrace

RETENTION_DAYS = 30
STATES = ("answered", "insufficient", "failed", "stopped")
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
    if not (
        isinstance(data, dict)
        and data.keys() == {"trace_id", *_IDENTITY, *_RESULTS, "steps"}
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


@transaction.atomic
def _merge(ctx, trace_id, fields):
    fields["session_id"] = _session(ctx, fields["session_id"])
    trace, created = TraceAssistantTrace.objects.select_for_update().get_or_create(
        space=ctx.space, trace_id=trace_id, defaults={"user": ctx.user, **fields}
    )
    if created:
        return True
    if trace.user_id != ctx.user.pk or any(
        getattr(trace, key) != fields[key] for key in _IDENTITY
    ):
        return False

    # Each producer gets one terminal write. Browser cancellation does not
    # imply that AgentLens stopped, and a retry must not clear existing feedback.
    browser = "browser_steps" in fields
    if browser and trace.browser_steps is not None:
        # Validated server metrics can supersede the counts in an earlier
        # browser receipt, even when that receipt is retried byte-for-byte.
        return trace.browser_steps == fields["browser_steps"]
    if not browser and trace.server_steps is not None:
        return True

    if browser:
        trace.browser_steps = fields["browser_steps"]
        trace.elapsed_ms = fields["elapsed_ms"]
        if fields["state"] in ("failed", "stopped"):
            trace.state = fields["state"]
    else:
        trace.version = fields["version"]
        trace.server_steps = fields["server_steps"]
        trace.server_state = fields["server_state"]
        trace.sample_rows = fields["sample_rows"]
        trace.citation_count = fields["citation_count"]
        if trace.state not in ("failed", "stopped"):
            trace.state = fields["state"]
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
        "created_at": trace.gmt_create.isoformat(),
        "version": trace.version,
        "helpful": trace.helpful,
        "can_rate": trace.user_id == user.pk,
        "spans": _spans(trace),
    }
