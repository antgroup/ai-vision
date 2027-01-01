import assert from "node:assert/strict"
import { readFileSync, existsSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"
import ts from "typescript"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../src/components/traces-otel/types.ts"
import type {
  InsightsTraceInput,
  TraceInsightsModel,
} from "../src/pages/traces-otel/traceInsightsData.ts"

// Same alias-aware loader as traceCompareData.test.ts.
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

const { buildTraceInsightsModel } = load<
  typeof import("../src/pages/traces-otel/traceInsightsData.ts")
>("pages/traces-otel/traceInsightsData.ts")

const EPOCH_MS = 1_700_000_000_000
const ns = (ms: number) => String((EPOCH_MS + ms) * 1_000_000)

function mkSpan(
  traceId: string,
  spanId: string,
  startMs: number,
  attrs: Record<string, unknown> = {},
  extra: Partial<OTelSpan> = {}
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    parent_span_id: spanId === "root" ? undefined : "root",
    name: extra.name ?? spanId,
    start_time_unix_nano: ns(startMs),
    end_time_unix_nano: ns(startMs + 10),
    attributes: attrs,
    ...extra,
  }
}

const mcp = (server: string, tool: string) => ({
  "agentic.tool.raw_name": `mcp__${server}__${tool}`,
})

function mkDetail(
  traceId: string,
  calls: [spanId: string, attrs: Record<string, unknown>][],
  extra: Partial<NativeTraceDetailResponse> = {}
): NativeTraceDetailResponse {
  const spans = [
    mkSpan(traceId, "root", 0),
    ...calls.map(([spanId, attrs], index) =>
      mkSpan(traceId, spanId, 100 * (index + 1), attrs)
    ),
  ]
  return {
    traceId,
    spans,
    semantics: {
      input: null,
      output: null,
      rootObservationId: "root",
      rootSelectionReason: "root",
      missingParentIds: [],
      outputState: "available",
    },
    ...extra,
  }
}

const loaded = (detail: NativeTraceDetailResponse): InsightsTraceInput => ({
  traceId: detail.traceId,
  status: "loaded",
  detail,
})

const A = mkDetail("trace-A", [
  ["a1", mcp("docs", "search")],
  ["a2", mcp("docs", "search")],
])
const B = mkDetail("trace-B", [
  ["b1", mcp("docs", "search")],
  ["b2", mcp("crm", "search")],
])
const C = mkDetail("trace-C", [["c1", mcp("docs", "search")]])
const D = mkDetail("trace-D", [
  ...Array.from(
    { length: 5 },
    (_, i) =>
      [`d${i}`, mcp("docs", "search")] as [string, Record<string, unknown>]
  ),
  ...Array.from(
    { length: 3 },
    (_, i) =>
      [`e${i}`, mcp("billing", "charge")] as [string, Record<string, unknown>]
  ),
])
const ABC = ["trace-A", "trace-B", "trace-C"]

function build(
  baselineTraceId: string | null,
  traces: InsightsTraceInput[] = [loaded(A), loaded(B), loaded(C)],
  selectedTraceIds = ABC,
  declared = {}
) {
  return buildTraceInsightsModel({
    selectedTraceIds,
    baselineTraceId,
    traces,
    declared,
  })
}

function row(model: TraceInsightsModel, displayPath: string) {
  return model.services
    .flatMap((group) => group.tools)
    .find((tool) => tool.displayPath === displayPath)
}

function cell(model: TraceInsightsModel, displayPath: string, traceId: string) {
  return row(model, displayPath)!.cells.find(
    (value) => value.traceId === traceId
  )!
}

const allCells = (model: TraceInsightsModel) =>
  model.services.flatMap((group) => group.tools.flatMap((tool) => tool.cells))

test("AC1 counts only selected traces", () => {
  const model = build("trace-C", [loaded(A), loaded(B), loaded(C), loaded(D)])
  assert.equal(model.phase, "ready_complete")
  assert.deepEqual(model.coverage, {
    loaded: 3,
    loading: 0,
    total: 3,
  })
  assert.equal(row(model, "docs.search")!.totalCalls, 4)
  assert.equal(row(model, "crm.search")!.totalCalls, 1)
  assert.equal(row(model, "billing.charge"), undefined)
  assert.equal(model.summary.totalCalls, 5)
  assert.deepEqual(
    model.traces.map((trace) => [trace.slotLabel, trace.totalMcpCalls]),
    [
      ["T1", 2],
      ["T2", 2],
      ["T3", 1],
    ]
  )
})

test("AC2 distinguishes an extra call from an added service", () => {
  const model = build("trace-C")
  const extra = cell(model, "docs.search", "trace-A")
  assert.equal(extra.kind, "count_increased")
  assert.equal(extra.delta, 1)
  const added = cell(model, "crm.search", "trace-B")
  assert.equal(added.kind, "added_service")
  assert.equal(added.delta, 1)
  assert.equal(cell(model, "docs.search", "trace-B").kind, "matched")
  assert.equal(cell(model, "docs.search", "trace-C").kind, "baseline")
  const crm = model.services.find((group) => group.serviceId === "crm")!
  assert.equal(crm.addedVsBaseline, true)
  assert.equal(
    model.services.find((group) => group.serviceId === "docs")!.addedVsBaseline,
    false
  )
  assert.equal(model.summary.addedServices, 1)
  assert.equal(model.summary.countChanges, 1)

  const withTool = build("trace-C", [
    loaded(A),
    loaded(
      mkDetail("trace-B", [
        ["b1", mcp("docs", "search")],
        ["b2", mcp("crm", "search")],
        ["b3", mcp("docs", "get")],
      ])
    ),
    loaded(C),
  ])
  assert.equal(cell(withTool, "docs.get", "trace-B").kind, "added_tool")
  assert.equal(withTool.summary.addedTools, 1)
})

test("AC2 model carries no inference", () => {
  const forbidden = /retry|success|regress|fallback/i
  for (const baseline of ["trace-A", "trace-B", "trace-C", null])
    assert.doesNotMatch(JSON.stringify(build(baseline)), forbidden)
  const english = JSON.parse(
    readFileSync(resolve(sourceRoot, "i18n/locales/en-US.json"), "utf8")
  )
  assert.ok(english.traceInsights)
  assert.doesNotMatch(JSON.stringify(english.traceInsights), forbidden)
})

test("five selected traces distinguish a missing tool from a missing service", () => {
  const E = mkDetail("trace-E", [["e1", mcp("docs", "get")]])
  const model = build("trace-B", [A, B, C, D, E].map(loaded), [
    ...ABC,
    D.traceId,
    E.traceId,
  ])
  assert.equal(model.coverage.loaded, 5)
  assert.equal(row(model, "docs.search")!.totalCalls, 9)
  assert.equal(cell(model, "docs.search", E.traceId).kind, "missing_tool")
  assert.equal(cell(model, "crm.search", E.traceId).kind, "missing_service")
  assert.equal(cell(model, "docs.get", E.traceId).kind, "added_tool")
  assert.equal(cell(model, "billing.charge", D.traceId).kind, "added_service")
})

test("AC2 partial coverage 2/3", () => {
  const model = build("trace-C", [
    loaded(A),
    { traceId: "trace-B", status: "error" },
    loaded(C),
  ])
  assert.equal(model.phase, "ready_partial")
  assert.deepEqual(model.coverage, {
    loaded: 2,
    loading: 0,
    total: 3,
  })
  assert.equal(row(model, "docs.search")!.totalCalls, 3)
  const failed = cell(model, "docs.search", "trace-B")
  assert.equal(failed.count, null)
  assert.equal(failed.kind, "unavailable")
  assert.equal(failed.delta, null)
  assert.ok(!allCells(model).some((value) => value.kind.startsWith("missing_")))
  assert.equal(row(model, "crm.search"), undefined)
  assert.equal(model.summary.missingDependencies, 0)
  assert.equal(model.traces[1].totalMcpCalls, null)
})

test("AC2 baseline missing pauses", async (t) => {
  await t.test("not specified", () => {
    const model = build(null)
    assert.equal(model.phase, "baseline_missing")
    assert.equal(model.baselineMissingReason, "not_specified")
  })
  await t.test("not in selection", () => {
    const model = build("trace-Z")
    assert.equal(model.phase, "baseline_missing")
    assert.equal(model.baselineMissingReason, "not_in_selection")
    assert.equal(model.baselineTraceId, "trace-Z")
  })
  const failedBaseline: InsightsTraceInput[] = [
    loaded(A),
    loaded(B),
    { traceId: "trace-C", status: "error" },
  ]
  await t.test("load failed", () => {
    const model = build("trace-C", failedBaseline)
    assert.equal(model.phase, "baseline_missing")
    assert.equal(model.baselineMissingReason, "load_failed")
    assert.deepEqual(model.coverage, {
      loaded: 2,
      loading: 0,
      total: 3,
    })
    assert.equal(row(model, "docs.search")!.totalCalls, 3)
    for (const group of model.services)
      assert.equal(group.addedVsBaseline, false)
    for (const value of allCells(model)) {
      assert.equal(value.delta, null)
      assert.equal(
        value.kind,
        value.traceId === "trace-C" ? "unavailable" : "paused"
      )
    }
    assert.equal(cell(model, "docs.search", "trace-A").count, 2)
    assert.equal(model.summary.addedServices, 0)
    assert.equal(model.summary.missingDependencies, 0)
  })
  await t.test("a new loaded baseline resumes the comparison", () => {
    const model = build("trace-B", failedBaseline)
    assert.equal(model.phase, "ready_partial")
    assert.equal(cell(model, "crm.search", "trace-A").kind, "missing_service")
    assert.equal(cell(model, "docs.search", "trace-A").kind, "count_increased")
    assert.equal(cell(model, "docs.search", "trace-C").kind, "unavailable")
    assert.equal(cell(model, "crm.search", "trace-C").kind, "unavailable")
  })
})

test("AC3 baseline switch C→B→A", () => {
  const matrix = (baseline: string) => {
    const model = build(baseline)
    assert.equal(row(model, "docs.search")!.totalCalls, 4)
    assert.equal(row(model, "crm.search")!.totalCalls, 1)
    return ["docs.search", "crm.search"].map((path) =>
      ABC.map((traceId) => {
        const value = cell(model, path, traceId)
        return [value.kind, value.delta]
      })
    )
  }
  assert.deepEqual(matrix("trace-C"), [
    [
      ["count_increased", 1],
      ["matched", 0],
      ["baseline", null],
    ],
    [
      ["absent", 0],
      ["added_service", 1],
      ["baseline", null],
    ],
  ])
  assert.deepEqual(matrix("trace-B"), [
    [
      ["count_increased", 1],
      ["baseline", null],
      ["matched", 0],
    ],
    [
      ["missing_service", -1],
      ["baseline", null],
      ["missing_service", -1],
    ],
  ])
  assert.deepEqual(matrix("trace-A"), [
    [
      ["baseline", null],
      ["count_decreased", -1],
      ["count_decreased", -1],
    ],
    [
      ["baseline", null],
      ["added_service", 1],
      ["absent", 0],
    ],
  ])
})

test("phase precedence", () => {
  assert.equal(
    build("trace-A", [], ["trace-A", "trace-B"]).phase,
    "invalid_selection"
  )
  const six = ["1", "2", "3", "4", "5", "6"]
  assert.equal(build("1", [], six).phase, "invalid_selection")
  assert.equal(
    build(null, [
      loaded(A),
      { traceId: "trace-B", status: "loading" },
      loaded(C),
    ]).phase,
    "loading"
  )
  assert.equal(build("trace-C", [loaded(A), loaded(B)]).phase, "loading")
  const allFailed = build(
    null,
    ABC.map((traceId) => ({ traceId, status: "error" as const }))
  )
  assert.equal(allFailed.phase, "all_failed")
  assert.deepEqual(allFailed.services, [])
})

test("1/3 baseline only", () => {
  const model = build("trace-C", [
    { traceId: "trace-A", status: "error" },
    { traceId: "trace-B", status: "error" },
    loaded(C),
  ])
  assert.equal(model.phase, "ready_partial")
  assert.equal(row(model, "docs.search")!.totalCalls, 1)
  assert.ok(!allCells(model).some((value) => value.kind.startsWith("missing_")))
})

test("dedupes ids and ignores extra inputs", () => {
  const model = build(
    "trace-C",
    [loaded(A), loaded(B), loaded(C), loaded(D)],
    ["trace-A", " trace-B ", "", "trace-A", "trace-C"]
  )
  assert.deepEqual(model.selectedTraceIds, ABC)
  assert.equal(model.phase, "ready_complete")
  assert.equal(row(model, "docs.search")!.cells.length, 3)
})

test("recognition boundaries", () => {
  const detail = mkDetail("trace-A", [
    [
      "decision",
      {
        "gen_ai.span.kind": "LLM",
        "gen_ai.request.model": "gpt-test",
        "agentic.decision.type": "approval",
        "agentic.decision.choice": "yes",
        ...mcp("docs", "search"),
      },
    ],
    ["blocked", { ...mcp("docs", "search"), "pilot.tool.outcome": "blocked" }],
    [
      "cancelled",
      { ...mcp("docs", "search"), "pilot.tool.outcome": "cancelled" },
    ],
    [
      "sdk",
      {
        "powercontext.operation.name": "prepare_context",
        "powercontext.operation.outcome": "success",
        "aivision.otlp.scope.name": "powercontext.client",
        "powercontext.operation.unit": "dependency",
      },
    ],
    ["memory", mcp("powercontext", "search_memory")],
  ])
  const model = build("trace-A", [loaded(detail), loaded(B), loaded(C)], ABC, {
    powercontext: { searchTools: ["search_memory"] },
  })
  assert.equal(cell(model, "docs.search", "trace-A").count, 0)
  const memory = row(model, "powercontext.search_memory")!
  assert.equal(memory.category, "memory")
  assert.equal(memory.totalCalls, 1)
  assert.equal(model.traces[0].totalMcpCalls, 1)
})

test("unattributed service", () => {
  const unknown = mkDetail("trace-B", [["u1", { "agentic.tool.type": "mcp" }]])
  const model = build("trace-C", [loaded(A), loaded(unknown), loaded(C)])
  const group = model.services.find((value) => value.serviceId === null)!
  assert.equal(group.tools.length, 1)
  assert.equal(group.tools[0].toolName, "u1")
  assert.equal(group.tools[0].toolKey, JSON.stringify([null, "u1"]))
  assert.equal(cell(model, "u1", "trace-B").kind, "added_tool")
  assert.equal(group.addedVsBaseline, false)
  assert.equal(model.summary.addedServices, 0)
})

test("dotted service ids do not collide", () => {
  const detail = mkDetail("trace-A", [
    ["x", { "mcp.server_id": "my.docs", "gen_ai.tool.name": "search" }],
    ["y", { "mcp.server_id": "my", "gen_ai.tool.name": "docs.search" }],
  ])
  const model = build("trace-C", [loaded(detail), loaded(B), loaded(C)])
  const rows = model.services
    .flatMap((group) => group.tools)
    .filter((tool) => tool.displayPath === "my.docs.search")
  assert.equal(rows.length, 2)
  assert.notEqual(rows[0].toolKey, rows[1].toolKey)
  assert.deepEqual(rows.map((tool) => tool.serviceId).sort(), ["my", "my.docs"])
})

test("empty, foreign and incomplete details cannot stand in for the baseline", () => {
  const invalid: NativeTraceDetailResponse[] = [
    { ...C, spans: [] },
    D,
    { ...C, spans: [...C.spans, D.spans[1]] },
    { ...C, meta: { complete: false } },
    { ...C, meta: { complete: true, expectedSpanCount: 3 } },
    { ...C, view: "outline" },
  ]
  for (const detail of invalid) {
    const model = build("trace-C", [
      loaded(A),
      loaded(B),
      { traceId: "trace-C", status: "loaded", detail },
    ])
    assert.equal(model.coverage.loaded, 2)
    assert.equal(model.baselineMissingReason, "load_failed")
    assert.equal(model.summary.totalCalls, 4)
    assert.equal(row(model, "billing.charge"), undefined)
    assert.equal(cell(model, "docs.search", "trace-C").count, null)
    assert.ok(allCells(model).every((value) => value.delta === null))
  }
})

test("an incomplete peer cannot establish a missing dependency", () => {
  const partial = { ...A, meta: { complete: false } }
  const model = build("trace-B", [loaded(partial), loaded(B), loaded(C)])
  assert.equal(model.phase, "ready_partial")
  assert.equal(cell(model, "crm.search", "trace-A").kind, "unavailable")
  assert.equal(cell(model, "crm.search", "trace-C").kind, "missing_service")
  assert.deepEqual(
    model.traces.map((trace) => trace.incomplete),
    [true, false, false]
  )
})

test("MCP discovery is not a call and a discovery-only trace is loaded", () => {
  const request = {
    "gen_ai.span.kind": "MCP",
    "mcp.server_id": "docs",
    "mcp.request_type": "tools/list",
  }
  const mixed = mkDetail("trace-C", [
    ["list", request],
    [
      "resources",
      {
        ...request,
        "mcp.request_type": "resources/list",
        "gen_ai.tool.name": "list",
      },
    ],
    [
      "c1",
      {
        ...request,
        "mcp.request_type": "tools/call",
        "mcp.tool_name": "search",
      },
    ],
  ])
  const model = build("trace-C", [loaded(A), loaded(B), loaded(mixed)])
  assert.equal(model.summary.totalCalls, 5)
  assert.equal(row(model, "docs.search")!.totalCalls, 4)
  assert.equal(cell(model, "docs.search", "trace-C").calls[0].spanId, "c1")

  const onlyList = mkDetail("trace-C", [["list", request]])
  const empty = build("trace-C", [loaded(A), loaded(B), loaded(onlyList)])
  assert.equal(empty.phase, "ready_complete")
  assert.equal(empty.traces[2].totalMcpCalls, 0)
})

test("error calls count", () => {
  const detail = mkDetail("trace-A", [["a1", mcp("docs", "search")]])
  detail.spans[1].status = { code: "ERROR", message: "tool error" }
  const model = build("trace-C", [loaded(detail), loaded(B), loaded(C)])
  assert.equal(row(model, "docs.search")!.totalCalls, 3)
  const value = cell(model, "docs.search", "trace-A")
  assert.equal(value.count, 1)
  assert.equal(value.calls[0].status, "error")
})
