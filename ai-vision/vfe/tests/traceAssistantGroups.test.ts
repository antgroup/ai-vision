import assert from "node:assert/strict"
import test from "node:test"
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
import { toolFailureRuns } from "../src/components/traces/assistant/grouping.ts"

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

const parent = { ...empty, id: "root", startMs: 0 }
function failure(
  position: number,
  patch: Partial<EvidenceRow> = {}
): EvidenceRow {
  return {
    ...empty,
    id: "span-" + position,
    parentId: parent.id,
    startMs: position * 10,
    durationMs: 10,
    callType: "tool",
    service: "catalog",
    tool: "search",
    status: "error",
    ...patch,
  }
}

test("AVA preserves all failures and links only consecutive tool calls and their immediate success", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", () => {
    throw new Error("Unexpected network request")
  })
  const source = t.mock.method(AVA.prototype, "source")
  const rows = [
    parent,
    failure(1),
    failure(2),
    failure(3, { status: "ok" }),
    failure(4, { tool: "cache" }),
    failure(5),
  ]
  const stats = await run(rows)
  assert.equal(stats.summary.error_count, 4)
  assert.equal(stats.groups[0].errors, 3)
  assert.deepEqual(stats.groups[0].errorRefs, [2, 3, 6])
  assert.deepEqual(stats.toolFailureRuns, [
    { first: 1, refs: [2, 3], successRef: 4 },
  ])
  assert.equal(fetch.mock.callCount(), 0)
  for (const value of [
    source.mock.calls[0].arguments,
    modelRows(rows, stats),
    stats.toolFailureRuns,
  ])
    assert.doesNotMatch(
      JSON.stringify(value),
      /catalog|search|cache|span-|root/
    )
})

test("an intervening call breaks the run even when it would be excluded by grouping or a failure filter", () => {
  const other = { ...parent, id: "other" }
  const interruptions: Partial<EvidenceRow>[] = [
    { tool: "cache" },
    { service: "another" },
    { parentId: other.id },
    { parentMissing: true },
    { parentId: null },
    { status: "unknown" },
    { status: "ok" },
    { callType: "model" },
    { callType: "unknown" },
    { durationMs: null },
    { tool: undefined },
    { service: undefined },
  ]
  for (const change of interruptions) {
    const rows = [parent, other, failure(1), failure(2, change), failure(3)]
    assert.deepEqual(toolFailureRuns(rows), [], JSON.stringify(change))
  }
  for (const change of [
    { parentId: "unloaded" },
    { parentId: null },
    { parentMissing: true },
    { id: "duplicate" },
    { tool: "redacted" },
    { service: "[REDACTED]" },
    { service: "unknown_service:node" },
    { service: "unknown" },
    { service: undefined },
    { tool: undefined },
  ]) {
    assert.deepEqual(
      toolFailureRuns([parent, failure(1, change), failure(2, change)]),
      [],
      JSON.stringify(change)
    )
  }
  assert.deepEqual(
    toolFailureRuns([parent, parent, failure(1), failure(2)]),
    []
  )
  assert.deepEqual(
    toolFailureRuns([
      parent,
      failure(1),
      failure(2),
      failure(3, { startMs: null }),
    ]),
    []
  )
})

test("ties, overlap clusters and concurrent successes never establish adjacency", () => {
  const runs = (...calls: EvidenceRow[]) => toolFailureRuns([parent, ...calls])
  assert.deepEqual(
    runs(
      failure(1, { durationMs: 0 }),
      failure(2, { startMs: 10 }),
      failure(3)
    ),
    []
  )
  assert.deepEqual(
    runs(failure(1), failure(2), failure(3, { startMs: 29, status: "ok" })),
    []
  )
  // The long first call overlaps several otherwise sequential calls. Only
  // the pair at or after its end can be ordered without ambiguity.
  assert.deepEqual(
    runs(
      failure(1, { durationMs: 40, tool: "cache" }),
      failure(2),
      failure(3),
      failure(4),
      failure(5),
      failure(6)
    ),
    [{ first: 5, refs: [6, 7] }]
  )
  const pair = [failure(1), failure(2)]
  for (const change of [
    { tool: "cache" },
    { service: "other" },
    { parentId: "unresolved" },
    { status: "unknown" as const },
    { durationMs: 11 },
  ]) {
    const next = failure(3, { status: "ok", ...change })
    assert.deepEqual(runs(...pair, next, failure(4, { status: "ok" })), [
      { first: 1, refs: [2, 3] },
    ])
  }
})

test("each maximal run retains every source beyond the five-reference ranking", async () => {
  const rows = [
    parent,
    ...Array.from({ length: 7 }, (_, i) => failure(i + 1)),
    failure(8, { status: "ok" }),
    failure(9),
    failure(10),
    failure(11, { status: "unknown" }),
  ]
  const stats = await run(rows)
  assert.equal(stats.groups[0].errors, 9)
  assert.equal(stats.groups[0].errorRefs.length, 5)
  assert.deepEqual(stats.toolFailureRuns, [
    { first: 1, refs: [2, 3, 4, 5, 6, 7, 8], successRef: 9 },
    { first: 9, refs: [10, 11] },
  ])
})

test("AVA keeps all 500 runs and the first and last source references across 1,500 sibling tools", async () => {
  const calls = Array.from({ length: 1500 }, (_, i) =>
    failure(i + 1, { durationMs: 1, status: i % 3 === 2 ? "ok" : "error" })
  )
  const stats = await analyze([parent, ...calls], new AbortController().signal)
  assert.equal(stats.total, 1501)
  assert.equal(stats.byType.tool.total, 1500)
  assert.equal(stats.groups[0].errors, 1000)
  assert.equal(stats.toolFailureRuns.length, 500)
  assert.deepEqual(stats.toolFailureRuns[0], {
    first: 1,
    refs: [2, 3],
    successRef: 4,
  })
  assert.deepEqual(stats.toolFailureRuns.at(-1), {
    first: 1498,
    refs: [1499, 1500],
    successRef: 1501,
  })
})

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
