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

const BASE_NS = 1_790_000_000_000_000_000n
const MS_NS = 1_000_000n

function nativeToolSpan(
  id: string,
  tool: string,
  startNs: bigint,
  endNs: bigint | undefined,
  code: "OK" | "ERROR" | "UNSET",
  options: { parent?: string; service?: string; durationNano?: string } = {}
) {
  return {
    trace_id: "trace",
    span_id: id,
    parent_span_id: options.parent ?? "root",
    name: tool,
    start_time_unix_nano: startNs.toString(),
    ...(endNs !== undefined ? { end_time_unix_nano: endNs.toString() } : {}),
    ...(options.durationNano !== undefined
      ? { duration_nano: options.durationNano }
      : {}),
    status: { code, message: "" },
    ...(options.service
      ? { resource: { "service.name": options.service } }
      : {}),
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": tool },
  }
}

test("detects consecutive tool failures, retains totals, flags positions 1-2 and reports immediate success at 3 separately", async (t) => {
  const spans = [
    nativeToolSpan("a-1", "tool-a", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR", {
      service: "svc-alpha",
    }),
    nativeToolSpan(
      "a-2",
      "tool-a",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR",
      { service: "svc-alpha" }
    ),
    nativeToolSpan(
      "a-3",
      "tool-a",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "OK",
      { service: "svc-alpha" }
    ),
    nativeToolSpan(
      "b-1",
      "tool-b",
      BASE_NS + 30n * MS_NS,
      BASE_NS + 40n * MS_NS,
      "ERROR",
      { service: "svc-alpha" }
    ),
    nativeToolSpan(
      "a-4",
      "tool-a",
      BASE_NS + 40n * MS_NS,
      BASE_NS + 50n * MS_NS,
      "ERROR",
      { service: "svc-alpha" }
    ),
  ]
  const source = t.mock.method(AVA.prototype, "source")
  const rows = nativeSpans(spans)
  const stats = await run(rows)
  const groupA = stats.groups.find(
    (g) => g.kind === "tool" && g.label === "tool-a"
  )
  const groupB = stats.groups.find(
    (g) => g.kind === "tool" && g.label === "tool-b"
  )
  assert.ok(groupA)
  assert.ok(groupB)
  assert.equal(groupA.total, 4)
  assert.equal(groupA.errors, 3)
  assert.deepEqual(groupA.errorRefs, [1, 2, 5])
  assert.deepEqual(groupA.consecutiveFailures, {
    runCount: 1,
    failureCount: 2,
    maxRunLength: 2,
    runs: [
      {
        count: 2,
        firstRef: 1,
        lastRef: 2,
        refs: [1, 2],
        immediateSuccessRef: 3,
      },
    ],
  })
  assert.equal(groupB.errors, 1)
  assert.equal(groupB.consecutiveFailures, undefined)
  // Keep service names, tool names and span IDs out of AVA and model payloads.
  assert.doesNotMatch(
    JSON.stringify(source.mock.calls.at(-1)?.arguments),
    /svc-alpha|tool-a|tool-b|a-1/
  )
  assert.doesNotMatch(
    JSON.stringify(modelRows(rows, stats)),
    /svc-alpha|a-1|startNs|endNs/
  )
  // Masked spans omit sensitive service and tool names.
  const maskedRows = nativeSpans(spans, true)
  assert.equal(
    maskedRows.every((r) => r.service === undefined),
    true
  )
})

test("splits consecutive tool failures across different tools, parents, missing parents, services, unknown status and ambiguous order", async () => {
  // 1. Different tool between failures: A fail, B fail, A fail
  const interrupted = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR"),
    nativeToolSpan(
      "b1",
      "B",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR"
    ),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR"
    ),
  ])
  const interruptedStats = await run(interrupted)
  const interruptedA = interruptedStats.groups.find((g) => g.label === "A")
  assert.equal(interruptedA?.errors, 2)
  assert.equal(interruptedA?.consecutiveFailures, undefined)

  // 2. Different parents
  const diffParents = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR", {
      parent: "p1",
    }),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR",
      { parent: "p2" }
    ),
  ])
  assert.equal(
    (await run(diffParents)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  // 3. Missing parent links (Langfuse parentMissing)
  const missingParentRows: EvidenceRow[] = [
    {
      ...empty,
      id: "m1",
      callType: "tool",
      tool: "A",
      parentId: null,
      parentMissing: true,
      status: "error",
      startMs: 0,
      durationMs: 10,
    },
    {
      ...empty,
      id: "m2",
      callType: "tool",
      tool: "A",
      parentId: null,
      parentMissing: true,
      status: "error",
      startMs: 10,
      durationMs: 10,
    },
  ]
  assert.equal(
    (await run(missingParentRows)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  // 4. Different services (and service mismatch on immediate success)
  const diffServices = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR", {
      service: "svc-1",
    }),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR",
      { service: "svc-2" }
    ),
  ])
  assert.equal(
    (await run(diffServices)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  const diffServiceSuccess = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR", {
      service: "svc-1",
    }),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR",
      { service: "svc-1" }
    ),
    nativeToolSpan(
      "a3",
      "A",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "OK",
      { service: "svc-2" }
    ),
  ])
  assert.equal(
    (await run(diffServiceSuccess)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures?.runs[0].immediateSuccessRef,
    null
  )

  // 5. Unknown status splits failure run and prevents immediate success
  const unknownSplit = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR"),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "UNSET"
    ),
    nativeToolSpan(
      "a3",
      "A",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR"
    ),
  ])
  assert.equal(
    (await run(unknownSplit)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  // 6. Equal start timestamps and missing end timestamp on earlier call
  const equalStart = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR"),
    nativeToolSpan("a2", "A", BASE_NS, BASE_NS + 20n * MS_NS, "ERROR"),
  ])
  assert.equal(
    (await run(equalStart)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  const missingEnd = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, undefined, "ERROR"),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR"
    ),
  ])
  assert.equal(
    (await run(missingEnd)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  // 7. Untimed sibling tool under the same parent makes ordering ambiguous
  const untimedSibling = nativeSpans([
    nativeToolSpan("a1", "A", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR"),
    {
      trace_id: "trace",
      span_id: "b-untimed",
      parent_span_id: "root",
      name: "B",
      status: { code: "OK", message: "" },
      attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": "B" },
    },
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR"
    ),
  ])
  assert.equal(
    (await run(untimedSibling)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )
})

test("dense trace with 1,500 consecutive tool calls (500x error, error, ok) stays within AVA byte budget and preserves exact totals and first/last run refs", async () => {
  const spans = Array.from({ length: 1500 }, (_, i) => {
    const start = BASE_NS + BigInt(i) * 10n * MS_NS
    const end = start + 10n * MS_NS
    const code = i % 3 === 2 ? "OK" : "ERROR"
    return nativeToolSpan(`call-${i + 1}`, "dense.tool", start, end, code, {
      parent: "root",
      service: "worker",
    })
  })
  const rows = nativeSpans(spans)
  const stats = await run(rows)
  assert.equal(stats.total, 1500)
  assert.equal(stats.byType.tool.total, 1500)
  assert.equal(stats.byType.tool.summary.error_count, 1000)
  assert.equal(stats.groups.length, 1)
  const [group] = stats.groups
  assert.equal(group.total, 1500)
  assert.equal(group.knownStatus, 1500)
  assert.equal(group.errors, 1000)
  assert.deepEqual(group.consecutiveFailures, {
    runCount: 500,
    failureCount: 1000,
    maxRunLength: 2,
    runs: [
      {
        count: 2,
        firstRef: 1,
        lastRef: 2,
        refs: [1, 2],
        immediateSuccessRef: 3,
      },
      {
        count: 2,
        firstRef: 4,
        lastRef: 5,
        refs: [4, 5],
        immediateSuccessRef: 6,
      },
      {
        count: 2,
        firstRef: 7,
        lastRef: 8,
        refs: [7, 8],
        immediateSuccessRef: 9,
      },
      {
        count: 2,
        firstRef: 10,
        lastRef: 11,
        refs: [10, 11],
        immediateSuccessRef: 12,
      },
      {
        count: 2,
        firstRef: 1498,
        lastRef: 1499,
        refs: [1498, 1499],
        immediateSuccessRef: 1500,
      },
    ],
  })

  // Also verify a single long streak (100 failures + 1 success) bounds refs while keeping first and last ref.
  const longStreak = nativeSpans(
    Array.from({ length: 101 }, (_, i) =>
      nativeToolSpan(
        `streak-${i + 1}`,
        "streak.tool",
        BASE_NS + BigInt(i) * 10n * MS_NS,
        BASE_NS + BigInt(i + 1) * 10n * MS_NS,
        i === 100 ? "OK" : "ERROR"
      )
    )
  )
  const streakGroup = (await run(longStreak)).groups[0]
  assert.deepEqual(streakGroup.consecutiveFailures, {
    runCount: 1,
    failureCount: 100,
    maxRunLength: 100,
    runs: [
      {
        count: 100,
        firstRef: 1,
        lastRef: 100,
        refs: [1, 2, 3, 4, 100],
        immediateSuccessRef: 101,
      },
    ],
  })
})

test("containing wrapper tool (0-60ms) does not hide non-overlapping consecutive failing children (10-20, 21-30, 40-50ms) while competing siblings still split", async () => {
  const wrapper = nativeToolSpan(
    "wrapper",
    "wrapper.tool",
    BASE_NS,
    BASE_NS + 60n * MS_NS,
    "OK",
    { parent: "root" }
  )
  const children = [
    nativeToolSpan(
      "c1",
      "child.tool",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR",
      { parent: "wrapper" }
    ),
    nativeToolSpan(
      "c2",
      "child.tool",
      BASE_NS + 21n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR",
      { parent: "wrapper" }
    ),
    nativeToolSpan(
      "c3",
      "child.tool",
      BASE_NS + 40n * MS_NS,
      BASE_NS + 50n * MS_NS,
      "OK",
      { parent: "wrapper" }
    ),
  ]
  const rows = nativeSpans([wrapper, ...children])
  const stats = await run(rows)
  const childGroup = stats.groups.find((g) => g.label === "child.tool")
  assert.ok(childGroup)
  assert.equal(childGroup.errors, 2)
  assert.deepEqual(childGroup.consecutiveFailures, {
    runCount: 1,
    failureCount: 2,
    maxRunLength: 2,
    runs: [
      {
        count: 2,
        firstRef: 2,
        lastRef: 3,
        refs: [2, 3],
        immediateSuccessRef: 4,
      },
    ],
  })

  // Adding a competing sibling under the same wrapper parent (15-25ms) overlaps both children and splits the run.
  const competingSibling = nativeToolSpan(
    "sibling",
    "other.tool",
    BASE_NS + 15n * MS_NS,
    BASE_NS + 25n * MS_NS,
    "OK",
    { parent: "wrapper" }
  )
  const withCompeting = await run(
    nativeSpans([wrapper, ...children, competingSibling])
  )
  assert.equal(
    withCompeting.groups.find((g) => g.label === "child.tool")
      ?.consecutiveFailures,
    undefined
  )
})

test("BigInt nanosecond comparisons treat touching intervals as consecutive and reject 100ns overlaps at 1790000000000000000n", async () => {
  const t0 = 1_790_000_000_000_000_000n
  const t10 = t0 + 10n * MS_NS
  const t30 = t0 + 30n * MS_NS
  const t40 = t0 + 40n * MS_NS

  // Touching intervals: [0, 10ms] and [10ms, 30ms] followed by [30ms, 40ms]
  const touching = nativeSpans([
    nativeToolSpan("t1", "nano.tool", t0, t10, "ERROR"),
    nativeToolSpan("t2", "nano.tool", t10, t30, "ERROR"),
    nativeToolSpan("t3", "nano.tool", t30, t40, "OK"),
  ])
  const touchingGroup = (await run(touching)).groups[0]
  assert.deepEqual(touchingGroup.consecutiveFailures, {
    runCount: 1,
    failureCount: 2,
    maxRunLength: 2,
    runs: [
      {
        count: 2,
        firstRef: 1,
        lastRef: 2,
        refs: [1, 2],
        immediateSuccessRef: 3,
      },
    ],
  })

  // 100ns overlap: [0, 10ms + 100ns] and [10ms, 30ms]
  const overlapping100ns = nativeSpans([
    nativeToolSpan("o1", "nano.tool", t0, t10 + 100n, "ERROR"),
    nativeToolSpan("o2", "nano.tool", t10, t30, "ERROR"),
  ])
  assert.equal(
    (await run(overlapping100ns)).groups[0].consecutiveFailures,
    undefined
  )

  // 100ns overlap via duration_nano (no end_time_unix_nano)
  const overlappingDurationNano = nativeSpans([
    nativeToolSpan("d1", "nano.tool", t0, undefined, "ERROR", {
      durationNano: (10n * MS_NS + 100n).toString(),
    }),
    nativeToolSpan("d2", "nano.tool", t10, t30, "ERROR"),
  ])
  assert.equal(
    (await run(overlappingDurationNano)).groups[0].consecutiveFailures,
    undefined
  )

  // RFC3339Nano 100ns overlap in Langfuse observations
  const lfBase = {
    type: "TOOL",
    name: "lf.tool",
    parentObservationId: "root",
    level: "ERROR",
    statusCode: "ERROR",
    usage: null,
    latency: null,
    totalCost: null,
    model: null,
    input: null,
    output: null,
    metadata: null,
  }
  const lfOverlap = langfuseSpans([
    {
      ...lfBase,
      id: "lf-1",
      startTime: "2026-10-16T00:00:00.000000000Z",
      endTime: "2026-10-16T00:00:00.010000100Z",
    },
    {
      ...lfBase,
      id: "lf-2",
      startTime: "2026-10-16T00:00:00.010000000Z",
      endTime: "2026-10-16T00:00:00.030000000Z",
    },
  ])
  assert.equal((await run(lfOverlap)).groups[0].consecutiveFailures, undefined)
})

test("symmetric sibling sequentiality rejects forward overlaps, overlapping recovery calls and missing end before later siblings", async () => {
  // 1. Forward overlap on second failure: A fail [10,20], A fail [20,30], B ok [25,28]
  const forwardOverlap = nativeSpans([
    nativeToolSpan(
      "a1",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR"
    ),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR"
    ),
    nativeToolSpan(
      "b1",
      "B",
      BASE_NS + 25n * MS_NS,
      BASE_NS + 28n * MS_NS,
      "OK"
    ),
  ])
  assert.equal(
    (await run(forwardOverlap)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )

  // 2. Overlap on recovery call: A fail [10,20], A fail [20,30], A ok [30,50], B fail [35,40]
  const overlapRecovery = nativeSpans([
    nativeToolSpan(
      "a1",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR"
    ),
    nativeToolSpan(
      "a2",
      "A",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR"
    ),
    nativeToolSpan(
      "a3",
      "A",
      BASE_NS + 30n * MS_NS,
      BASE_NS + 50n * MS_NS,
      "OK"
    ),
    nativeToolSpan(
      "b1",
      "B",
      BASE_NS + 35n * MS_NS,
      BASE_NS + 40n * MS_NS,
      "ERROR"
    ),
  ])
  assert.deepEqual(
    (await run(overlapRecovery)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    {
      runCount: 1,
      failureCount: 2,
      maxRunLength: 2,
      runs: [
        {
          count: 2,
          firstRef: 1,
          lastRef: 2,
          refs: [1, 2],
          immediateSuccessRef: null,
        },
      ],
    }
  )

  // 3. Missing end time before a later sibling: A fail [10,20], A fail [20,null], B ok [21,25]
  const missingEndBeforeSibling = nativeSpans([
    nativeToolSpan(
      "a1",
      "A",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR"
    ),
    nativeToolSpan("a2", "A", BASE_NS + 20n * MS_NS, undefined, "ERROR"),
    nativeToolSpan(
      "b1",
      "B",
      BASE_NS + 21n * MS_NS,
      BASE_NS + 25n * MS_NS,
      "OK"
    ),
  ])
  assert.equal(
    (await run(missingEndBeforeSibling)).groups.find((g) => g.label === "A")
      ?.consecutiveFailures,
    undefined
  )
})

test("epoch-ms fallback converts touching EvidenceRows without float64 drift", async () => {
  const rows: EvidenceRow[] = [
    {
      ...empty,
      id: "e1",
      callType: "tool",
      tool: "epoch.tool",
      parentId: "root",
      status: "error",
      startMs: 1_790_000_000_000,
      durationMs: 10,
    },
    {
      ...empty,
      id: "e2",
      callType: "tool",
      tool: "epoch.tool",
      parentId: "root",
      status: "error",
      startMs: 1_790_000_000_010,
      durationMs: 10,
    },
    {
      ...empty,
      id: "e3",
      callType: "tool",
      tool: "epoch.tool",
      parentId: "root",
      status: "ok",
      startMs: 1_790_000_000_020,
      durationMs: 10,
    },
  ]
  const [group] = (await run(rows)).groups
  assert.deepEqual(group.consecutiveFailures, {
    runCount: 1,
    failureCount: 2,
    maxRunLength: 2,
    runs: [
      {
        count: 2,
        firstRef: 1,
        lastRef: 2,
        refs: [1, 2],
        immediateSuccessRef: 3,
      },
    ],
  })
})

test("multi-tool dense trace (100 tools x 5 runs of 5 failures) stays within AVA byte budget and orders cross-parent runs chronologically", async () => {
  // 100 distinct failing tools x 5 runs x (5 failures + 1 success) = 3,000 calls.
  const spans = []
  let offset = 0n
  for (let toolIndex = 0; toolIndex < 100; toolIndex++) {
    const toolName = `dense-tool-${toolIndex}`
    for (let runIndex = 0; runIndex < 5; runIndex++) {
      for (let step = 0; step < 6; step++) {
        const start = BASE_NS + offset * 10n * MS_NS
        const end = start + 10n * MS_NS
        offset += 1n
        spans.push(
          nativeToolSpan(
            `t${toolIndex}-r${runIndex}-s${step}`,
            toolName,
            start,
            end,
            step === 5 ? "OK" : "ERROR",
            { parent: "root" }
          )
        )
      }
    }
  }
  const stats = await run(nativeSpans(spans))
  assert.equal(stats.total, 3000)
  assert.equal(stats.groups.length, 100)
  for (const group of stats.groups) {
    assert.equal(group.total, 30)
    assert.equal(group.errors, 25)
    assert.equal(group.consecutiveFailures?.runCount, 5)
    assert.equal(group.consecutiveFailures?.failureCount, 25)
    assert.equal(group.consecutiveFailures?.maxRunLength, 5)
    assert.equal(group.consecutiveFailures?.runs.length, 5)
  }

  // Cross-parent runs for the same tool are emitted in chronological firstRef order.
  const crossParent = nativeSpans([
    // Interleaved parents: p1 starts at [1,2], p2 runs at [3,4], p1 runs again at [5,6].
    nativeToolSpan("p1-1", "shared", BASE_NS, BASE_NS + 10n * MS_NS, "ERROR", {
      parent: "p1",
    }),
    nativeToolSpan(
      "p1-2",
      "shared",
      BASE_NS + 10n * MS_NS,
      BASE_NS + 20n * MS_NS,
      "ERROR",
      { parent: "p1" }
    ),
    nativeToolSpan(
      "p2-1",
      "shared",
      BASE_NS + 20n * MS_NS,
      BASE_NS + 30n * MS_NS,
      "ERROR",
      { parent: "p2" }
    ),
    nativeToolSpan(
      "p2-2",
      "shared",
      BASE_NS + 30n * MS_NS,
      BASE_NS + 40n * MS_NS,
      "ERROR",
      { parent: "p2" }
    ),
    nativeToolSpan(
      "p1-ok",
      "shared",
      BASE_NS + 40n * MS_NS,
      BASE_NS + 50n * MS_NS,
      "OK",
      { parent: "p1" }
    ),
    nativeToolSpan(
      "p1-3",
      "shared",
      BASE_NS + 50n * MS_NS,
      BASE_NS + 60n * MS_NS,
      "ERROR",
      { parent: "p1" }
    ),
    nativeToolSpan(
      "p1-4",
      "shared",
      BASE_NS + 60n * MS_NS,
      BASE_NS + 70n * MS_NS,
      "ERROR",
      { parent: "p1" }
    ),
  ])
  const crossGroup = (await run(crossParent)).groups[0]
  assert.deepEqual(
    crossGroup.consecutiveFailures?.runs.map((r) => [r.firstRef, r.lastRef]),
    [
      [1, 2],
      [3, 4],
      [6, 7],
    ]
  )
})
