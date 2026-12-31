import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import * as query from "@tanstack/react-query"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import React, { act, createElement, useState } from "react"
import { createRoot } from "react-dom/client"
import type { NativeTraceDetailResponse } from "../src/components/traces-otel/types.ts"
import * as matrix from "../src/pages/traces-otel/traceDependencyMatrix.ts"
import { nativeUiHarness } from "./nativeUiHarness.ts"

function detail(
  traceId: string,
  ...tools: string[]
): NativeTraceDetailResponse {
  return {
    traceId,
    spans: tools.map((name, i) => ({
      trace_id: traceId,
      span_id: traceId + "-" + (i + 1),
      name,
      attributes: {
        "agentic.tool.raw_name": name,
        "gen_ai.tool.call.arguments": "private",
      },
    })),
  }
}

const traces = new Map([
  ["A", detail("A", "mcp__docs__search", "mcp__docs__search")],
  ["B", detail("B", "mcp__docs__search", "mcp__crm__search")],
  ["C", detail("C", "mcp__docs__search")],
  ["D", detail("D", "mcp__docs__search", "mcp__billing__refund")],
])
const calls = new Map(
  Array.from(traces, ([id, data]) => [id, matrix.dependencyCalls(id, data)])
)
const ids = ["A", "B", "C"]

test("only selected traces contribute to MCP totals, differences and source identities", () => {
  const { rows, loaded } = matrix.dependencyMatrix(ids, calls, "C")
  assert.equal(loaded, 3)
  assert.deepEqual(
    rows.map((r) => [r.service, r.tool, r.total]),
    [
      ["docs", "search", 4],
      ["crm", "search", 1],
    ]
  )
  assert.deepEqual(rows[0].cells[0], {
    id: "A",
    spans: ["A-1", "A-2"],
    change: "more",
  })
  assert.deepEqual(rows[1].cells[1], {
    id: "B",
    spans: ["B-2"],
    change: "newService",
  })
  assert.equal(JSON.stringify(rows).includes("private"), false)
  const switched = matrix.dependencyMatrix(ids, calls, "B")
  assert.deepEqual(
    switched.rows[1].cells.map((c) => c.change),
    ["missing", null, "missing"]
  )
  assert.equal(
    matrix.dependencyMatrix(ids, calls, "A").rows[0].cells[2].change,
    "fewer"
  )
})

const discovery = {
  "gen_ai.span.kind": "MCP",
  "mcp.server_id": "docs",
  "mcp.request_type": "tools/list",
}

test("a discovery-only trace is loaded with no calls", () => {
  const trace = detail("C", "tools/list", "resources/list")
  trace.spans[0].attributes = discovery
  trace.spans[1].attributes = {
    ...discovery,
    "mcp.request_type": "resources/list",
    "gen_ai.tool.name": "list",
  }
  const results = new Map(calls)
  results.set("C", matrix.dependencyCalls("C", trace))
  const model = matrix.dependencyMatrix(ids, results, "C")
  assert.equal(model.loaded, 3)
  assert.deepEqual(results.get("C"), [])
  assert.deepEqual(model.rows[0].cells[2].spans, [])
})

test("discovery in the baseline neither pauses comparison nor adds a source", () => {
  const trace = detail("C", "tools/list", "tools/call")
  trace.spans[0].attributes = discovery
  trace.spans[1].attributes = {
    ...discovery,
    "mcp.request_type": "tools/call",
    "mcp.tool_name": "search",
  }
  const results = new Map(calls)
  results.set("C", matrix.dependencyCalls("C", trace))
  const model = matrix.dependencyMatrix(ids, results, "C")
  assert.equal(model.loaded, 3)
  assert.equal(model.comparing, true)
  assert.deepEqual(
    model.rows.map((r) => r.total),
    [4, 1]
  )
  assert.deepEqual(model.rows[0].cells[2].spans, ["C-2"])
})

test("an explicit tool call still requires an identifiable service and tool", () => {
  const trace = detail("C", "tools/call")
  trace.spans[0].attributes = { ...discovery, "mcp.request_type": "tools/call" }
  assert.throws(
    () => matrix.dependencyCalls("C", trace),
    /Incomplete MCP identity/
  )
})

test("service and tool remain distinct even with dots or a second tool on the same service", () => {
  const data = new Map([
    ["A", matrix.dependencyCalls("A", detail("A", "mcp__docs__v2.search"))],
    ["B", matrix.dependencyCalls("B", detail("B", "mcp__docs.v2__lookup"))],
    ["C", matrix.dependencyCalls("C", detail("C", "mcp__docs.v2__search"))],
  ])
  const { rows } = matrix.dependencyMatrix(ids, data, "C")
  assert.equal(new Set(rows.map((row) => row.key)).size, 3)
  assert.deepEqual(
    rows.map((row) => [row.service, row.tool, row.total]),
    [
      ["docs", "v2.search", 1],
      ["docs.v2", "lookup", 1],
      ["docs.v2", "search", 1],
    ]
  )
  assert.equal(rows[0].cells[0].change, "newService")
  assert.equal(rows[1].cells[1].change, "newTool")
  assert.equal(rows[2].cells[0].change, "missing")
})

test("incomplete, ambiguous or unrelated trace evidence cannot create a missing call", () => {
  const good = traces.get("A")!
  for (const bad of [
    { ...good, traceId: "B" },
    { ...good, view: "outline" as const },
    { ...good, meta: { complete: false } },
    { ...good, meta: { complete: true, expectedSpanCount: 3 } },
    { ...good, spans: [...good.spans, ...good.spans] },
    { ...good, spans: traces.get("B")!.spans },
    { ...good, spans: [] },
    {
      ...good,
      spans: [{ ...good.spans[0], attributes: { "agentic.tool.type": "mcp" } }],
    },
  ])
    assert.throws(() => matrix.dependencyCalls("A", bad))
})

test("non-MCP and blocked operations do not contribute, while observed failures count", () => {
  const mixed = detail("A", "native", "mcp__docs__search", "mcp__docs__search")
  mixed.spans[1].attributes!["pilot.tool.outcome"] = "blocked"
  mixed.spans[2].status_code = 2
  assert.deepEqual(matrix.dependencyCalls("A", mixed), [
    { service: "docs", tool: "search", spanId: "A-3" },
  ])
})

test("a missing peer is unknown, a loaded trace without MCP calls is zero", () => {
  const partial = new Map(calls)
  partial.delete("B")
  partial.set("A", [])
  const model = matrix.dependencyMatrix(ids, partial, "C")
  assert.equal(model.loaded, 2)
  assert.equal(model.comparing, true)
  assert.deepEqual(model.rows[0].cells[1], {
    id: "B",
    spans: null,
    change: null,
  })
  assert.deepEqual(model.rows[0].cells[0], {
    id: "A",
    spans: [],
    change: "missing",
  })
  assert.equal(matrix.dependencyMatrix(ids, partial, "D").comparing, false)
  partial.delete("A")
  assert.equal(matrix.dependencyMatrix(ids, partial, "C").comparing, false)
})

async function openFixture(
  unavailable: string[] = [],
  readA?: (signal: AbortSignal) => Promise<NativeTraceDetailResponse>
) {
  const dom = new JSDOM("<div id='root'></div>")
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [name, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, {
      configurable: true,
      writable: true,
      value,
    })
  }
  const i18n = createInstance()
  await i18n.init({
    lng: "en",
    resources: {
      en: {
        translation: JSON.parse(
          readFileSync(
            new URL("../src/i18n/locales/en-US.json", import.meta.url),
            "utf8"
          )
        ),
      },
    },
  })
  const requests: string[] = []
  const sources: unknown[] = []
  const bounds = { from: "2026-12-01T01:00Z", to: "2026-12-01T02:00Z" }
  const client = new QueryClient()
  const { TraceInsights } = nativeUiHarness({
    react: React,
    "@tanstack/react-query": query,
    "react-i18next": { useTranslation: () => ({ t: i18n.t.bind(i18n) }) },
    "./traceDependencyMatrix": matrix,
    "lucide-react": { ArrowUpRight: () => null, Network: () => null },
    "@/components/dialogs/DialogContent": { DialogContent: "section" },
    "@/components/ui/dialog": {
      Dialog: ({ children }: { children: React.ReactNode }) => children,
      DialogHeader: "header",
      DialogTitle: "h2",
      DialogDescription: "p",
    },
    "@/components/ui/button": { Button: "button" },
    "@/components/ui/table": {
      Table: "table",
      TableHeader: "thead",
      TableBody: "tbody",
      TableHead: "th",
      TableCell: "td",
      TableRow: "tr",
    },
    "@/components/traces-otel/api": {
      fetchNativeTraceDetail: async (
        space: string,
        id: string,
        params: Record<string, unknown>
      ) => {
        requests.push(id)
        assert.equal(space, "space")
        const { signal, ...rest } = params
        assert.ok(signal instanceof AbortSignal)
        assert.deepEqual(rest, {
          agentUuid: "agent",
          agentProduct: "framework",
          sourceSystem: "signoz",
          ...bounds,
        })
        if (id === "A" && readA) return { code: 0, data: await readA(signal) }
        if (unavailable.includes(id)) return { code: 3035 }
        return { code: 0, data: traces.get(id) }
      },
    },
  }).load<typeof import("../src/pages/traces-otel/TraceInsights.tsx")>(
    "pages/traces-otel/TraceInsights.tsx"
  )
  const root = createRoot(dom.window.document.getElementById("root")!)
  function Scene({
    traceIds,
    userUuid,
  }: {
    traceIds: string[]
    userUuid: string
  }) {
    const [viewingSource, view] = useState(false)
    return createElement(
      React.Fragment,
      null,
      createElement(TraceInsights, {
        key: JSON.stringify([userUuid, traceIds]),
        traceIds,
        userUuid,
        agentUuid: "agent",
        spaceId: "space",
        agentProduct: "framework",
        window: bounds,
        viewingSource,
        onSource: (...args) => {
          sources.push(args)
          view(true)
        },
      }),
      viewingSource &&
        createElement(
          "button",
          { type: "button", onClick: () => view(false) },
          "Return"
        )
    )
  }
  const render = async (traceIds = ids, userUuid = "user") =>
    act(async () => {
      root.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(Scene, { traceIds, userUuid })
        )
      )
    })
  await render()
  function button(label: string) {
    const el = [...dom.window.document.querySelectorAll("button")].find(
      (el) =>
        el.textContent === label || el.getAttribute("aria-label") === label
    )
    assert.ok(el, label)
    return el
  }
  return {
    bounds,
    requests,
    sources,
    render,
    button,
    text: () => dom.window.document.body.textContent ?? "",
    click: async (label: string) => {
      await act(async () => button(label).click())
      await act(async () => {
        await new Promise((resolve) => {
          setTimeout(resolve, 15)
        })
      })
    },
    async close() {
      await act(async () => root.unmount())
      client.clear()
      dom.window.close()
      for (const [key, value] of originals) {
        if (value) Object.defineProperty(globalThis, key, value)
        else Reflect.deleteProperty(globalThis, key)
      }
    },
  }
}

test("switching baseline and returning from a specific source keep the loaded selection", async () => {
  const h = await openFixture()
  try {
    await h.render(["A", "B"])
    assert.equal(h.button("Architecture Insights").disabled, true)
    await h.render(["A", "B", "C", "D", "E", "F"])
    assert.equal(h.button("Architecture Insights").disabled, true)
    await h.render(["A", "B", "C", "D", "E"])
    assert.equal(h.button("Architecture Insights").disabled, false)
    await h.render()
    await h.click("Architecture Insights")
    assert.match(h.text(), /3\/3 traces loaded/)
    assert.match(h.text(), /Repeated call/)
    assert.match(h.text(), /New service/)
    await h.click("Set B as baseline")
    assert.match(h.text(), /Missing/)
    assert.doesNotMatch(h.text(), /New service/)
    await h.click("Inspect docs / search in A (2)")
    await h.click("A-2")
    assert.deepEqual(h.sources, [["A", "A-2", h.bounds]])
    assert.doesNotMatch(h.text(), /traces loaded/)
    await h.click("Return")
    assert.equal(
      h.button("Set B as baseline").getAttribute("aria-pressed"),
      "true"
    )
    assert.ok(h.button("A-2"))
    assert.deepEqual(h.requests, ids)
  } finally {
    await h.close()
  }
})

test("failed baseline pauses until replacement, and retry reads only failed trace", async () => {
  const missing = ["C"]
  const h = await openFixture(missing)
  try {
    await h.click("Architecture Insights")
    assert.match(h.text(), /2\/3 traces loaded/)
    assert.match(h.text(), /Comparison paused/)
    assert.doesNotMatch(h.text(), /Repeated call|New service|Missing/)
    await h.click("Set A as baseline")
    assert.match(h.text(), /New service/)
    missing.pop()
    await h.click("Retry C")
    assert.match(h.text(), /3\/3 traces loaded/)
    assert.deepEqual(h.requests, [...ids, "C"])
  } finally {
    await h.close()
  }
})

test("the baseline alone cannot establish equal dependencies", async () => {
  const h = await openFixture(["A", "B"])
  try {
    await h.click("Architecture Insights")
    assert.match(h.text(), /1\/3 traces loaded/)
    assert.match(h.text(), /at least one other trace/)
    assert.doesNotMatch(h.text(), /Repeated call|New service|Missing/)
  } finally {
    await h.close()
  }
})

test("changing user scope drops pending results and never flashes the previous selection", async () => {
  let release!: () => void
  let signal: AbortSignal | undefined
  const waiting = new Promise<void>((resolve) => {
    release = resolve
  })
  const failed = ["B"]
  const h = await openFixture(failed, async (s) => {
    if (signal) return traces.get("A")!
    signal = s
    await waiting
    return detail("A", "mcp__old__secret")
  })
  try {
    await h.click("Architecture Insights")
    assert.match(h.text(), /1\/3 traces loaded/)
    assert.match(h.text(), /Loading/)
    assert.doesNotMatch(h.text(), /at least one other trace/)
    await h.render(ids, "another")
    assert.equal(signal?.aborted, true)
    failed.pop()
    await h.click("Architecture Insights")
    await act(async () => {
      release()
      await waiting
    })
    assert.match(h.text(), /3\/3 traces loaded/)
    assert.match(h.text(), /Repeated call/)
    assert.doesNotMatch(h.text(), /secret/)
    assert.deepEqual(h.requests, [...ids, ...ids])
  } finally {
    await h.close()
  }
})
