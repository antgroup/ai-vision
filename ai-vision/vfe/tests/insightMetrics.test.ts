import assert from "node:assert/strict"
import test from "node:test"
import type { Report, Trace } from "../src/features/insights/api.ts"
import { groupTraces, measures } from "../src/features/insights/metrics.ts"

function report(
  period: Report["period"],
  time_zone: string,
  start?: string,
  end?: string
): Report {
  return {
    uuid: "report",
    state: "complete",
    error: "",
    due_at: null,
    through_ms: null,
    gmt_create: "2026-12-12T00:00:00Z",
    summary: "",
    summary_at: null,
    direction: "negative",
    question: "",
    model_connection_uuid: "model",
    interval_minutes: null,
    days: period === "yesterday" ? 1 : 7,
    sample_size: 40,
    errors_only: false,
    record_execution: false,
    period,
    time_zone,
    window_start_ms: start ? Date.parse(start) : null,
    window_end_ms: end ? Date.parse(end) : null,
    categories: [
      { name: "order.status", description: "Order", subcategories: [] },
      { name: "returns", description: "Return", subcategories: [] },
    ],
    matched: 500,
    sampled: 40,
    analyzed: 40,
    traces: [],
  }
}

function trace(time: string, category = "order.status"): Trace {
  const start_ms = Date.parse(time)
  return {
    start_ms,
    end_ms: start_ms + 100,
    trace_id: String(start_ms),
    category,
    subcategory: "lookup",
    outcome: "problem",
    reason: "",
    comparison_id: "",
    duration_ms: 100,
    total_tokens: null,
    is_error: null,
    truncated: false,
  }
}

test("yesterday counts only the supplied samples within the local day", () => {
  const job = report(
    "yesterday",
    "Asia/Shanghai",
    "2026-12-11T00:00:00+08:00",
    "2026-12-12T00:00:00+08:00"
  )
  job.traces = [trace("2026-12-11T04:20:00Z")]
  const { hourly, series, topics } = groupTraces(job, [
    trace("2026-12-11T16:00:00Z"),
    trace("2026-12-11T15:59:59.999Z", "returns"),
    trace("2026-12-10T16:01:00Z", "returns"),
    trace("2026-12-10T16:00:00Z"),
    trace("2026-12-10T15:59:59.999Z"),
  ])
  assert.equal(hourly, true)
  assert.equal(series.length, 24)
  assert.equal(series[0].label, "00:00")
  assert.equal(series[23].label, "23:00")
  assert.deepEqual(series[0].counts, { topic0: 1, topic1: 1 })
  assert.deepEqual(series[23].counts, { topic1: 1 })
  assert.ok(series.slice(1, 23).every((p) => !Object.keys(p.counts).length))
  assert.deepEqual(
    topics.map((t) => [t.index, t.rows.length]),
    [
      [1, 2],
      [0, 1],
    ]
  )
})

test("yesterday skips a spring gap and separates both fall-back hours", () => {
  const spring = report(
    "yesterday",
    "America/New_York",
    "2026-03-08T00:00:00-05:00",
    "2026-03-09T00:00:00-04:00"
  )
  const gap = groupTraces(spring, []).series
  assert.equal(gap.length, 23)
  assert.equal(gap[1].label, "01:00")
  assert.equal(gap[2].label, "03:00")
  const fall = report(
    "yesterday",
    "America/New_York",
    "2026-11-01T00:00:00-04:00",
    "2026-11-02T00:00:00-05:00"
  )
  const { series } = groupTraces(fall, [
    trace("2026-11-01T01:00:00-05:00", "returns"),
    trace("2026-11-01T01:59:59-04:00"),
  ])
  assert.equal(series.length, 25)
  assert.equal(new Set(series.map((p) => p.key)).size, 25)
  assert.equal(new Set(series.map((p) => p.label)).size, 25)
  assert.match(series[1].label, /^01:00/)
  assert.match(series[2].label, /^01:00/)
  assert.deepEqual(series[1].counts, { topic0: 1 })
  assert.deepEqual(series[2].counts, { topic1: 1 })
})

test("a half-hour DST shift keeps the following hours on the local clock", () => {
  const job = report(
    "yesterday",
    "Australia/Lord_Howe",
    "2026-10-04T00:00:00+10:30",
    "2026-10-05T00:00:00+11:00"
  )
  const { series } = groupTraces(job, [trace("2026-10-04T02:45:00+11:00")])
  assert.equal(series.length, 24)
  assert.equal(series[2].label, "02:30")
  assert.equal(series[2].counts.topic0, 1)
  assert.equal(series[3].label, "03:00")
})

test("previous week includes all seven local dates over a DST change", () => {
  const job = report(
    "previous_week",
    "America/New_York",
    "2026-10-26T00:00:00-04:00",
    "2026-11-02T00:00:00-05:00"
  )
  const { hourly, series } = groupTraces(job, [
    trace("2026-11-02T04:59:59Z"),
    trace("2026-11-01T06:15:00Z"),
    trace("2026-10-26T04:00:00Z"),
  ])
  assert.equal(hourly, false)
  assert.deepEqual(
    series.map((p) => p.label),
    ["10/26", "10/27", "10/28", "10/29", "10/30", "10/31", "11/01"]
  )
  assert.deepEqual(
    series.map((p) => p.counts.topic0 ?? 0),
    [1, 0, 0, 0, 0, 0, 2]
  )
})

test("incomplete windows and rolling jobs show only observed local periods", () => {
  const partial = report(
    "previous_week",
    "Asia/Shanghai",
    "2026-12-28T00:00:00+08:00"
  )
  const { hourly, series } = groupTraces(partial, [
    trace("2027-01-01T00:30:00Z"),
    trace("2026-12-29T23:00:00Z"),
  ])
  assert.equal(hourly, false)
  assert.deepEqual(
    series.map((p) => p.key),
    ["2026-12-30", "2027-01-01"]
  )
  const rolling = report("rolling", "Asia/Shanghai")
  const hours = groupTraces(rolling, [
    trace("2026-12-10T03:01:00Z"),
    trace("2026-12-09T23:30:00Z"),
  ])
  assert.equal(hours.hourly, true)
  assert.deepEqual(
    hours.series.map((p) => p.label),
    ["07:00", "11:00"]
  )
  assert.deepEqual(groupTraces(rolling, []).series, [])
})

test("P50 and error rate distinguish missing measurements from zero", () => {
  const row = trace("2026-12-10T00:00:00Z")
  assert.deepEqual(measures([row]), {
    duration: 100,
    tokens: null,
    errorRate: null,
  })
  assert.deepEqual(
    measures([
      row,
      { ...row, duration_ms: 0, total_tokens: 0, is_error: false },
      { ...row, duration_ms: null, total_tokens: 50, is_error: true },
    ]),
    { duration: 0, tokens: 0, errorRate: 0.5 }
  )
})
