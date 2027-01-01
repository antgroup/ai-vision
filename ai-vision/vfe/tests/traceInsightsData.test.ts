import assert from "node:assert/strict"
import test from "node:test"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"
import {
  buildTraceDependencySummary,
  compareTraceDependencies,
  parseInsightsSelection,
} from "../src/pages/traces-otel/traceInsightsData.ts"

function mcpSpan(
  traceId: string,
  spanId: string,
  server: string,
  tool: string
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    name: `${server}.${tool}`,
    status: { code: "OK", message: "" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.raw_name": `mcp__${server}__${tool}`,
    },
  }
}

test("compares A, B and C with C baseline: 4 docs.search, 1 crm.search, extra-call vs added-service", () => {
  const A = buildTraceDependencySummary("trace-a", [
    mcpSpan("trace-a", "a1", "docs", "search"),
    mcpSpan("trace-a", "a2", "docs", "search"),
  ])
  const B = buildTraceDependencySummary("trace-b", [
    mcpSpan("trace-b", "b1", "docs", "search"),
    mcpSpan("trace-b", "b2", "crm", "search"),
  ])
  const C = buildTraceDependencySummary("trace-c", [
    mcpSpan("trace-c", "c1", "docs", "search"),
  ])
  const result = compareTraceDependencies([A, B, C], "trace-c")
  assert.equal(result.status, "ready")
  assert.deepEqual(result.coverage, { loaded: 3, total: 3 })
  assert.equal(result.baselineTraceId, "trace-c")

  const docs = result.rows.find((r) => r.dependencyKey === "docs.search")!
  const crm = result.rows.find((r) => r.dependencyKey === "crm.search")!
  assert.equal(docs.totalCalls, 4)
  assert.equal(crm.totalCalls, 1)
  assert.equal(
    docs.cells.find((c) => c.traceId === "trace-a")?.kind,
    "extra-call"
  )
  assert.equal(docs.cells.find((c) => c.traceId === "trace-a")?.delta, 1)
  assert.equal(
    crm.cells.find((c) => c.traceId === "trace-b")?.kind,
    "added-service"
  )
  assert.equal(crm.cells.find((c) => c.traceId === "trace-c")?.kind, "baseline")

  // Switching baseline from C to B updates diffs immediately
  const withB = compareTraceDependencies([A, B, C], "trace-b")
  const crmB = withB.rows.find((r) => r.dependencyKey === "crm.search")!
  assert.equal(
    crmB.cells.find((c) => c.traceId === "trace-a")?.kind,
    "missing-dependency"
  )
  assert.equal(
    crmB.cells.find((c) => c.traceId === "trace-c")?.kind,
    "missing-dependency"
  )
})

test("reports partial 2/3 coverage and pauses comparison when baseline fails or is missing", () => {
  const A = buildTraceDependencySummary("trace-a", [
    mcpSpan("trace-a", "a1", "docs", "search"),
  ])
  const B = buildTraceDependencySummary("trace-b", [
    mcpSpan("trace-b", "b1", "docs", "search"),
    mcpSpan("trace-b", "b2", "crm", "search"),
  ])
  const paused = compareTraceDependencies(
    [A, B, { traceId: "trace-c", state: "error" }],
    "trace-c"
  )
  assert.equal(paused.status, "baseline-missing")
  assert.deepEqual(paused.coverage, { loaded: 2, total: 3 })
  assert.deepEqual(paused.failedTraceIds, ["trace-c"])
  assert.equal(paused.baselineTraceId, null)
  assert.equal(
    paused.rows.find((r) => r.dependencyKey === "docs.search")?.totalCalls,
    2
  )
})

test("parseInsightsSelection deduplicates and clamps selection to 5 traces", () => {
  const parsed = parseInsightsSelection("a,b,a,c,d,e,f", "b")
  assert.deepEqual(parsed.traceIds, ["a", "b", "c", "d", "e"])
  assert.equal(parsed.baselineId, "b")
  assert.equal(parseInsightsSelection("a,b,c", "unselected").baselineId, null)
  assert.equal(
    compareTraceDependencies(
      [
        { traceId: "a", state: "error" },
        { traceId: "b", state: "error" },
      ],
      "a"
    ).status,
    "invalid-selection"
  )
})

function explicitMcpSpan(
  traceId: string,
  spanId: string,
  server: string,
  tool: string
): OTelSpan {
  return {
    ...mcpSpan(traceId, spanId, server, tool),
    attributes: {
      "mcp.server_id": server,
      "mcp.tool_name": tool,
      "agentic.tool.type": "mcp",
    },
  }
}

test("keeps distinct MCP service/tool tuples that share the same dotted display label", () => {
  const A = buildTraceDependencySummary("trace-a", [
    explicitMcpSpan("trace-a", "a1", "a.b", "c"),
  ])
  const B = buildTraceDependencySummary("trace-b", [
    explicitMcpSpan("trace-b", "b1", "a", "b.c"),
  ])
  const C = buildTraceDependencySummary("trace-c", [
    explicitMcpSpan("trace-c", "c1", "a.b", "c"),
  ])
  const result = compareTraceDependencies([A, B, C], "trace-c")
  assert.equal(result.rows.length, 2)
  const baselineDependency = result.rows.find(
    (row) => row.service === "a.b" && row.tool === "c"
  )!
  const otherDependency = result.rows.find(
    (row) => row.service === "a" && row.tool === "b.c"
  )!
  assert.equal(baselineDependency.dependencyKey, "a.b.c")
  assert.equal(otherDependency.dependencyKey, "a.b.c")
  assert.equal(baselineDependency.totalCalls, 2)
  assert.equal(otherDependency.totalCalls, 1)
  const missing = baselineDependency.cells.find(
    (cell) => cell.traceId === "trace-b"
  )!
  const added = otherDependency.cells.find(
    (cell) => cell.traceId === "trace-b"
  )!
  assert.equal(missing.kind, "missing-dependency")
  assert.deepEqual(missing.spans, [])
  assert.equal(added.kind, "added-service")
  assert.deepEqual(
    added.spans.map((span) => [span.service, span.tool, span.spanId]),
    [["a", "b.c", "b1"]]
  )
})

for (const service of ["constructor", "__proto__", "toString"]) {
  test(`counts ${service} as an ordinary MCP service, not an inherited property`, () => {
    const A = buildTraceDependencySummary("trace-a", [
      explicitMcpSpan("trace-a", "a1", service, "search"),
      explicitMcpSpan("trace-a", "a2", service, "search"),
    ])
    const B = buildTraceDependencySummary("trace-b", [
      explicitMcpSpan("trace-b", "b1", service, "write"),
    ])
    const C = buildTraceDependencySummary("trace-c", [])
    const noService = compareTraceDependencies([A, B, C], "trace-c")
    const search = noService.rows.find(
      (row) => row.service === service && row.tool === "search"
    )!
    assert.equal(search.totalCalls, 2)
    assert.equal(
      search.cells.find((cell) => cell.traceId === "trace-a")?.kind,
      "added-service"
    )
    const withService = compareTraceDependencies([A, B, C], "trace-b")
    const searchWithService = withService.rows.find(
      (row) => row.service === service && row.tool === "search"
    )!
    assert.equal(
      searchWithService.cells.find((cell) => cell.traceId === "trace-a")?.kind,
      "added-tool"
    )
  })
}
