import assert from "node:assert/strict"
import test from "node:test"
import { nativeSpans } from "../src/components/traces/assistant/evidence.ts"
import {
  analyze,
  detectConsecutiveToolFailures,
} from "../src/components/traces/assistant/analysis.ts"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"

const base = 1790000000000000000n
const root: OTelSpan = {
  span_id: "root",
  trace_id: "fixture",
  name: "Agent",
  start_time_unix_nano: String(base),
  end_time_unix_nano: String(base + 1000n),
  attributes: { "gen_ai.span.kind": "AGENT" },
}
const item = (
  i: number,
  opts: {
    service?: string
    end?: boolean
    tool?: string
    status?: "OK" | "ERROR"
    parent?: string
  } = {}
): OTelSpan => {
  const start = base + BigInt(i * 100)
  return {
    span_id: `call-${i}`,
    trace_id: "fixture",
    parent_span_id: opts.parent ?? "root",
    name: opts.tool ?? "A",
    start_time_unix_nano: String(start),
    ...(opts.end === false ? {} : { end_time_unix_nano: String(start + 40n) }),
    status: { code: opts.status ?? "ERROR", message: "" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "gen_ai.tool.name": opts.tool ?? "A",
    },
    ...(opts.service ? { resource: { "service.name": opts.service } } : {}),
  }
}
const services = { service: "svc-a" }
test("real evidence pipeline: canonical five calls and no model requests", async () => {
  const rows = nativeSpans([
    root,
    item(1, services),
    item(2, services),
    item(3, { ...services, status: "OK" }),
    item(4, { ...services, tool: "B" }),
    item(5, services),
  ])
  const before = globalThis.fetch
  let calls = 0
  globalThis.fetch = (async () => {
    calls++
    throw new Error("unexpected network")
  }) as typeof fetch
  try {
    const result = await analyze(rows, new AbortController().signal)
    assert.equal(
      result.groups.find((g) => g.kind === "tool" && g.label === "A")?.errors,
      3
    )
    assert.deepEqual(
      result.consecutiveToolFailures.map((r) => [
        r.refs,
        r.immediateSuccessRef,
      ]),
      [[[2, 3], 4]]
    )
    assert.equal(calls, 0)
  } finally {
    globalThis.fetch = before
  }
})
test("indeterminate service cannot prove calls share the same service", () => {
  const rows = nativeSpans([root, item(1), item(2)])
  assert.deepEqual(
    rows.slice(1).map((r) => r.service),
    [undefined, undefined]
  )
  const actual = detectConsecutiveToolFailures(rows)
  console.log("MISSING_SERVICE", JSON.stringify(actual))
  assert.deepEqual(actual, [])
})
test("missing first end/duration leaves overlap indeterminate", () => {
  const rows = nativeSpans([
    root,
    item(1, { ...services, end: false }),
    item(2, services),
  ])
  assert.equal(rows[1].durationMs, null)
  assert.equal(rows[1].endNs, undefined)
  const actual = detectConsecutiveToolFailures(rows)
  console.log("MISSING_END", JSON.stringify(actual))
  assert.deepEqual(actual, [])
})
test("non-overlap with complete identity and exactly touching boundary is accepted", () => {
  const one = item(1, services),
    two = item(2, services)
  one.end_time_unix_nano = two.start_time_unix_nano
  const actual = detectConsecutiveToolFailures(nativeSpans([root, one, two]))
  assert.deepEqual(
    actual.map((r) => r.refs),
    [[2, 3]]
  )
})
test("one nanosecond overlap with complete evidence is rejected", () => {
  const one = item(1, services),
    two = item(2, services)
  one.end_time_unix_nano = String(BigInt(two.start_time_unix_nano!) + 1n)
  assert.deepEqual(
    detectConsecutiveToolFailures(nativeSpans([root, one, two])),
    []
  )
})

test("unknown service is a barrier but keeps a proven sequence after it", () => {
  const rows = nativeSpans([
    root,
    item(1, services),
    item(2),
    item(3, services),
    item(4, services),
    item(5, { ...services, status: "OK" }),
  ])
  const actual = detectConsecutiveToolFailures(rows)
  assert.deepEqual(
    actual.map((r) => [r.refs, r.immediateSuccessRef]),
    [[[4, 5], 6]]
  )
})
test("unknown end cannot be bridged into subsequent potential overlaps", () => {
  const rows = nativeSpans([
    root,
    item(1, { ...services, end: false }),
    item(2, services),
    item(3, services),
  ])
  assert.deepEqual(detectConsecutiveToolFailures(rows), [])
})
test("a fully proven run before a later unknown end is preserved", () => {
  const rows = nativeSpans([
    root,
    item(1, services),
    item(2, services),
    item(3, { ...services, status: "OK" }),
    item(4, { ...services, end: false }),
  ])
  const actual = detectConsecutiveToolFailures(rows)
  assert.deepEqual(
    actual.map((r) => [r.refs, r.immediateSuccessRef]),
    [[[2, 3], 4]]
  )
})
