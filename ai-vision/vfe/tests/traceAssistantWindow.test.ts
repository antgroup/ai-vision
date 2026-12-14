import assert from "node:assert/strict"
import test from "node:test"
import {
  analyzeWindow,
  type WindowMetrics,
} from "../src/components/traces/assistant/windowAnalysis.ts"
import type { NativeTraceMetricsResponse } from "../src/components/traces-otel/api.ts"

const range = { from: "1792108800000", to: "1792112400000" }
const filters = [{ field: "environment", op: "=", value: "preview" }]

function analyze(
  change?: (data: NativeTraceMetricsResponse, current: boolean) => void
) {
  const metrics: WindowMetrics = {
    agent_product: "Codex",
    agent_uuid: "agent",
    filters,
    async load(p) {
      const current = p.from === Number(range.from)
      assert.deepEqual(
        [p.from, p.to],
        current
          ? [1792108800000, 1792112400000]
          : [1792105200000, 1792108800000]
      )
      assert.equal(p.include_cost, false)
      assert.equal(p.groupBy, "model")
      assert.deepEqual(p.filters, filters)
      const data = {
        traceCount: 60,
        errorCount: current ? 12 : 5,
        latencyMs: { count: 60, p95: current ? 2640 : 842 },
        coverage: {
          billableCalls: 60,
          knownUsageCalls: current ? 53 : 57,
          knownTokens: current ? 11797 : 7474,
        },
        groups: [{ dimension: "model", value: "__proto__", callCount: 60 }],
        meta: {
          ...p,
          filters: JSON.stringify(filters),
          complete: true,
          timeBoundary: "fromInclusiveToExclusive",
        },
      } as NativeTraceMetricsResponse
      change?.(data, current)
      return { data }
    },
  }
  return analyzeWindow(range, metrics, new AbortController().signal)
}

test("AVA ranks full-window changes and uses trace and call denominators independently", async () => {
  const { questions, labels } = await analyze()
  assert.deepEqual(questions[0], {
    topic: "latency",
    previous: 842,
    current: 2640,
    delta: 1798,
  })
  const errors = questions[1]
  assert.equal(errors.topic, "errors")
  assert.equal(errors.current, 20)
  assert.equal(errors.previous, 500 / 60)
  assert.deepEqual(labels, ["__proto__"])
  const alternate = await analyze((d, now) => {
    d.latencyMs.p95 = 100
    d.errorCount = now ? 48 : 0
    d.coverage.billableCalls = 120
    d.groups[0].callCount = 120
  })
  assert.equal(alternate.questions[0].topic, "errors")
  const coverage = alternate.questions.find((q) => q.topic === "tokens")
  assert.equal(coverage?.current, 5300 / 120)
})

test("missing measurements and zero remain distinct across empty windows", async () => {
  const { questions, current } = await analyze((d, now) => {
    d.traceCount = now ? 1 : 0
    d.errorCount = 0
    d.latencyMs = {
      count: now ? 1 : 0,
      p95: now ? 0 : null,
      mean: now ? 0 : null,
    }
    d.coverage = {
      billableCalls: now ? 1 : 0,
      knownUsageCalls: now ? 1 : 0,
      knownTokens: 0,
    }
    if (now) d.groups[0].callCount = 1
    else d.groups = []
  })
  assert.deepEqual(
    questions.find((q) => q.topic === "latency"),
    { topic: "latency", current: 0, previous: null, delta: null }
  )
  assert.deepEqual(
    questions.find((q) => q.topic === "tokens"),
    { topic: "tokens", current: 100, previous: null, delta: null }
  )
  assert.equal(current.coverage.knownTokens, 0)
})

test("model movement ranks all groups before limiting the chart and keeps untrusted labels out of AVA", async () => {
  const { labels, questions } = await analyze((d, now) => {
    d.groups = Array.from({ length: 235 }, (_, i) => ({
      ...d.groups[0],
      value: i === 234 ? "a ` ' <img>" : String(i),
      callCount: 1,
    }))
    if (now) d.groups[234].callCount += 500
    else d.groups[0].callCount += 500
    d.coverage.billableCalls = 735
  })
  const comparison = questions.find((q) => q.topic === "models")
  assert.equal(comparison?.models.length, 5)
  assert.deepEqual(
    comparison?.models
      .slice(0, 2)
      .map((m) => labels[m.id])
      .sort(),
    ["0", "a ` ' <img>"]
  )
  assert.ok(!JSON.stringify(questions).includes("<img>"))
})

test("neither a partial population nor a changed query scope can answer a full-window question", async () => {
  const faults: ((d: NativeTraceMetricsResponse) => void)[] = [
    (d) => (d.meta.complete = false),
    (d) => d.meta.from++,
    (d) => (d.meta.timeBoundary = "closed"),
    (d) => (d.meta.agent_uuid = "another"),
    (d) => (d.meta.agent_product = "other"),
    (d) => (d.meta.filters = []),
    (d) => (d.errorCount = 61),
    (d) => (d.latencyMs.count = 0),
    (d) => (d.coverage.knownUsageCalls = 61),
    (d) => (d.groups = []),
  ]
  for (const fault of faults)
    await assert.rejects(
      analyze((d, now) => {
        if (!now) fault(d)
      })
    )
})

test("null and blank model names form one stable group across both windows", async () => {
  const { labels, questions } = await analyze((d, now) => {
    const values = now ? ["", "  ", null] : [null]
    d.groups = values.map((value) => ({
      ...d.groups[0],
      value,
      callCount: 60 / values.length,
    }))
  })
  assert.deepEqual(labels, [null])
  assert.deepEqual(questions.find((q) => q.topic === "models")?.models, [
    { id: 0, previous: 60, current: 60 },
  ])
})

test("nested generation reports keep call coverage but cannot supply an additive subtotal", async () => {
  const { previous, current, questions } = await analyze((d, now) => {
    if (now)
      d.usage = {
        total: null,
        unknownReason: "ambiguous_nested_generations",
      } as NativeTraceMetricsResponse["usage"]
  })
  assert.equal(current.coverage.knownTokens, null)
  assert.equal(previous.coverage.knownTokens, 7474)
  assert.equal(questions.find((q) => q.topic === "tokens")?.current, 5300 / 60)
})
