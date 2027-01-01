import assert from "node:assert/strict"
import test from "node:test"
import { AVA } from "@antv/ava/browser"
import type { OTelSpan } from "../src/components/traces-otel/types"
import {
  analyze,
  modelRows,
} from "../src/components/traces/assistant/analysis.ts"
import {
  type EvidenceRow,
  langfuseSpans,
  nativeSpans,
} from "../src/components/traces/assistant/evidence.ts"

const empty: EvidenceRow = {
  id: "unmeasured",
  name: "Wrapper",
  parentId: null,
  status: "unknown",
  durationMs: null,
  tokens: null,
  startMs: null,
  model: null,
}
const run = (rows: EvidenceRow[]) => analyze(rows, new AbortController().signal)

test("AVA profiles missing observations separately from zero and ranks over the entire tool group", async () => {
  const rows: EvidenceRow[] = [
    { ...empty, callType: "other", model: "not-a-model-call" },
    ...Array.from(
      { length: 120 },
      (_, i): EvidenceRow => ({
        ...empty,
        id: String(i),
        callType: "tool",
        tool: "fetch",
        status: i >= 113 ? "error" : "ok",
        durationMs: i,
        tokens: i === 8 ? 0 : null,
      })
    ),
    { ...empty, callType: "tool", tool: "fetch" },
  ]
  const stats = await run(rows)
  assert.deepEqual(stats.profile, {
    missingDuration: 2,
    missingStatus: 2,
    missingTokens: 121,
    p50Ms: 59,
    maxMs: 119,
  })
  assert.deepEqual(stats.groups, [
    {
      kind: "tool",
      label: "fetch",
      total: 121,
      measured: 120,
      p50Ms: 59,
      p95Ms: 113,
      knownStatus: 120,
      errors: 7,
      knownTokens: 1,
      tokenSum: 0,
      errorRefs: [115, 116, 117, 118, 119],
      latencyRefs: [121, 120, 119, 118, 117],
      tokenRefs: [10],
      refs: [2, 3, 4, 5, 6],
    },
  ])
  assert.deepEqual(stats.byType.tool.errors, stats.groups[0].errorRefs)
  assert.equal(stats.summary.duration_p95_ms, 113)
  assert.equal(modelRows(rows, stats).length, 100)
})

test("group memberships can overlap without duplicating the same media type or mixing dimensions", async () => {
  const rows: EvidenceRow[] = [
    {
      ...empty,
      id: "1",
      name: "__proto__",
      callType: "tool",
      skill: "lookup",
      status: "error",
      media: ["audio", "image", "audio"],
    },
    {
      ...empty,
      id: "2",
      callType: "model",
      model: "lookup",
      tokens: 12,
      media: ["audio"],
    },
    { ...empty, id: "3", callType: "model", model: "lookup", tokens: 2 },
    { ...empty, id: "4", callType: "model", model: "unknown" },
  ]
  const { groups } = await run(rows)
  assert.deepEqual(
    groups.map((g) => [g.kind, g.label, g.total, g.tokenSum, g.refs]),
    [
      ["tool", "__proto__", 1, null, [1]],
      ["skill", "lookup", 1, null, [1]],
      ["media", "audio", 2, 12, [1, 2]],
      ["media", "image", 1, null, [1]],
      ["model", "lookup", 2, 14, [2, 3]],
    ]
  )
  assert.equal(groups[0].p95Ms, null)
  assert.equal(groups[0].p50Ms, null)
  assert.equal(groups[4].knownStatus, 0)
})

test("MCP metadata groups native and Langfuse tools, keeping labels out of AVA and model projections", async (t) => {
  const attrs = {
    "gen_ai.span.kind": "TOOL",
    "agentic.tool.raw_name": "mcp__private-server__fetch",
    "gen_ai.tool.description": "sensitive description",
  }
  const native = [
    {
      trace_id: "trace",
      span_id: "private-id",
      name: "call",
      attributes: attrs,
    },
  ]
  const observation = {
    id: "other-id",
    type: "TOOL",
    name: "call",
    startTime: "2026-01-01T00:00:01Z",
    parentObservationId: null,
    endTime: null,
    level: "DEFAULT",
    usage: null,
    latency: null,
    totalCost: null,
    model: null,
    input: null,
    output: null,
    metadata: { attributes: attrs },
  }
  const source = t.mock.method(AVA.prototype, "source")
  for (const rows of [nativeSpans(native), langfuseSpans([observation])]) {
    const stats = await run(rows)
    assert.deepEqual(
      stats.groups.map((g) => [g.kind, g.label]),
      [
        ["tool", "private-server.fetch"],
        ["mcp", "private-server"],
      ]
    )
    assert.doesNotMatch(
      JSON.stringify(source.mock.calls.at(-1)?.arguments),
      /private|sensitive|fetch|other-id/
    )
    assert.doesNotMatch(
      JSON.stringify(modelRows(rows, stats)),
      /private|sensitive|fetch|other-id/
    )
  }
  for (const rows of [
    nativeSpans(native, true),
    langfuseSpans([observation], true),
  ])
    assert.doesNotMatch(
      JSON.stringify((await run(rows)).groups),
      /private|sensitive|fetch/
    )
})

test("nested model generations and duplicate reporters withhold additive subtotals", async () => {
  const model: EvidenceRow = {
    ...empty,
    id: "parent",
    callType: "model",
    model: "m",
    tokens: 30,
  }
  const wrapper = { ...empty, id: "wrapper", parentId: "parent" }
  const child = { ...model, id: "child", parentId: "wrapper", tokens: 10 }
  for (const rows of [
    [model, wrapper, child],
    [model, model],
  ]) {
    const {
      groups: [group],
    } = await run(rows)
    assert.equal(group.knownTokens, 2)
    assert.equal(group.tokenSum, null)
  }
})

test("unique tools beyond AVA's default row and field limits are still included", async () => {
  const rows = Array.from(
    { length: 5000 },
    (_, i): EvidenceRow => ({
      ...empty,
      id: String(i),
      name: "tool-" + i,
      callType: "tool",
      status: i === 4999 ? "error" : "ok",
    })
  )
  const { groups } = await run(rows)
  assert.equal(groups.length, rows.length)
  assert.deepEqual(groups.at(-1)?.errorRefs, [5000])
})

test("unsupported profiling keeps local answers usable while cancellation still propagates", async (t) => {
  const controller = new AbortController()
  const profile = t.mock.method(AVA.prototype, "profile", async () => {
    throw new Error("Unsupported profiling")
  })
  const rows = [
    empty,
    { ...empty, durationMs: 0, tokens: 0, status: "ok" as const },
  ]
  assert.deepEqual((await run(rows)).profile, {
    missingDuration: 1,
    missingTokens: 1,
    missingStatus: 1,
    p50Ms: 0,
    maxMs: 0,
  })
  profile.mock.mockImplementationOnce(async () => {
    controller.abort()
    throw controller.signal.reason
  })
  await assert.rejects(analyze(rows, controller.signal), { name: "AbortError" })
})

const epoch = 1_790_000_000_000_000_000n
type Call = Omit<Partial<OTelSpan>, "attributes"> & {
  tool?: string
  service?: string | null
  attributes?: Record<string, unknown>
  // Milliseconds from the first span. Fractions keep nanosecond boundaries.
  at: [number | null, number | null]
}

const nanos = (ms: number) => String(epoch + BigInt(Math.round(ms * 1e6)))

function call(status: string, at: Call["at"], overrides: Partial<Call> = {}) {
  const { tool = "A", service = "agent", attributes, ...span } = overrides
  const [start, end] = at
  return {
    trace_id: "trace",
    span_id: [tool, start, end].join("-"),
    parent_span_id: "root",
    name: "execute_tool",
    status: { code: status, message: "" },
    ...(start === null ? {} : { start_time_unix_nano: nanos(start) }),
    ...(end === null ? {} : { end_time_unix_nano: nanos(end) }),
    resource: service === null ? {} : { "service.name": service },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "gen_ai.tool.name": tool,
      ...attributes,
    },
    ...span,
  } satisfies OTelSpan
}

// The spans become references [1], [2], ... in start order.
const runsOf = async (spans: OTelSpan[]) =>
  (await run(nativeSpans(spans))).failureRuns.map(
    ({ first, refs, successRef }) => [first, refs, successRef]
  )

test("failures in a row keep the totals, stop at the first success and make no request", async (t) => {
  const request = t.mock.method(globalThis, "fetch", () => {
    throw new Error("unexpected request")
  })
  const rows = nativeSpans([
    call("ERROR", [0, 10]),
    call("ERROR", [20, 30]),
    call("OK", [40, 50]),
    call("ERROR", [60, 70], { tool: "B" }),
    call("ERROR", [80, 90]),
  ])
  const stats = await run(rows)
  assert.deepEqual(
    stats.groups.map((g) => [g.label, g.errors, g.total, g.errorRefs]),
    [
      ["A", 3, 4, [1, 2, 5]],
      ["B", 1, 1, [4]],
    ]
  )
  assert.deepEqual(stats.failureRuns, [
    { label: "A", service: "agent", first: 1, refs: [1, 2], successRef: 3 },
  ])
  assert.equal(request.mock.callCount(), 0)
  // Order evidence stays in the page even when a model question follows.
  assert.doesNotMatch(
    JSON.stringify(modelRows(rows, stats)),
    /service|interval/
  )
})

test("a run never crosses another tool, parent, service or unconfirmed outcome", async () => {
  const pair = (between: OTelSpan, last: Partial<Call> = {}) => [
    call("ERROR", [0, 10]),
    between,
    call("ERROR", [40, 50], last),
  ]
  const other = call("ERROR", [20, 30], { tool: "B" })
  const cases: Record<string, OTelSpan[]> = {
    "another tool": pair(other),
    "a successful other tool": pair(call("OK", [20, 30], { tool: "B" })),
    "an unknown status": pair(call("UNSET", [20, 30])),
    "an unidentified tool": pair(call("ERROR", [20, 30], { tool: "unknown" })),
    "another service in between": pair(
      call("ERROR", [20, 30], { service: "worker" })
    ),
    "another parent": [
      call("ERROR", [0, 10]),
      call("ERROR", [20, 30], { parent_span_id: "other" }),
    ],
    "another service": [
      call("ERROR", [0, 10]),
      call("ERROR", [20, 30], { service: "worker" }),
    ],
    "a service reported once": [
      call("ERROR", [0, 10]),
      call("ERROR", [20, 30], { service: null }),
    ],
    "no parent": [
      call("ERROR", [0, 10], { parent_span_id: undefined }),
      call("ERROR", [20, 30], { parent_span_id: undefined }),
    ],
  }
  for (const [reason, spans] of Object.entries(cases))
    assert.deepEqual(await runsOf(spans), [], reason)
  // The other tool's success does not follow up on the failures before it.
  assert.deepEqual(
    await runsOf([
      call("ERROR", [0, 10]),
      call("ERROR", [20, 30]),
      call("OK", [40, 50], { tool: "B" }),
      call("OK", [60, 70]),
    ]),
    [[1, [1, 2], undefined]]
  )
})

test("overlapping calls and missing timings leave the order unconfirmed", async () => {
  const cases: Record<string, OTelSpan[]> = {
    "overlapping attempts": [
      call("ERROR", [0, 30]),
      call("ERROR", [20, 40]),
      call("OK", [50, 60]),
    ],
    "equal starts": [call("ERROR", [0, 0]), call("ERROR", [0, 10])],
    "a long call spanning both attempts": [
      call("OK", [0, 100], { tool: "B" }),
      call("ERROR", [10, 20]),
      call("ERROR", [30, 40]),
    ],
    "an earlier call with no recorded end": [
      call("ERROR", [0, null]),
      call("ERROR", [20, 30]),
    ],
    "an end before its start": [
      call("ERROR", [10, 5]),
      call("ERROR", [20, 30]),
    ],
    "a sibling with no recorded start": [
      call("ERROR", [0, 10]),
      call("ERROR", [20, 30]),
      call("OK", [null, null], { tool: "B" }),
    ],
    "a 100 ns overlap": [call("ERROR", [0, 10.0001]), call("ERROR", [10, 30])],
  }
  for (const [reason, spans] of Object.entries(cases))
    assert.deepEqual(await runsOf(spans), [], reason)
  assert.deepEqual(
    await runsOf([
      call("ERROR", [0, 10]),
      call("ERROR", [10, 30.0001]),
      call("ERROR", [30.0001, 40]),
      // Two concurrent calls cannot supply "the" next success.
      call("OK", [50, 70]),
      call("OK", [60, 80]),
    ]),
    [[1, [1, 2, 3], undefined]],
    "touching boundaries stay in order at nanosecond precision"
  )
  assert.deepEqual(
    await runsOf([call("ERROR", [0, 10]), call("ERROR", [20, null])]),
    [[1, [1, 2], undefined]],
    "nothing follows the open call, so its order is known"
  )
})

test("wrappers, model calls, untyped records and other parents do not hide a run", async () => {
  const model = { "gen_ai.span.kind": "LLM", "gen_ai.tool.name": undefined }
  assert.deepEqual(
    await runsOf([
      call("OK", [0, 60], { tool: "wrapper", span_id: "wrapper" }),
      call("ERROR", [10, 20], { parent_span_id: "wrapper" }),
      call("ERROR", [21, 30], { parent_span_id: "wrapper" }),
      call("OK", [40, 50], { parent_span_id: "wrapper" }),
    ]),
    [[1, [2, 3], 4]]
  )
  assert.deepEqual(
    await runsOf([
      call("OK", [0, 5], { attributes: model }),
      call("ERROR", [10, 20]),
      call("ERROR", [12, 18], { tool: "B", parent_span_id: "A-10-20" }),
      call("OK", [20, 30], { attributes: model }),
      call("ERROR", [30, 40]),
      call("OK", [32, 38], { tool: "C", parent_span_id: "elsewhere" }),
      call("UNSET", [40, 50], {
        attributes: { ...model, "gen_ai.span.kind": undefined },
      }),
      call("OK", [50, 60]),
    ]),
    [[1, [2, 5], 8]]
  )
})

test("dense runs keep the existing totals and the first and last references", async () => {
  const stats = await run(
    nativeSpans(
      Array.from({ length: 1500 }, (_, i) =>
        call(i % 3 === 2 ? "OK" : "ERROR", [i * 10, i * 10 + 1])
      )
    )
  )
  assert.equal(stats.groups[0].errors, 1000)
  assert.equal(stats.failureRuns.length, 500)
  const label = { label: "A", service: "agent" }
  assert.deepEqual(stats.failureRuns[0], {
    ...label,
    first: 1,
    refs: [1, 2],
    successRef: 3,
  })
  assert.deepEqual(stats.failureRuns.at(-1), {
    ...label,
    first: 1498,
    refs: [1498, 1499],
    successRef: 1500,
  })
})

test("Langfuse calls use resource services and withhold masked or uncertain sequences", async () => {
  const observation = (id: number, level: string, service = "agent") => ({
    id: String(id),
    type: "TOOL",
    name: "A",
    startTime: "2026-01-01T00:00:0" + id + "Z",
    endTime: "2026-01-01T00:00:0" + id + ".500Z",
    parentObservationId: "root",
    level,
    statusCode: level === "ERROR" ? null : "OK",
    usage: null,
    latency: null,
    totalCost: null,
    model: null,
    input: null,
    output: null,
    metadata: { resourceAttributes: { "service.name": service } },
  })
  const items = [
    observation(1, "ERROR"),
    observation(2, "ERROR"),
    observation(3, "DEFAULT"),
  ]
  const { failureRuns } = await run(langfuseSpans(items))
  assert.deepEqual(failureRuns, [
    { label: "A", service: "agent", first: 1, refs: [1, 2], successRef: 3 },
  ])
  const split = [items[0], observation(2, "ERROR", "worker")]
  const uncertain = [items[0], { ...items[1], parentMissing: true }]
  for (const rows of [
    langfuseSpans(split),
    langfuseSpans(uncertain),
    langfuseSpans(items, true),
    nativeSpans([call("ERROR", [0, 10]), call("ERROR", [20, 30])], true),
  ])
    assert.deepEqual((await run(rows)).failureRuns, [])
})
