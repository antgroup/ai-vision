"""Build portable synthetic OTLP samples. Nothing is sent to a service."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import time_ns

from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

PACKS = Path(__file__).resolve().parents[4] / "docs/fixtures/insight-packs"
MINUTE = 60_000
HOUR = 60 * MINUTE


def _attributes(target, fields):
    for key, value in fields.items():
        attr = target.add(key=key)
        if isinstance(value, int):
            attr.value.int_value = value
        elif isinstance(value, str):
            attr.value.string_value = value
        else:
            attr.value.string_value = json.dumps(value, ensure_ascii=False)


def _turn(scope, name, title, start_ms, case, outcome, index):
    """Represent the user-visible turn and its actual synthetic tool/model IO."""
    request = case["request"]
    tool = case["tool"]
    answer = case if outcome == "unknown" else case[outcome]
    seed = sha256(f"{name}:{start_ms}:{request}".encode()).digest()
    trace_id = seed[:16]
    session = "demo-" + seed[16:24].hex()
    user = {"role": "user", "content": request}
    reply = {"role": "assistant", "content": answer["reply"]}
    # The first pair shares an initial timeout. The recovered turn retains
    # the root error, allowing error filtering to surface both outcomes.
    recovered = index == 0 and outcome == "success"
    failed = index in (0, 2) and outcome == "problem"

    def add(operation, label, begin, end, fields, *, error=False, parent=b""):
        span = scope.spans.add(
            trace_id=trace_id,
            span_id=sha256(seed + str(begin).encode()).digest()[:8],
            parent_span_id=parent,
            name=label,
            kind=Span.SPAN_KIND_CLIENT if parent else Span.SPAN_KIND_INTERNAL,
            start_time_unix_nano=(start_ms + begin) * 1_000_000,
            end_time_unix_nano=(start_ms + end) * 1_000_000,
        )
        span.status.code = Status.STATUS_CODE_ERROR if error else Status.STATUS_CODE_OK
        _attributes(
            span.attributes,
            {
                "gen_ai.operation.name": operation,
                "gen_ai.conversation.id": session,
                **fields,
            },
        )
        return span

    # Durations and token counts are synthetic and reproducible at this anchor.
    wait = 2500 if index == 0 else 90 + seed[25] * 3
    model_start = wait + 120 + (380 if recovered else 0)
    model_end = model_start + 310 + seed[26] * 5
    root = add(
        "invoke_agent",
        title,
        0,
        model_end + 35,
        {
            "gen_ai.agent.name": title,
            "gen_ai.input.messages": [user],
            "gen_ai.output.messages": [reply],
        },
        error=failed or recovered,
    )
    results = [answer["result"]]
    if recovered:
        results.insert(0, case["problem"]["result"])
    messages = [user]
    for attempt, result in enumerate(results):
        tool_name = tool if not attempt else tool + "_retry"
        call_id = f"call-{attempt + 1}"
        begin, end = (50, wait + 50) if not attempt else (wait + 140, wait + 450)
        step = add(
            "execute_tool",
            tool_name,
            begin,
            end,
            {
                "gen_ai.tool.name": tool_name,
                "gen_ai.tool.call.name": tool_name,
                "gen_ai.tool.call.id": call_id,
                "gen_ai.tool.call.arguments": {"request": request},
                "gen_ai.tool.call.result": result,
            },
            parent=root.span_id,
            error=failed or (recovered and not attempt),
        )
        if step.status.code == Status.STATUS_CODE_ERROR:
            step.status.message = result
        messages.append({"role": "tool", "tool_call_id": call_id, "content": result})
    usage = {}
    if outcome != "unknown":
        tokens_in, tokens_out = 200 + seed[27] * 3, 30 + seed[28]
        usage = {
            "gen_ai.usage.input_tokens": tokens_in,
            "gen_ai.usage.output_tokens": tokens_out,
            "gen_ai.usage.total_tokens": tokens_in + tokens_out,
        }
    add(
        "chat",
        "chat demo-assistant",
        model_start,
        model_end,
        {
            "gen_ai.request.model": "demo-assistant",
            "gen_ai.provider.name": "synthetic",
            "gen_ai.input.messages": messages,
            "gen_ai.output.messages": [reply],
            **usage,
        },
        parent=root.span_id,
    )
    return trace_id.hex(), {
        "request": request,
        "reply": answer["reply"],
        "outcome": outcome,
        "is_error": failed or recovered,
        "reason": answer["reason"],
        **{k: answer[k] for k in ("topic", "factor", "action") if k in answer},
    }


def build_pack(path, end_ms, hours=120):
    """Reserve the last hour for a known factor and a previously unseen one."""
    source = json.loads(path.read_text(encoding="utf-8"))
    pairs = source["pairs"]
    initial = [
        (i, case, who)
        for i, case in enumerate(pairs[:-2])
        for who in ("problem", "success")
    ]
    initial.extend((-1, case, "unknown") for case in source["unknown"])
    later = [
        (i, pairs[i], who)
        for i in range(len(pairs) - 2, len(pairs))
        for who in ("problem", "success")
    ]
    payloads, expected = {}, {}
    for phase, rows in (("initial", initial), ("incremental", later)):
        export = ExportTraceServiceRequest()
        resource = export.resource_spans.add()
        _attributes(
            resource.resource.attributes,
            {
                "service.name": "demo-" + path.stem,
                "deployment.environment.name": "demo",
            },
        )
        scope = resource.scope_spans.add()
        scope.scope.name = "aivision.insights.demo"
        for offset, (index, case, outcome) in enumerate(rows):
            if phase == "initial":
                age = 2 * HOUR + offset * (hours - 2) * HOUR // (len(rows) - 1)
            else:
                age = (5 + offset * 2) * MINUTE
            key, label = _turn(
                scope, path.stem, source["title"], end_ms - age, case, outcome, index
            )
            expected[key] = dict(label, phase=phase)
        payloads[phase] = export.SerializeToString()
    return payloads, expected


def details(payload):
    """Decode the export into native detail rows for the query projection."""
    traces = {}
    for resource in ExportTraceServiceRequest.FromString(payload).resource_spans:
        for scope in resource.scope_spans:
            for span in scope.spans:
                key = span.trace_id.hex()
                detail = traces.setdefault(key, {"traceId": key, "spans": []})
                detail["spans"].append(
                    {
                        "trace_id": key,
                        "span_id": span.span_id.hex(),
                        "parent_span_id": span.parent_span_id.hex(),
                        "name": span.name,
                        "start_time_unix_nano": str(span.start_time_unix_nano),
                        "end_time_unix_nano": str(span.end_time_unix_nano),
                        "status": {
                            "code": str(span.status.code),
                            "message": span.status.message,
                        },
                        "attributes": {
                            a.key: getattr(a.value, a.value.WhichOneof("value"))
                            for a in span.attributes
                        },
                        "resource_attributes": {
                            a.key: a.value.string_value
                            for a in resource.resource.attributes
                        },
                    }
                )
    return list(traces.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--end-ms", type=int, default=time_ns() // 1_000_000)
    parser.add_argument(
        "--hours", type=int, default=120, choices=range(3, 145), metavar="3..144"
    )
    parser.add_argument("--pack", choices=[p.stem for p in PACKS.glob("*.json")])
    args = parser.parse_args()
    for path in sorted(PACKS.glob((args.pack or "*") + ".json")):
        out = args.out / path.stem
        out.mkdir(exist_ok=True, parents=True)
        payloads, expected = build_pack(path, args.end_ms, args.hours)
        traces = []
        for phase, payload in payloads.items():
            (out / (phase + ".otlp")).write_bytes(payload)
            traces.extend(details(payload))
        answers = {"end_ms": args.end_ms, "traces": expected}
        for filename, data in [("traces", traces), ("expected", answers)]:
            (out / (filename + ".json")).write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        print(
            path.stem,
            len(traces),
            "traces",
            sum(len(t["spans"]) for t in traces),
            "spans",
            args.end_ms,
        )


if __name__ == "__main__":
    main()
