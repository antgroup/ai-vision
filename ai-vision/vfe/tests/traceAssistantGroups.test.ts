import assert from "node:assert/strict"
import test from "node:test"
import { toolFailureRuns } from "../src/components/traces/assistant/grouping.ts"
import { AVA } from "@antv/ava/browser"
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

function failedTool(
  ref: number,
  changes: Partial<EvidenceRow> = {}
): EvidenceRow {
  return {
    ...empty,
    id: "call-" + ref,
    name: "fetch",
    tool: "search.fetch",
    mcp: "search",
    parentId: "root",
    callType: "tool",
    startMs: ref * 10,
    durationMs: 5,
    status: "error",
    ...changes,
  }
}

test("local tool failure runs use original references, retain the totals and separate the next success", async () => {
  const rows: EvidenceRow[] = [
    { ...empty, id: "root", callType: "other" },
    failedTool(1),
    failedTool(2),
    failedTool(3, { status: "ok" }),
    failedTool(4, { tool: "search.write" }),
    failedTool(5),
  ]
  const stats = await run(rows)
  assert.equal(
    stats.groups.find((group) => group.label === "search.fetch")?.errors,
    3
  )
  assert.deepEqual(stats.toolFailureRuns, [
    { first: 1, refs: [2, 3], successRef: 4 },
  ])
})

test("tool runs stop at another tool, service, parent, unknown status or ambiguous order", () => {
  for (const change of [
    { tool: "search.write" },
    { mcp: "cache" },
    { service: "gateway" },
    { parentId: "second" },
    { parentId: null },
    { parentMissing: true },
    { status: "unknown" },
    { status: "ok" },
    { tool: undefined },
    { startMs: null },
    { durationMs: null },
    { startMs: 10 },
    { startMs: 13 },
    { durationMs: 11 },
  ] as const) {
    const rows = [failedTool(1), failedTool(2, change), failedTool(3)]
    assert.deepEqual(toolFailureRuns(rows), [], JSON.stringify(change))
  }
  assert.deepEqual(
    toolFailureRuns([
      failedTool(1, { durationMs: 40 }),
      failedTool(2),
      failedTool(3),
      failedTool(4),
    ]),
    []
  )
})

test("a maximal run can exceed five citations and a later success is not a direct follow-up", () => {
  const calls = Array.from({ length: 7 }, (_, index) => failedTool(index + 1))
  calls.push(
    failedTool(8, { status: "unknown" }),
    failedTool(9, { status: "ok" }),
    failedTool(10),
    failedTool(11)
  )
  assert.deepEqual(toolFailureRuns(calls), [
    { first: 1, refs: [1, 2, 3, 4, 5, 6, 7] },
    { first: 10, refs: [10, 11] },
  ])
})

test("native service boundaries are local only and masked metadata cannot establish tool identity", async () => {
  const items = [1, 2].map((ref) => ({
    trace_id: "trace",
    span_id: "tool-" + ref,
    parent_span_id: "root",
    name: "fetch",
    start_time_unix_nano: String(ref * 10_000_000),
    end_time_unix_nano: String(ref * 10_000_000 + 2_000_000),
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": "fetch" },
    resource: { "service.name": "private-service-" + ref },
    status: { code: "ERROR", message: "" },
  }))
  const rows = nativeSpans(items)
  const stats = await run(rows)
  assert.equal(stats.groups[0].errors, 2)
  assert.deepEqual(stats.toolFailureRuns, [])
  assert.doesNotMatch(JSON.stringify(modelRows(rows, stats)), /private-service/)
  assert.doesNotMatch(
    JSON.stringify(nativeSpans(items, true)),
    /private-service/
  )
})

function timedTool(
  id: string,
  startNs: number,
  endNs: number,
  parent = "wrapper",
  code = "ERROR"
) {
  const origin = 1790000000000000000n
  return {
    trace_id: "trace",
    span_id: id,
    parent_span_id: parent,
    name: "fetch",
    status: { code, message: "" },
    start_time_unix_nano: String(origin + BigInt(startNs)),
    end_time_unix_nano: String(origin + BigInt(endNs)),
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.raw_name": "mcp__search__fetch",
    },
  }
}

test("a containing tool does not hide an ordered failure run among its children", async () => {
  const rows = nativeSpans([
    timedTool("wrapper", 0, 60_000_000, "root", "OK"),
    timedTool("first", 10_000_000, 20_000_000),
    timedTool("second", 21_000_000, 30_000_000),
    timedTool("last", 40_000_000, 50_000_000, "wrapper", "OK"),
  ])
  assert.deepEqual((await run(rows)).toolFailureRuns, [
    { first: 1, refs: [2, 3], successRef: 4 },
  ])
})

test("touching native spans at a modern epoch are consecutive", async () => {
  const rows = nativeSpans([
    timedTool("second", 10_000_000, 30_000_000),
    timedTool("first", 0, 10_000_000),
  ])
  assert.deepEqual((await run(rows)).toolFailureRuns, [
    { first: 1, refs: [1, 2] },
  ])
})

test("a 100 ns native overlap interrupts the failure run", async () => {
  const rows = nativeSpans([
    timedTool("first", 0, 20_000_000),
    timedTool("second", 19_999_900, 30_000_000),
  ])
  assert.deepEqual((await run(rows)).toolFailureRuns, [])
})
