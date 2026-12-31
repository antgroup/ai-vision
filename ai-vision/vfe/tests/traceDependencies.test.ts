import assert from "node:assert/strict"
import test from "node:test"
import type { NativeTraceDetailResponse } from "../src/components/traces-otel/types.ts"
import {
  collectTraceDependencies,
  compareTraceDependencies,
} from "../src/pages/traces-otel/traceDependencies.ts"

function detail(
  traceId: string,
  ...attributes: Record<string, string>[]
): NativeTraceDetailResponse {
  return {
    traceId,
    spans: [{}, ...attributes].map((attrs, i) => ({
      trace_id: traceId,
      span_id: "span-" + i,
      name: "lookup",
      attributes: attrs,
    })),
  }
}

const docs = { "agentic.tool.raw_name": "mcp__docs__search" }
const crm = { "mcp.server_id": "crm", "mcp.tool_name": "search" }
const sample = [
  collectTraceDependencies("C", detail("C", docs)),
  collectTraceDependencies("B", detail("B", docs, crm)),
  collectTraceDependencies(
    "D",
    detail("D", docs, crm, { "agentic.tool.raw_name": "mcp__billing__read" })
  ),
  collectTraceDependencies("A", detail("A", docs, docs)),
]
const ids = ["A", "B", "C"]

test("only selected trace IDs contribute calls and source spans, in selection order", () => {
  const result = compareTraceDependencies(ids, sample, "C")
  assert.equal(result.loaded, 3)
  assert.equal(result.rows.length, 2)
  const [search, customer] = result.rows
  assert.deepEqual(
    [search.serverId, search.toolName, search.calls, search.traceCount],
    ["docs", "search", 4, 3]
  )
  assert.deepEqual(
    [customer.serverId, customer.toolName, customer.calls, customer.traceCount],
    ["crm", "search", 1, 1]
  )
  assert.deepEqual(search.cells, [
    { spanIds: ["span-1", "span-2"], change: 1 },
    { spanIds: ["span-1"], change: null },
    { spanIds: ["span-1"], change: null },
  ])
  assert.deepEqual(customer.cells[1], {
    spanIds: ["span-2"],
    change: "addedService",
  })
  assert.equal(customer.cells[0]?.change, null)
})

test("switching the baseline recalculates missing services and lower call counts", () => {
  const byB = compareTraceDependencies(ids, sample, "B")
  assert.deepEqual(
    byB.rows[1].cells.map((cell) => cell?.change),
    ["missingService", null, "missingService"]
  )
  const byA = compareTraceDependencies(ids, sample, "A")
  assert.deepEqual(
    byA.rows[0].cells.map((cell) => cell?.change),
    [null, -1, -1]
  )
})

test("a failed read is unavailable, a missing or unselected baseline pauses comparison", () => {
  const remaining = [sample[0], undefined, sample[3]]
  const result = compareTraceDependencies(ids, remaining, "C")
  assert.equal(result.loaded, 2)
  assert.equal(result.issue, null)
  assert.equal(result.rows.length, 1)
  assert.equal(result.rows[0].calls, 3)
  assert.equal(result.rows[0].cells[1], null)
  for (const baseline of ["B", "D"]) {
    const paused = compareTraceDependencies(
      ids,
      [...remaining, sample[2]],
      baseline
    )
    assert.equal(paused.loaded, 2)
    assert.equal(paused.issue, "paused")
    assert.deepEqual(paused.rows, [])
  }
})

test("new tools on a known service, dotted identities and an empty run remain distinct", () => {
  const first = collectTraceDependencies(
    "A",
    detail("A", docs, {
      "gen_ai.tool.namespace": "mcp__docs",
      "gen_ai.tool.name": "team.search",
    })
  )
  const second = collectTraceDependencies(
    "B",
    detail("B", docs, {
      "gen_ai.tool.name": "mcp__docs.team__search",
    })
  )
  const empty = collectTraceDependencies(
    "C",
    detail(
      "C",
      {
        "gen_ai.tool.name": "search",
      },
      { ...docs, "pilot.tool.outcome": "blocked" }
    )
  )
  const result = compareTraceDependencies(ids, [first, second, empty], "A")
  assert.equal(result.loaded, 3)
  assert.equal(result.rows.length, 3)
  const oldTool = result.rows.find((row) => row.toolName === "team.search")!
  assert.equal(oldTool.cells[1]?.change, "missingTool")
  assert.equal(oldTool.cells[2]?.change, "missingService")
  const newService = result.rows.find((row) => row.serverId === "docs.team")!
  assert.equal(newService.cells[1]?.change, "addedService")
  const reverse = compareTraceDependencies(ids, [first, second, empty], "B")
  assert.equal(
    reverse.rows.find((row) => row.toolName === "team.search")?.cells[0]
      ?.change,
    "addedTool"
  )
})

test("one loaded baseline is insufficient evidence for a comparison", () => {
  const result = compareTraceDependencies(ids, [sample[0]], "C")
  assert.equal(result.loaded, 1)
  assert.equal(result.issue, "insufficient")
  assert.deepEqual(result.rows, [])
})

test("discovery adds no calls or source links, even in a mixed baseline", () => {
  const discovery = {
    "gen_ai.span.kind": "MCP",
    "mcp.server_id": "docs",
    "mcp.request_type": "tools/list",
  }
  const baseline = collectTraceDependencies(
    "C",
    detail("C", discovery, {
      ...discovery,
      "mcp.request_type": "tools/call",
      "mcp.tool_name": "search",
    })
  )
  const result = compareTraceDependencies(
    ids,
    [sample[3], sample[1], baseline],
    "C"
  )
  assert.equal(result.loaded, 3)
  assert.deepEqual(
    result.rows.map((row) => row.calls),
    [4, 1]
  )
  assert.deepEqual(result.rows[0].cells[2]?.spanIds, ["span-2"])

  const onlyDiscovery = collectTraceDependencies(
    "A",
    detail("A", discovery, {
      ...discovery,
      "mcp.request_type": "resources/read",
      "mcp.tool_name": "search",
    })
  )
  const partial = compareTraceDependencies(ids, [onlyDiscovery, baseline], "C")
  assert.equal(partial.loaded, 2)
  assert.deepEqual(partial.rows[0].cells[0], {
    spanIds: [],
    change: "missingService",
  })
  assert.throws(
    () =>
      collectTraceDependencies(
        "A",
        detail("A", {
          ...discovery,
          "mcp.request_type": "tools/call",
        })
      ),
    /Incomplete MCP tool call/
  )
})

test("unusable or cross-trace responses cannot become evidence of absence", () => {
  const base = detail("A", docs)
  for (const patch of [
    { traceId: "other" },
    { spans: [] },
    { spans: detail("other", docs).spans },
    { spans: [base.spans[0], base.spans[0]] },
    { view: "outline" as const },
    { meta: { complete: false } },
    { meta: { complete: true, expectedSpanCount: 5 } },
  ]) {
    assert.throws(() => collectTraceDependencies("A", { ...base, ...patch }))
  }
})
