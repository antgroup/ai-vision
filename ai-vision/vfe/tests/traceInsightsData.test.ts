import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"
import ts from "typescript"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../src/components/traces-otel/types.ts"

const nodeRequire = createRequire(import.meta.url)
const here = dirname(fileURLToPath(import.meta.url))
const sourceRoot = resolve(here, "../src")

function load<T>(file: string, cache = new Map<string, unknown>()): T {
  const path = resolve(sourceRoot, file)
  if (cache.has(path)) return cache.get(path) as T
  const exports = {}
  cache.set(path, exports)
  const code = ts.transpileModule(readFileSync(path, "utf8"), {
    fileName: path,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText
  new Function("require", "exports", code)((name: string) => {
    if (name.startsWith("@/") || name.startsWith(".")) {
      const candidate = name.startsWith("@/")
        ? resolve(sourceRoot, name.slice(2))
        : resolve(dirname(path), name)
      const actual = [candidate, candidate + ".ts", candidate + ".tsx"].find(
        existsSync
      )
      if (!actual) throw Error(`Missing dependency ${name}`)
      return load(actual, cache)
    }
    return nodeRequire(name)
  }, exports)
  return exports as T
}

const { buildTraceInsightsModel, compareOrdinal, parseInsightsSelection } =
  load<typeof import("../src/pages/traces-otel/traceInsightsData.ts")>(
    "pages/traces-otel/traceInsightsData.ts"
  )

const { buildCompareTraceHref } = load<
  typeof import("../src/pages/traces-otel/useCompareTraceHref.ts")
>("pages/traces-otel/useCompareTraceHref.ts")

const EPOCH_MS = 1_700_000_000_000
const ns = (ms: number) => String((EPOCH_MS + ms) * 1_000_000)

function mkMcpSpan(
  traceId: string,
  spanId: string,
  rawName: string,
  startMs: number,
  durationMs = 50,
  extraAttrs: Record<string, unknown> = {}
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    parent_span_id: `${traceId}-root`,
    name: rawName,
    start_time_unix_nano: ns(startMs),
    end_time_unix_nano: ns(startMs + durationMs),
    status: { code: "STATUS_CODE_OK", message: "" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.type": "mcp",
      "agentic.tool.raw_name": rawName,
      "agentic.tool.duration_ms": durationMs,
      ...extraAttrs,
    },
  }
}

function mkTrace(
  traceId: string,
  task: string,
  mcpSpans: OTelSpan[]
): NativeTraceDetailResponse {
  const root: OTelSpan = {
    trace_id: traceId,
    span_id: `${traceId}-root`,
    name: task,
    start_time_unix_nano: ns(0),
    end_time_unix_nano: ns(1000),
    attributes: {},
  }
  return {
    traceId,
    spans: [root, ...mcpSpans],
    semantics: {
      input: task,
      output: "done",
      rootObservationId: root.span_id,
      rootSelectionReason: "root",
      missingParentIds: [],
      outputState: "available",
    },
  }
}

function abcDetails() {
  const traceA = mkTrace("trace-a", "Support question A", [
    mkMcpSpan("trace-a", "a-docs-1", "mcp__docs__search", 100, 40, {
      "agentic.tool.call.arguments": '{"query":"refund policy"}',
    }),
    mkMcpSpan("trace-a", "a-docs-2", "mcp__docs__search", 300, 55, {
      "agentic.tool.call.arguments": '{"query":"refund window"}',
    }),
  ])
  const traceB = mkTrace("trace-b", "Support question B", [
    mkMcpSpan("trace-b", "b-docs-1", "mcp__docs__search", 120, 45),
    mkMcpSpan("trace-b", "b-crm-1", "mcp__crm__search", 260, 80),
  ])
  const traceC = mkTrace("trace-c", "Support question C", [
    mkMcpSpan("trace-c", "c-docs-1", "mcp__docs__search", 110, 35),
  ])
  // Unselected trace in the same map must never leak into aggregates.
  const traceD = mkTrace("trace-d", "Unselected task D", [
    mkMcpSpan("trace-d", "d-billing-1", "mcp__billing__charge", 150, 90),
    mkMcpSpan("trace-d", "d-docs-1", "mcp__docs__search", 250, 30),
  ])
  return new Map<string, NativeTraceDetailResponse>([
    ["trace-a", traceA],
    ["trace-b", traceB],
    ["trace-c", traceC],
    ["trace-d", traceD],
  ])
}

test("A/B/C with C as baseline aggregates exact counts, distinguishes extra calls vs added service, and excludes unselected traces", () => {
  const model = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-c",
    detailsByTraceId: abcDetails(),
  })

  assert.equal(model.status, "ready")
  assert.deepEqual(model.coverage, {
    loaded: 3,
    total: 3,
    isPartial: false,
    loadedTraceIds: ["trace-a", "trace-b", "trace-c"],
    failedTraceIds: [],
  })
  assert.deepEqual(model.orderedTraceIds, ["trace-c", "trace-a", "trace-b"])

  // Strictly excludes unselected trace-d (billing.charge and its docs.search).
  assert.deepEqual(
    model.rows.map((row) => [row.path, row.totalCalls]),
    [
      ["docs.search", 4],
      ["crm.search", 1],
    ]
  )
  assert.equal(model.totals.totalCalls, 5)
  assert.equal(model.totals.serviceCount, 2)
  assert.equal(model.totals.newServiceCount, 1)
  assert.equal(model.totals.extraCallToolCount, 1)
  assert.equal(model.totals.missingToolCount, 0)

  const docsRow = model.rows.find((row) => row.path === "docs.search")!
  assert.equal(docsRow.serviceInBaseline, true)
  assert.equal(docsRow.baselineCalls, 1)
  assert.equal(docsRow.change, "extra_calls")
  assert.equal(docsRow.extraCallsTotal, 1)
  assert.deepEqual(docsRow.extraCallTraceIds, ["trace-a"])
  assert.equal(docsRow.cells["trace-c"].change, "baseline")
  assert.equal(docsRow.cells["trace-a"].count, 2)
  assert.equal(docsRow.cells["trace-a"].delta, 1)
  assert.equal(docsRow.cells["trace-a"].change, "extra_calls")
  assert.equal(docsRow.cells["trace-b"].count, 1)
  assert.equal(docsRow.cells["trace-b"].delta, 0)
  assert.equal(docsRow.cells["trace-b"].change, "unchanged")
  assert.deepEqual(
    docsRow.spans.map((s) => `${s.traceId}:${s.spanId}`),
    [
      "trace-c:c-docs-1",
      "trace-a:a-docs-1",
      "trace-a:a-docs-2",
      "trace-b:b-docs-1",
    ]
  )

  const crmRow = model.rows.find((row) => row.path === "crm.search")!
  assert.equal(crmRow.serviceInBaseline, false)
  assert.equal(crmRow.baselineCalls, 0)
  assert.equal(crmRow.change, "added_service")
  assert.deepEqual(crmRow.addedTraceIds, ["trace-b"])
  assert.equal(crmRow.cells["trace-b"].count, 1)
  assert.equal(crmRow.cells["trace-b"].delta, 1)
  assert.equal(crmRow.cells["trace-b"].change, "added_service")
  assert.equal(crmRow.cells["trace-a"].count, 0)
  assert.equal(crmRow.cells["trace-a"].change, "absent")
})

test("switching baseline recomputes added, missing, and fewer-call deltas cleanly", () => {
  const details = abcDetails()

  const baselineB = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-b",
    detailsByTraceId: details,
  })
  assert.equal(baselineB.status, "ready")
  assert.equal(baselineB.totals.newServiceCount, 0)
  assert.equal(baselineB.totals.extraCallToolCount, 1)
  assert.equal(baselineB.totals.missingToolCount, 1)

  const crmOnB = baselineB.rows.find((row) => row.path === "crm.search")!
  assert.equal(crmOnB.totalCalls, 1)
  assert.equal(crmOnB.baselineCalls, 1)
  assert.equal(crmOnB.serviceInBaseline, true)
  assert.equal(crmOnB.change, "missing")
  assert.deepEqual(crmOnB.missingTraceIds, ["trace-a", "trace-c"])
  assert.equal(crmOnB.cells["trace-a"].change, "missing")
  assert.equal(crmOnB.cells["trace-a"].delta, -1)
  assert.equal(crmOnB.cells["trace-c"].change, "missing")
  assert.equal(crmOnB.cells["trace-c"].delta, -1)

  const baselineA = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-a",
    detailsByTraceId: details,
  })
  assert.equal(baselineA.status, "ready")
  const docsOnA = baselineA.rows.find((row) => row.path === "docs.search")!
  assert.equal(docsOnA.change, "fewer_calls")
  assert.deepEqual(docsOnA.fewerCallTraceIds, ["trace-b", "trace-c"])
  assert.equal(docsOnA.cells["trace-b"].delta, -1)
  assert.equal(docsOnA.cells["trace-b"].change, "fewer_calls")
})

test("partial load reports 2/3 coverage and aggregates loaded traces without fabricating missing data", () => {
  const details = abcDetails()
  details.delete("trace-a")

  const model = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-c",
    detailsByTraceId: details,
  })

  assert.equal(model.status, "ready")
  assert.deepEqual(model.coverage, {
    loaded: 2,
    total: 3,
    isPartial: true,
    loadedTraceIds: ["trace-b", "trace-c"],
    failedTraceIds: ["trace-a"],
  })
  // Only B (1) + C (1) = 2 docs.search calls; A is unavailable, never 0.
  const docsRow = model.rows.find((row) => row.path === "docs.search")!
  assert.equal(docsRow.totalCalls, 2)
  assert.equal(docsRow.tracesWithCalls, 2)
  assert.equal(docsRow.change, "unchanged")
  assert.deepEqual(docsRow.missingTraceIds, [])
  assert.equal(docsRow.cells["trace-a"].loaded, false)
  assert.equal(docsRow.cells["trace-a"].count, null)
  assert.equal(docsRow.cells["trace-a"].delta, null)
  assert.equal(docsRow.cells["trace-a"].change, "unavailable")

  const failedSummary = model.traces.find((t) => t.traceId === "trace-a")!
  assert.equal(failedSummary.status, "failed")
  assert.equal(failedSummary.dependencyCallCount, null)
  assert.equal(failedSummary.serviceCount, null)
})

test("missing baseline pauses comparison and lists loaded candidates for recovery", () => {
  const details = abcDetails()
  details.delete("trace-c")

  const paused = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-c",
    detailsByTraceId: details,
  })

  assert.equal(paused.status, "baseline_missing")
  assert.equal(paused.coverage.loaded, 2)
  assert.equal(paused.coverage.total, 3)
  assert.equal(paused.baselineTraceId, "trace-c")
  assert.deepEqual(paused.availableBaselineIds, ["trace-a", "trace-b"])

  // Picking a loaded trace recovers immediately into partial ready mode.
  const recovered = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-b",
    detailsByTraceId: details,
  })
  assert.equal(recovered.status, "ready")
  assert.equal(recovered.coverage.loaded, 2)
  assert.equal(recovered.coverage.total, 3)
  assert.deepEqual(
    recovered.rows.map((r) => [r.path, r.totalCalls]),
    [
      ["docs.search", 3],
      ["crm.search", 1],
    ]
  )
})

test("all failed traces produce all_failed state", () => {
  const model = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-c",
    detailsByTraceId: new Map(),
  })
  assert.equal(model.status, "all_failed")
  assert.equal(model.coverage.loaded, 0)
  assert.equal(model.coverage.total, 3)
})

test("reuses traceCompareData precedence (decision > MCP, excludes blocked/non-MCP, distinguishes new tool vs new service vs unattributed service)", () => {
  const trace1 = mkTrace("t1", "base", [
    mkMcpSpan("t1", "s-docs-search", "mcp__docs__search", 100),
    // Decision span carrying MCP attributes must stay decision, not MCP.
    mkMcpSpan("t1", "s-decision", "mcp__docs__route", 150, 20, {
      "agentic.decision.type": "routing",
      "agentic.decision.choice": "fast",
    }),
    // Blocked MCP call must not count.
    mkMcpSpan("t1", "s-blocked", "mcp__blocked__run", 180, 10, {
      "pilot.tool.outcome": "blocked",
    }),
    // Plain non-MCP tool must not count.
    {
      trace_id: "t1",
      span_id: "s-plain",
      parent_span_id: "t1-root",
      name: "bash",
      start_time_unix_nano: ns(200),
      end_time_unix_nano: ns(220),
      attributes: { "gen_ai.span.kind": "TOOL" },
    },
  ])
  const trace2 = mkTrace("t2", "new-tool", [
    mkMcpSpan("t2", "s2-docs-search", "mcp__docs__search", 100),
    // New tool on existing baseline service "docs".
    mkMcpSpan("t2", "s2-docs-list", "mcp__docs__list", 150),
    // Unattributed MCP span (serverId null) must not claim "added_service".
    {
      trace_id: "t2",
      span_id: "s2-unattr",
      parent_span_id: "t2-root",
      name: "custom_mcp_call",
      start_time_unix_nano: ns(200),
      end_time_unix_nano: ns(240),
      attributes: { "agentic.tool.type": "mcp" },
    },
  ])
  const trace3 = mkTrace("t3", "same", [
    mkMcpSpan("t3", "s3-docs-search", "mcp__docs__search", 100),
  ])

  const model = buildTraceInsightsModel({
    selectedTraceIds: ["t1", "t2", "t3"],
    baselineTraceId: "t1",
    detailsByTraceId: new Map([
      ["t1", trace1],
      ["t2", trace2],
      ["t3", trace3],
    ]),
  })

  assert.equal(model.status, "ready")
  assert.deepEqual(
    model.rows.map((r) => [r.path, r.change, r.serviceInBaseline]),
    [
      ["docs.search", "unchanged", true],
      ["custom_mcp_call", "added_tool", false],
      ["docs.list", "added_tool", true],
    ]
  )
  assert.equal(model.totals.serviceCount, 1)
  assert.equal(model.totals.newServiceCount, 0)
})

test("deterministic locale-independent ordinal tie-breaking sorts equal-count services, tools, and spans", () => {
  assert.equal(compareOrdinal("B", "a"), -1)
  assert.equal(compareOrdinal("a", "b"), -1)
  assert.equal(compareOrdinal("same", "same"), 0)

  const trace1 = mkTrace("t1", "base", [
    mkMcpSpan("t1", "span-b", "mcp__zeta__run", 100),
    mkMcpSpan("t1", "span-a", "mcp__Beta__run", 100),
    mkMcpSpan("t1", "span-c", "mcp__alpha__run", 100),
  ])
  const trace2 = mkTrace("t2", "c2", [
    mkMcpSpan("t2", "span-z", "mcp__alpha__run", 200),
    mkMcpSpan("t2", "span-a", "mcp__alpha__run", 200),
  ])
  const trace3 = mkTrace("t3", "c3", [])

  const model = buildTraceInsightsModel({
    selectedTraceIds: ["t1", "t2", "t3"],
    baselineTraceId: "t1",
    detailsByTraceId: new Map([
      ["t1", trace1],
      ["t2", trace2],
      ["t3", trace3],
    ]),
  })

  assert.equal(model.status, "ready")
  // alpha.run has 3 calls; Beta.run (1) precedes zeta.run (1) by UTF-16 code unit order ("B" < "z").
  assert.deepEqual(
    model.rows.map((r) => r.path),
    ["alpha.run", "Beta.run", "zeta.run"]
  )
  // Equal-offset spans inside t2 break ties ordinally by spanId.
  const alphaRow = model.rows[0]
  assert.deepEqual(
    alphaRow.cells["t2"].spans.map((s) => s.spanId),
    ["span-a", "span-z"]
  )
})

test("parseInsightsSelection validates 3–5 traces, deduplicates, and resolves baseline safely", () => {
  const two = parseInsightsSelection(new URLSearchParams("trace=a&trace=b"))
  assert.equal(two.isValid, false)
  assert.deepEqual(two.traceIds, ["a", "b"])

  const valid = parseInsightsSelection(
    new URLSearchParams("trace=a&trace=b&trace=a&trace=c&baseline=c")
  )
  assert.equal(valid.isValid, true)
  assert.deepEqual(valid.traceIds, ["a", "b", "c"])
  assert.equal(valid.baselineTraceId, "c")

  const unknownBaseline = parseInsightsSelection(
    new URLSearchParams("trace=a&trace=b&trace=c&baseline=outside")
  )
  assert.equal(unknownBaseline.isValid, true)
  assert.equal(unknownBaseline.baselineTraceId, "a")

  const six = parseInsightsSelection(
    new URLSearchParams("trace=1&trace=2&trace=3&trace=4&trace=5&trace=6")
  )
  assert.equal(six.isValid, false)
})

test("buildCompareTraceHref strips insights params while retaining scope and focus span", () => {
  const href = buildCompareTraceHref(
    new URLSearchParams(
      "spaceId=space-a&agent=Codex&trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-c"
    ),
    "2026-10-29T00:00:00.000Z",
    "2026-10-29T01:00:00.000Z",
    "trace-a",
    "a-docs-1"
  )
  const url = new URL(href, "https://test.invalid")
  assert.equal(url.pathname, "/trace")
  assert.equal(url.searchParams.get("spaceId"), "space-a")
  assert.equal(url.searchParams.get("agent"), "Codex")
  assert.equal(url.searchParams.get("traceId"), "trace-a")
  assert.equal(url.searchParams.get("focus_span"), "a-docs-1")
  assert.equal(url.searchParams.has("trace"), false)
  assert.equal(url.searchParams.has("baseline"), false)
})
