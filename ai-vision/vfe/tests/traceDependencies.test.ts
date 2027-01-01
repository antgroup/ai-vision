import assert from "node:assert/strict"
import test from "node:test"
import type { NativeTraceDetailResponse } from "../src/components/traces-otel/types.ts"
import {
  compareTraceDependencies,
  readTraceDependencies,
} from "../src/pages/traces-otel/traceDependencies.ts"

type Attributes = Record<string, unknown>

/** One span per entry, listed newest first to prove calls are put in order. */
function detail(
  traceId: string,
  ...spans: (string | Attributes)[]
): NativeTraceDetailResponse {
  return {
    traceId,
    meta: { complete: true },
    spans: [{ "gen_ai.span.kind": "AGENT" }, ...spans]
      .map((entry, index) => ({
        trace_id: traceId,
        span_id: `${traceId}${index}`,
        name: "span",
        start_time_unix_nano: `2026-10-16T00:00:00.00000000${index}Z`,
        attributes:
          typeof entry === "string"
            ? { "agentic.tool.type": "mcp", "agentic.tool.raw_name": entry }
            : entry,
      }))
      .reverse(),
  }
}

const load = (...details: NativeTraceDetailResponse[]) =>
  new Map(
    details.map((item) => [
      item.traceId,
      readTraceDependencies(item.traceId, item),
    ])
  )

/** [dependency, total, changes by trace] for each row. */
const summary = (loaded: ReturnType<typeof load>, baseline: string) =>
  compareTraceDependencies(loaded, baseline).rows.map((row) => [
    `${row.service} / ${row.tool}`,
    row.total,
    Object.fromEntries(
      [...row.changes].map(([id, { kind, calls }]) => [id, `${kind} ${calls}`])
    ),
  ])

const DOCS = "mcp__docs__search"
const CRM = "mcp__crm__search"
const A = detail("A", DOCS, DOCS)
const B = detail("B", DOCS, CRM)
const C = detail("C", DOCS)

test("tells a repeated call from an added service and follows the baseline", () => {
  const loaded = load(A, B, C)
  assert.deepEqual(summary(loaded, "C"), [
    ["crm / search", 1, { B: "addedService 1" }],
    ["docs / search", 4, { A: "moreCalls 1" }],
  ])
  assert.deepEqual(summary(loaded, "B"), [
    ["crm / search", 1, { A: "missingService 1", C: "missingService 1" }],
    ["docs / search", 4, { A: "moreCalls 1" }],
  ])
  assert.deepEqual(summary(loaded, "A")[1], [
    "docs / search",
    4,
    { B: "fewerCalls 1", C: "fewerCalls 1" },
  ])
  const docs = compareTraceDependencies(loaded, "C").rows[1]
  assert.equal(docs.traceCount, 3)
  assert.deepEqual(
    docs.calls.get("A")?.map((call) => call.spanId),
    ["A1", "A2"]
  )
})

test("separates a new or missing tool of a known service", () => {
  assert.deepEqual(
    summary(load(detail("A", "mcp__docs__read"), B, C), "C").slice(1),
    [
      ["docs / read", 1, { A: "addedTool 1" }],
      ["docs / search", 2, { A: "missingTool 1" }],
    ]
  )
})

test("dotted names with the same joined label stay separate", () => {
  assert.deepEqual(
    summary(
      load(
        detail("A", "mcp__docs__v2.search"),
        detail("B", "mcp__docs.v2__search"),
        detail("C", "mcp__docs.v2__search")
      ),
      "C"
    ),
    [
      ["docs / v2.search", 1, { A: "addedService 1" }],
      ["docs.v2 / search", 2, { A: "missingService 1" }],
    ]
  )
})

test("comparison waits for the baseline and another trace", () => {
  for (const loaded of [load(A, B), load(C)]) {
    const { comparing, rows } = compareTraceDependencies(loaded, "C")
    assert.equal(comparing, false)
    assert.ok(rows.length > 0)
    assert.ok(rows.every((row) => row.changes.size === 0))
  }
})

test("discovery requests are not tool calls", () => {
  const request = (method: string, attrs: Attributes = {}) => ({
    "gen_ai.span.kind": "MCP",
    "mcp.server_id": "docs",
    "mcp.request_type": method,
    ...attrs,
  })
  const trace = detail(
    "C",
    request("tools/list"),
    request("resources/read", { "gen_ai.tool.name": "read" }),
    { ...request(""), "mcp.method.name": "initialize" },
    request("tools/call", { "mcp.tool_name": "search" })
  )
  assert.deepEqual(readTraceDependencies("C", trace), {
    calls: [
      {
        service: "docs",
        tool: "search",
        spanId: "C4",
        startedAt: "2026-10-16T00:00:00.000000004Z",
      },
    ],
    unidentified: 0,
  })
})

test("a trace without MCP calls is loaded and shows what it lacks", () => {
  const empty = detail("A", { "gen_ai.tool.name": "bash" })
  assert.deepEqual(readTraceDependencies("A", empty), {
    calls: [],
    unidentified: 0,
  })
  assert.deepEqual(summary(load(empty, C), "C"), [
    ["docs / search", 1, { A: "missingService 1" }],
  ])
  assert.deepEqual(summary(load(empty, C), "A"), [
    ["docs / search", 1, { C: "addedService 1" }],
  ])
})

test("masked or missing names are reported instead of merged or dropped", () => {
  const trace = detail(
    "A",
    "mcp__[REDACTED]__search",
    "mcp__docs__***",
    { "gen_ai.span.kind": "MCP", "mcp.server_id": "docs" },
    DOCS
  )
  const { calls, unidentified } = readTraceDependencies("A", trace)
  assert.deepEqual(
    calls.map((call) => call.spanId),
    ["A4"]
  )
  assert.equal(unidentified, 3)
})

test("a response that cannot prove absence is not loaded", () => {
  const span = C.spans[0]
  for (const response of [
    null,
    { ...C, traceId: "B" },
    { ...C, spans: [] },
    { ...C, view: "outline" as const },
    { ...C, meta: { complete: false } },
    {
      ...C,
      spans: [
        { ...span, contentUnavailableReason: "span_payload_limit" as const },
      ],
    },
  ])
    assert.throws(() => readTraceDependencies("C", response))
})
