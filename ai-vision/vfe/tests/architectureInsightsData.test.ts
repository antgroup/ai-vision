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

const {
  buildArchitectureInsightsModel,
  dependencyKey,
  extractTraceMcpCalls,
  isValidInsightsSelectionCount,
} = load<typeof import("../src/pages/traces-otel/architectureInsightsData.ts")>(
  "pages/traces-otel/architectureInsightsData.ts"
)

const EPOCH_MS = 1_700_000_000_000
const ns = (ms: number) => String((EPOCH_MS + ms) * 1_000_000)

function mkMcpSpan(
  traceId: string,
  spanId: string,
  service: string,
  tool: string,
  startMs: number,
  extraAttrs: Record<string, unknown> = {}
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    name: `${service}.${tool}`,
    start_time_unix_nano: ns(startMs),
    end_time_unix_nano: ns(startMs + 25),
    attributes: {
      "agentic.tool.raw_name": `mcp__${service}__${tool}`,
      ...extraAttrs,
    },
  }
}

function mkDetail(
  traceId: string,
  spans: OTelSpan[]
): NativeTraceDetailResponse {
  return {
    traceId,
    spans,
    semantics: {
      input: null,
      output: null,
      rootObservationId: spans[0]?.span_id ?? "",
      rootSelectionReason: "root",
      missingParentIds: [],
      outputState: "available",
    },
  }
}

function makeScenarioTraces() {
  // Trace A: docs.search x2
  const traceA = mkDetail("trace-a", [
    mkMcpSpan("trace-a", "a-s1", "docs", "search", 100),
    mkMcpSpan("trace-a", "a-s2", "docs", "search", 200),
  ])
  // Trace B: docs.search x1, crm.search x1
  const traceB = mkDetail("trace-b", [
    mkMcpSpan("trace-b", "b-s1", "docs", "search", 100),
    mkMcpSpan("trace-b", "b-s2", "crm", "search", 250),
  ])
  // Trace C (baseline): docs.search x1
  const traceC = mkDetail("trace-c", [
    mkMcpSpan("trace-c", "c-s1", "docs", "search", 100),
  ])
  // Unselected trace D: billing.charge x1
  const traceD = mkDetail("trace-d", [
    mkMcpSpan("trace-d", "d-s1", "billing", "charge", 100),
  ])
  return { traceA, traceB, traceC, traceD }
}

test("selection count helper enforces 3-5 traces for Architecture Insights", () => {
  assert.equal(isValidInsightsSelectionCount(0), false)
  assert.equal(isValidInsightsSelectionCount(2), false)
  assert.equal(isValidInsightsSelectionCount(3), true)
  assert.equal(isValidInsightsSelectionCount(4), true)
  assert.equal(isValidInsightsSelectionCount(5), true)
  assert.equal(isValidInsightsSelectionCount(6), false)
})

test("AC1 & AC2: A/B/C with baseline C totals 4 docs.search and 1 crm.search, excludes unselected traces, and distinguishes repeated call from added service", () => {
  const { traceA, traceB, traceC, traceD } = makeScenarioTraces()

  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loaded", detail: traceA },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "loaded", detail: traceC },
      // Unselected trace D must be strictly excluded.
      { traceId: "trace-d", status: "loaded", detail: traceD },
    ],
    baselineTraceId: "trace-c",
  })

  assert.equal(model.comparisonState, "ready")
  assert.deepEqual(model.coverage, { loaded: 3, total: 3 })
  assert.deepEqual(
    model.paths.map((row) => [row.path, row.totalCalls, row.baselineCalls]),
    [
      ["docs.search", 4, 1],
      ["crm.search", 1, 0],
    ]
  )

  const docsRow = model.paths.find((row) => row.path === "docs.search")!
  assert.equal(docsRow.baselineStatus, "in_baseline")
  assert.deepEqual(docsRow.repeatedInTraceIds, ["trace-a"])
  const docsCellA = docsRow.perTrace.find((c) => c.traceId === "trace-a")!
  assert.equal(docsCellA.changeKind, "repeated_call")
  assert.equal(docsCellA.count, 2)
  assert.equal(docsCellA.delta, 1)
  assert.deepEqual(
    docsCellA.spans.map((s) => s.spanId),
    ["a-s1", "a-s2"]
  )

  const crmRow = model.paths.find((row) => row.path === "crm.search")!
  assert.equal(crmRow.baselineStatus, "added_service")
  assert.deepEqual(crmRow.addedInTraceIds, ["trace-b"])
  const crmCellB = crmRow.perTrace.find((c) => c.traceId === "trace-b")!
  assert.equal(crmCellB.changeKind, "added_service")
  assert.equal(crmCellB.count, 1)
  assert.deepEqual(
    crmCellB.spans.map((s) => s.spanId),
    ["b-s2"]
  )

  // Changes list cleanly separates added_service from repeated_call without inferring retries or task success.
  assert.deepEqual(
    model.changes.map((c) => ({
      kind: c.kind,
      traceId: c.traceId,
      path: c.path,
      sourceSpanIds: c.sourceSpans.map((s) => s.spanId),
    })),
    [
      {
        kind: "added_service",
        traceId: "trace-b",
        path: "crm.search",
        sourceSpanIds: ["b-s2"],
      },
      {
        kind: "repeated_call",
        traceId: "trace-a",
        path: "docs.search",
        sourceSpanIds: ["a-s1", "a-s2"],
      },
    ]
  )
  for (const change of model.changes) {
    assert.equal("isRetry" in change, false)
    assert.equal("taskSuccess" in change, false)
  }
})

test("distinguishes added_tool on an existing baseline service from added_service", () => {
  const traceA = mkDetail("trace-a", [
    mkMcpSpan("trace-a", "a-s1", "docs", "search", 100),
    mkMcpSpan("trace-a", "a-s2", "docs", "list", 200),
  ])
  const traceB = mkDetail("trace-b", [
    mkMcpSpan("trace-b", "b-s1", "docs", "search", 100),
    mkMcpSpan("trace-b", "b-s2", "crm", "search", 200),
  ])
  const traceC = mkDetail("trace-c", [
    mkMcpSpan("trace-c", "c-s1", "docs", "search", 100),
  ])

  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loaded", detail: traceA },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "loaded", detail: traceC },
    ],
    baselineTraceId: "trace-c",
  })

  const addedTool = model.changes.find((c) => c.path === "docs.list")!
  const addedService = model.changes.find((c) => c.path === "crm.search")!
  assert.equal(addedTool.kind, "added_tool")
  assert.equal(addedService.kind, "added_service")
})

test("AC2: partial load reports 2/3 coverage while keeping comparison over loaded traces", () => {
  const { traceB, traceC } = makeScenarioTraces()
  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "error", errorMessage: "timeout" },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "loaded", detail: traceC },
    ],
    baselineTraceId: "trace-c",
  })

  assert.equal(model.comparisonState, "ready")
  assert.deepEqual(model.coverage, { loaded: 2, total: 3 })
  assert.deepEqual(model.failedTraceIds, ["trace-a"])
  assert.deepEqual(
    model.paths.map((row) => [row.path, row.totalCalls]),
    [
      ["docs.search", 2],
      ["crm.search", 1],
    ]
  )
})

test("AC2: missing or failed baseline pauses comparison and exposes loaded traces for new baseline selection", () => {
  const { traceA, traceB } = makeScenarioTraces()

  const failedBaseline = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loaded", detail: traceA },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "error", errorMessage: "not found" },
    ],
    baselineTraceId: "trace-c",
  })

  assert.equal(failedBaseline.comparisonState, "paused_missing_baseline")
  assert.equal(failedBaseline.baselineIssue, "failed_to_load")
  assert.deepEqual(failedBaseline.coverage, { loaded: 2, total: 3 })
  assert.deepEqual(failedBaseline.availableBaselineIds, ["trace-a", "trace-b"])
  assert.deepEqual(failedBaseline.paths, [])
  assert.deepEqual(failedBaseline.changes, [])

  const noBaseline = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loaded", detail: traceA },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "error" },
    ],
    baselineTraceId: null,
  })
  assert.equal(noBaseline.comparisonState, "paused_missing_baseline")
  assert.equal(noBaseline.baselineIssue, "not_selected")
})

test("AC3: changing baseline from C to B updates differences and points missing_dependency to baseline spans", () => {
  const { traceA, traceB, traceC } = makeScenarioTraces()
  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loaded", detail: traceA },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "loaded", detail: traceC },
    ],
    baselineTraceId: "trace-b",
  })

  assert.equal(model.comparisonState, "ready")
  assert.deepEqual(
    model.paths.map((row) => [row.path, row.totalCalls, row.baselineCalls]),
    [
      ["docs.search", 4, 1],
      ["crm.search", 1, 1],
    ]
  )
  assert.deepEqual(
    model.changes.map((c) => ({
      kind: c.kind,
      traceId: c.traceId,
      path: c.path,
      sourceSpanIds: c.sourceSpans.map((s) => s.spanId),
    })),
    [
      {
        kind: "missing_dependency",
        traceId: "trace-a",
        path: "crm.search",
        sourceSpanIds: ["b-s2"],
      },
      {
        kind: "missing_dependency",
        traceId: "trace-c",
        path: "crm.search",
        sourceSpanIds: ["b-s2"],
      },
      {
        kind: "repeated_call",
        traceId: "trace-a",
        path: "docs.search",
        sourceSpanIds: ["a-s1", "a-s2"],
      },
    ]
  )
})

test("decision spans take priority over MCP attributes just like traceCompareData", () => {
  const detail = mkDetail("trace-a", [
    mkMcpSpan("trace-a", "d-1", "docs", "search", 100, {
      "agentic.decision.type": "approval",
      "agentic.decision.choice": "yes",
    }),
    mkMcpSpan("trace-a", "m-1", "docs", "search", 200),
  ])
  const calls = extractTraceMcpCalls(detail)
  assert.deepEqual(
    calls.map((c) => [c.spanId, c.path]),
    [["m-1", "docs.search"]]
  )
})

test("regression: dotted service/tool names do not collide when sharing the same dotted path", () => {
  // B and baseline C call mcp__docs.v2__search -> ("docs.v2", "search")
  // A calls mcp__docs__v2.search -> ("docs", "v2.search")
  const traceA = mkDetail("trace-a", [
    mkMcpSpan("trace-a", "a-s1", "docs", "v2.search", 100),
  ])
  const traceB = mkDetail("trace-b", [
    mkMcpSpan("trace-b", "b-s1", "docs.v2", "search", 100),
  ])
  const traceC = mkDetail("trace-c", [
    mkMcpSpan("trace-c", "c-s1", "docs.v2", "search", 100),
  ])

  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loaded", detail: traceA },
      { traceId: "trace-b", status: "loaded", detail: traceB },
      { traceId: "trace-c", status: "loaded", detail: traceC },
    ],
    baselineTraceId: "trace-c",
  })

  assert.equal(model.comparisonState, "ready")
  assert.equal(model.paths.length, 2)

  const docsV2Row = model.paths.find(
    (r) => r.key === dependencyKey("docs.v2", "search")
  )
  const docsRow = model.paths.find(
    (r) => r.key === dependencyKey("docs", "v2.search")
  )
  assert.ok(docsV2Row, "should have distinct row for (docs.v2, search)")
  assert.ok(docsRow, "should have distinct row for (docs, v2.search)")
  assert.equal(docsV2Row.totalCalls, 2)
  assert.equal(docsV2Row.baselineCalls, 1)
  assert.equal(docsV2Row.hasPathCollision, true)
  assert.equal(docsRow.totalCalls, 1)
  assert.equal(docsRow.baselineCalls, 0)
  assert.equal(docsRow.hasPathCollision, true)

  assert.deepEqual(
    model.changes.map((c) => ({
      kind: c.kind,
      traceId: c.traceId,
      service: c.service,
      tool: c.tool,
      key: c.key,
    })),
    [
      {
        kind: "added_service",
        traceId: "trace-a",
        service: "docs",
        tool: "v2.search",
        key: dependencyKey("docs", "v2.search"),
      },
      {
        kind: "missing_dependency",
        traceId: "trace-a",
        service: "docs.v2",
        tool: "search",
        key: dependencyKey("docs.v2", "search"),
      },
    ]
  )
})

test("regression: 1/3 coverage when only baseline loads enters insufficient_peers instead of ready", () => {
  const { traceC } = makeScenarioTraces()
  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "error", errorMessage: "timeout" },
      { traceId: "trace-b", status: "error", errorMessage: "timeout" },
      { traceId: "trace-c", status: "loaded", detail: traceC },
    ],
    baselineTraceId: "trace-c",
  })

  assert.equal(model.comparisonState, "insufficient_peers")
  assert.deepEqual(model.coverage, { loaded: 1, total: 3 })
  assert.deepEqual(model.failedTraceIds, ["trace-a", "trace-b"])
  assert.deepEqual(model.paths, [])
  assert.deepEqual(model.changes, [])
})

test("regression: 1/3 coverage while peer traces are still loading stays in loading state instead of ready", () => {
  const { traceC } = makeScenarioTraces()
  const model = buildArchitectureInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    traces: [
      { traceId: "trace-a", status: "loading" },
      { traceId: "trace-b", status: "loading" },
      { traceId: "trace-c", status: "loaded", detail: traceC },
    ],
    baselineTraceId: "trace-c",
  })

  assert.equal(model.comparisonState, "loading")
  assert.deepEqual(model.coverage, { loaded: 1, total: 3 })
  assert.deepEqual(model.loadingTraceIds, ["trace-a", "trace-b"])
  assert.deepEqual(model.paths, [])
  assert.deepEqual(model.changes, [])
})
