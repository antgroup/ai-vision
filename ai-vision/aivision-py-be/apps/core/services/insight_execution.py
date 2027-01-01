"""Private, bounded execution spans for one Insights worker claim.

Only record observations made by this process. There is deliberately no export
to the sampled Agent, global instrumentation, request body or exception text.
"""

from contextlib import contextmanager, nullcontext
from datetime import timedelta
from time import monotonic_ns
from uuid import uuid4

from django.utils import timezone

from apps.core.models import InsightRun

State = InsightRun.State


class ExecutionStopped(Exception):
    """A concurrent pause, deletion or replacement closed the execution."""


def observe(trace, name, attributes):
    """With recording off there is no run, clock, span ID or checkpoint."""
    if trace is None:
        return nullcontext(attributes)
    return trace.span(name, attributes)


def _close(span, state, end_ns):
    start_ns = int(span["start_time_unix_nano"])
    span["end_time_unix_nano"] = str(max(start_ns, end_ns))
    span["duration_nano"] = str(max(0, end_ns - start_ns))
    span["attributes"]["insight.state"] = state
    span["status"]["code"] = {
        State.SUCCEEDED: "OK",
        State.FAILED: "ERROR",
        State.INTERRUPTED: "UNSET",
    }[state]


def interrupt_running(job):
    """Caller holds the job lock. No late checkpoint can reopen a closed run."""
    if not job.record_execution:
        return
    for run in job.runs.select_for_update().filter(state=State.RUNNING):
        now = timezone.now()
        for span in run.spans:
            if span["attributes"]["insight.state"] == State.RUNNING:
                _close(span, State.INTERRUPTED, int(now.timestamp() * 1_000_000_000))
        run.finished_at = now
        run.state = State.INTERRUPTED
        run.save(update_fields=["finished_at", "state", "spans"])


class ExecutionTrace:
    def __init__(self, job):
        # The public trace ID must be independent of the writer's claim token.
        self.run = InsightRun(
            insight=job, trace_id=uuid4().hex, started_at=timezone.now()
        )
        self.start_ns = int(self.run.started_at.timestamp() * 1_000_000_000)
        self.clock = monotonic_ns()
        self.stack = []
        self.root = self._open(
            "run",
            {
                "insight.mode": "continuous" if job.interval_minutes else "batch",
                "insight.direction": job.direction,
                "insight.investigate": job.investigate,
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.span.kind": "AGENT",
                "gen_ai.agent.name": "AI Vision Insights",
                "insight.framework": "langgraph",
            },
        )
        self.run.save(force_insert=True)

    def _now(self):
        return self.start_ns + monotonic_ns() - self.clock

    def _open(self, name, attributes):
        if name in (
            "sample",
            "reuse",
            "assess",
            "focus",
            "stratify",
            "aggregate",
            "discover",
            "classify",
            "pair",
            "plan",
            "inspect",
            "review",
        ):
            attributes = {**attributes, "langgraph.node": name}
        if name in ("sample", "inspect"):
            attributes.update(
                {
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.span.kind": "TOOL",
                    "gen_ai.tool.name": (
                        "sample_traces" if name == "sample" else "read_trace_evidence"
                    ),
                }
            )
        elif name == "model":
            attributes = {
                **attributes,
                "gen_ai.operation.name": "chat",
                "gen_ai.span.kind": "LLM",
                "gen_ai.request.max_tokens": attributes["insight.max_output_tokens"],
            }
        span = {
            "trace_id": self.run.trace_id,
            "span_id": uuid4().hex[:16],
            "name": "insight." + name,
            "kind": "CLIENT" if name == "model" else "INTERNAL",
            "start_time_unix_nano": str(self._now()),
            "status": {"code": "UNSET", "message": ""},
            "attributes": {**attributes, "insight.state": State.RUNNING},
        }
        if self.stack:
            span["parent_span_id"] = self.stack[-1]["span_id"]
        self.run.spans.append(span)
        self.stack.append(span)
        return span

    def _persist(self, **fields):
        # In particular, do not use save() here. A deleted run must stay gone.
        return InsightRun.objects.filter(pk=self.run.pk, state=State.RUNNING).update(
            spans=self.run.spans,
            matched=self.run.matched,
            sampled=self.run.sampled,
            analyzed=self.run.analyzed,
            **fields,
        )

    @contextmanager
    def span(self, name, attributes):
        span = self._open(name, attributes)
        try:
            # Make slow operations visible while avoiding a write per CPU step.
            if name in ("sample", "inspect", "model"):
                if not self._persist():
                    raise ExecutionStopped()
                # Exclude the local checkpoint itself from the request duration.
                span["start_time_unix_nano"] = str(self._now())
            yield span["attributes"]
        except Exception:
            _close(span, State.FAILED, self._now())
            raise
        else:
            _close(span, State.SUCCEEDED, self._now())
        finally:
            self.stack.pop()

    def finish(self, error=""):
        state = State.FAILED if error else State.SUCCEEDED
        now = self._now()
        _close(self.root, state, now)
        if error:
            for span in self.run.spans:
                if span["status"]["code"] == "ERROR":
                    span["attributes"]["insight.error"] = error
        self._persist(
            state=state,
            error=error,
            finished_at=self.run.started_at
            + timedelta(microseconds=(now - self.start_ns) // 1000),
        )
