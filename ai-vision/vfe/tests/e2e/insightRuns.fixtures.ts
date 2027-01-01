import type { AnalysisRun } from "../../src/features/insights/api"

// Separate Insights calls have distinct steps. No provider-internal retries or usage.
export function analysisRun(
  connection: string,
  index: number,
  state: AnalysisRun["state"] = "succeeded",
  review = false
): AnalysisRun {
  const traceId = (index + 1).toString(16).padStart(32, "d")
  const start = Date.parse("2026-11-11T23:59:00Z") - index * 3_600_000
  const nanos = (milliseconds: number) =>
    String(BigInt(milliseconds) * 1_000_000n)
  const error = state === "failed" ? "model_unavailable" : ""
  const done = state === "succeeded"
  const finish =
    state === "running" ? null : done ? (review ? 8500 : 5000) : 4900
  const spans: AnalysisRun["trace"]["spans"] = []
  const add = (
    step: string,
    parent: string | undefined,
    from: number,
    to: number | null,
    attributes: Record<string, unknown>,
    stepState = state,
    spanId = step
  ) => {
    spans.push({
      trace_id: traceId,
      span_id: spanId,
      parent_span_id: parent,
      name: "insight." + step,
      start_time_unix_nano: nanos(start + from),
      ...(to === null
        ? {}
        : {
            end_time_unix_nano: nanos(start + to),
            duration_nano: nanos(to - from),
          }),
      status: {
        code:
          stepState === "succeeded"
            ? "OK"
            : stepState === "failed"
              ? "ERROR"
              : "UNSET",
        message: "",
      },
      attributes: {
        ...attributes,
        "insight.state": stepState,
        ...(stepState === "failed" ? { "insight.error": error } : {}),
      },
    })
  }
  const phase = index === 10 || review ? "discover" : "classify"
  add("run", undefined, 0, finish, {
    "insight.mode": review ? "batch" : "continuous",
    "insight.direction": "negative",
  })
  add(
    "sample",
    "run",
    10,
    450,
    {
      "insight.from_ms": start - 3_720_000,
      "insight.to_ms": start - 120_000,
      "insight.matched": 18,
      "insight.sampled": 18,
      "insight.sample_count": 18,
    },
    "succeeded"
  )
  // Keep the older single-stage classification records for compatibility.
  const split = phase === "discover"
  const classified = split ? 8 : 18
  if (split) {
    const reused = review ? 0 : 11
    add("reuse", "run", 450, 455, {
      "langgraph.node": "reuse",
      "insight.reused_count": reused,
    })
    add("assess", "run", 455, 1450, {
      "langgraph.node": "assess",
      "insight.sample_count": 18 - reused,
    })
    add(
      "model",
      "assess",
      460,
      1360,
      {
        "insight.sample_count": 18 - reused,
        "insight.model_connection_id": connection,
        "insight.max_output_tokens": 4096,
        "http.response.status_code": 200,
      },
      state,
      "assessment-call"
    )
    add("validate", "assess", 1360, 1440, {}, state, "assessment-check")
    add("focus", "run", 1450, 1460, {
      "langgraph.node": "focus",
      "insight.target_count": classified,
    })
    add("stratify", "run", 1460, 1470, {
      "langgraph.node": "stratify",
      "insight.batch_count": 1,
      "insight.contrast_count": 5,
    })
  }
  add(phase, "run", split ? 1470 : 470, done ? 4800 : finish, {
    "insight.sample_count": classified,
  })
  add("model", phase, split ? 1500 : 500, done ? 4700 : finish, {
    "insight.sample_count": classified,
    "insight.model_connection_id": connection,
    "insight.max_output_tokens": 4096,
    ...(done ? { "http.response.status_code": 200 } : {}),
  })
  if (done) {
    add("validate", phase, 4701, 4790, {
      "insight.analyzed": classified,
      "insight.topic_count": 3,
    })
    if (phase === "discover")
      add("aggregate", "run", 4800, 4805, {
        "langgraph.node": "aggregate",
        "insight.analyzed": 18,
        "insight.unmatched_count": 0,
        "insight.unknown_count": 3,
      })
    if (review) {
      const attrs = {
        "insight.model_connection_id": connection,
        "http.response.status_code": 200,
      }
      add("pair", "run", 4805, 4810, { "insight.pair_count": 5 })
      add("plan", "run", 4810, 5800, { "insight.sample_count": 6 })
      add("model", "plan", 4850, 5700, attrs, state, "plan-call")
      add("validate", "plan", 5700, 5790, {}, state, "plan-check")
      add("inspect", "run", 5801, 6400, {
        "insight.round": 1,
        "insight.span_count": 2,
      })
      add("review", "run", 6400, 8290, { "insight.round": 1 })
      add("model", "review", 6450, 8200, attrs, state, "review-call")
      add("validate", "review", 8200, 8280, {}, state, "review-check")
    }
    add("publish", "run", review ? 8300 : 4805, review ? 8490 : 4990, {
      "insight.analyzed": 18,
    })
  }
  return {
    trace_id: traceId,
    state,
    error,
    started_at: new Date(start).toISOString(),
    finished_at:
      finish === null ? null : new Date(start + finish).toISOString(),
    matched: 18,
    sampled: 18,
    analyzed: done ? 18 : 0,
    trace: { traceId, spans },
  }
}
