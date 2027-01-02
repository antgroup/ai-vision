import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"
import { act, createElement, type ComponentType, type ReactNode } from "react"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import ts from "typescript"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../src/components/traces-otel/types.ts"
import type { TraceInsightsViewProps } from "../src/pages/traces-otel/TraceInsightsPage.tsx"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))

const boot = new JSDOM("")
Object.defineProperty(globalThis, "window", {
  configurable: true,
  value: boot.window,
})
Object.defineProperty(globalThis, "document", {
  configurable: true,
  value: boot.window.document,
})
const { createRoot } =
  require("react-dom/client") as typeof import("react-dom/client")
boot.window.close()

const i18n = createInstance()
await i18n.init({
  lng: "en-US",
  resources: {
    "en-US": {
      translation: JSON.parse(
        readFileSync(
          new URL("../src/i18n/locales/en-US.json", import.meta.url),
          "utf8"
        )
      ),
    },
  },
  interpolation: { escapeValue: false },
})

const pageHarness = {
  searchParams: new URLSearchParams(),
  spaceId: "space-a" as string | null,
  agentProduct: "Codex",
  agentUuid: "agent" as string | null,
  agentLoading: false,
  timeRange: "3h",
  isCustom: false,
  fromTimestamp: "",
  toTimestamp: "",
  queryRefreshTick: 0,
  configsPending: false,
  details: new Map<string, NativeTraceDetailResponse>(),
  lastQueryOptions: [] as Array<{ enabled?: boolean; queryKey: unknown[] }>,
}

const cache = new Map<string, Record<string, unknown>>()
function load(path: string): Record<string, unknown> {
  const file = resolve(sourceRoot, path)
  if (cache.has(file)) return cache.get(file)!
  const exports = {}
  cache.set(file, exports)
  const { outputText } = ts.transpileModule(readFileSync(file, "utf8"), {
    fileName: file,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  })
  new Function("require", "exports", outputText)((name: string) => {
    if (name === "react-i18next")
      return { useTranslation: () => ({ t: i18n.t.bind(i18n), i18n }) }
    if (name === "react-router-dom") {
      return {
        Link: ({
          to,
          children,
          ...rest
        }: {
          to: string
          children: ReactNode
          [key: string]: unknown
        }) => createElement("a", { href: to, ...rest }, children),
        useLocation: () => ({ state: null }),
        useNavigate: () => () => {},
        useSearchParams: () => [pageHarness.searchParams],
      }
    }
    if (name === "@tanstack/react-query") {
      return {
        useQueries: ({
          queries,
        }: {
          queries: Array<{ enabled?: boolean; queryKey: unknown[] }>
        }) => {
          pageHarness.lastQueryOptions = queries
          return queries.map((query) => {
            if (!query.enabled) {
              return {
                isPending: true,
                isSuccess: false,
                isError: false,
                isFetching: false,
                data: undefined,
                refetch: async () => {},
              }
            }
            const traceId = String(query.queryKey[3] ?? "")
            const detail = pageHarness.details.get(traceId)
            return detail
              ? {
                  isPending: false,
                  isSuccess: true,
                  isError: false,
                  isFetching: false,
                  data: detail,
                  refetch: async () => {},
                }
              : {
                  isPending: false,
                  isSuccess: false,
                  isError: true,
                  isFetching: false,
                  data: undefined,
                  refetch: async () => {},
                }
          })
        },
        useQuery: () => ({
          isPending: pageHarness.configsPending,
          data: [],
        }),
      }
    }
    if (name === "@/components/layout/PageBreadcrumb") {
      return { PageBreadcrumb: () => null }
    }
    if (name === "@/contexts/AgentContext") {
      return {
        useAgent: () => ({
          currentAgent: pageHarness.agentProduct
            ? {
                agent_product: pageHarness.agentProduct,
                uuid: pageHarness.agentUuid,
              }
            : null,
          loading: pageHarness.agentLoading,
        }),
      }
    }
    if (name === "@/contexts/SpaceContext") {
      return {
        useSpace: () => ({
          currentSpace: pageHarness.spaceId
            ? { id: pageHarness.spaceId }
            : null,
        }),
      }
    }
    if (name === "@/contexts/TimeFilterContext") {
      return {
        useTimeFilter: () => ({
          timeRange: pageHarness.timeRange,
          isCustom: pageHarness.isCustom,
          fromTimestamp: pageHarness.fromTimestamp,
          toTimestamp: pageHarness.toTimestamp,
          queryRefreshTick: pageHarness.queryRefreshTick,
        }),
      }
    }
    if (name === "@/components/traces-otel/api") {
      return { fetchNativeTraceDetail: async () => ({ code: 0, data: null }) }
    }
    if (name === "@/labs/mcp/mcpApi") {
      return { listMcpConfigs: async () => [] }
    }
    if (name === "./useCompareTraceHref") {
      return { useCompareTraceHref: () => () => "/trace" }
    }
    if (name.startsWith("@/") || name.startsWith(".")) {
      const candidate = name.startsWith("@/")
        ? resolve(sourceRoot, name.slice(2))
        : resolve(dirname(file), name)
      const actual = [candidate, candidate + ".ts", candidate + ".tsx"].find(
        existsSync
      )
      if (!actual) throw Error(`Missing ${name}`)
      return load(actual)
    }
    return require(name)
  }, exports)
  return exports
}

const { buildTraceInsightsModel } = load(
  "pages/traces-otel/traceInsightsData.ts"
) as typeof import("../src/pages/traces-otel/traceInsightsData.ts")
const { TraceInsightsPage, TraceInsightsView } = load(
  "pages/traces-otel/TraceInsightsPage.tsx"
) as {
  TraceInsightsPage: ComponentType
  TraceInsightsView: ComponentType<TraceInsightsViewProps>
}

const EPOCH_MS = 1_700_000_000_000
const ns = (ms: number) => String((EPOCH_MS + ms) * 1_000_000)

function mkMcpSpan(
  traceId: string,
  spanId: string,
  rawName: string,
  startMs: number
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    parent_span_id: `${traceId}-root`,
    name: rawName,
    start_time_unix_nano: ns(startMs),
    end_time_unix_nano: ns(startMs + 40),
    status: { code: "STATUS_CODE_OK", message: "" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.type": "mcp",
      "agentic.tool.raw_name": rawName,
      "agentic.tool.duration_ms": 40,
    },
  }
}

function mkDetail(
  traceId: string,
  spans: OTelSpan[]
): NativeTraceDetailResponse {
  return {
    traceId,
    spans: [
      {
        trace_id: traceId,
        span_id: `${traceId}-root`,
        name: `Task ${traceId}`,
        start_time_unix_nano: ns(0),
        end_time_unix_nano: ns(1000),
        attributes: {},
      },
      ...spans,
    ],
    semantics: {
      input: `Task ${traceId}`,
      output: "ok",
      rootObservationId: `${traceId}-root`,
      rootSelectionReason: "root",
      missingParentIds: [],
      outputState: "available",
    },
  }
}

function abcDetails() {
  return new Map<string, NativeTraceDetailResponse>([
    [
      "trace-a",
      mkDetail("trace-a", [
        mkMcpSpan("trace-a", "a-docs-1", "mcp__docs__search", 100),
        mkMcpSpan("trace-a", "a-docs-2", "mcp__docs__search", 200),
      ]),
    ],
    [
      "trace-b",
      mkDetail("trace-b", [
        mkMcpSpan("trace-b", "b-docs-1", "mcp__docs__search", 100),
        mkMcpSpan("trace-b", "b-crm-1", "mcp__crm__search", 200),
      ]),
    ],
    [
      "trace-c",
      mkDetail("trace-c", [
        mkMcpSpan("trace-c", "c-docs-1", "mcp__docs__search", 100),
      ]),
    ],
  ])
}

async function mountView(props: TraceInsightsViewProps) {
  const dom = new JSDOM("<div id='root'></div>", {
    url: "https://test.invalid",
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [key, value] of [
    ["IS_REACT_ACT_ENVIRONMENT", true],
    ["window", dom.window],
    ["document", dom.window.document],
    ["HTMLElement", dom.window.HTMLElement],
    ["Node", dom.window.Node],
  ] as const) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, { configurable: true, value })
  }
  const host = dom.window.document.getElementById("root")!
  const root = createRoot(host)
  await act(async () => {
    root.render(createElement(TraceInsightsView, props))
  })
  return {
    host,
    async rerender(nextProps: TraceInsightsViewProps) {
      await act(async () => {
        root.render(createElement(TraceInsightsView, nextProps))
      })
    },
    async unmount() {
      await act(async () => {
        root.unmount()
      })
      dom.window.close()
      for (const [key, descriptor] of originals) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor)
        else Reflect.deleteProperty(globalThis, key)
      }
    },
  }
}

test("renders A/B/C exact counts, honest distinction without speculative claims, and expandable source span links", async () => {
  const selectedBaselines: string[] = []
  const model = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-c",
    detailsByTraceId: abcDetails(),
  })
  const view = await mountView({
    model,
    loading: false,
    invalidSelection: false,
    selectedCount: 3,
    isRetryingFailed: false,
    onSelectBaseline: (id) => selectedBaselines.push(id),
    onRetryFailed: () => {},
    traceHref: (traceId, spanId) =>
      spanId
        ? `/trace?traceId=${traceId}&focus_span=${spanId}`
        : `/trace?traceId=${traceId}`,
  })
  try {
    assert.equal(
      view.host.querySelector('[data-testid="insights-total-docs.search"]')
        ?.textContent,
      "4"
    )
    assert.equal(
      view.host.querySelector('[data-testid="insights-total-crm.search"]')
        ?.textContent,
      "1"
    )
    const docsRowText =
      view.host.querySelector('[data-testid="insights-row-docs.search"]')
        ?.textContent ?? ""
    const crmRowText =
      view.host.querySelector('[data-testid="insights-row-crm.search"]')
        ?.textContent ?? ""
    assert.match(docsRowText, /\+1 extra call/)
    assert.match(crmRowText, /New service/)
    // Honest wording: never infers retry or task success as a diagnosis.
    assert.doesNotMatch(docsRowText, /retried|task succeeded/i)
    assert.doesNotMatch(crmRowText, /retried|task succeeded/i)

    // Expand source spans for docs.search and inspect direct span links.
    const expandButton = view.host.querySelector(
      '[data-testid="insights-row-docs.search"] button[aria-expanded]'
    ) as HTMLButtonElement
    assert.equal(expandButton.getAttribute("aria-expanded"), "false")
    await act(async () => {
      expandButton.click()
    })
    assert.equal(expandButton.getAttribute("aria-expanded"), "true")
    const spanLinks = [
      ...view.host.querySelectorAll(
        '[data-testid="insights-spans-docs.search"] a'
      ),
    ].map((anchor) => anchor.getAttribute("href"))
    assert.deepEqual(spanLinks, [
      "/trace?traceId=trace-c&focus_span=c-docs-1",
      "/trace?traceId=trace-a&focus_span=a-docs-1",
      "/trace?traceId=trace-a&focus_span=a-docs-2",
      "/trace?traceId=trace-b&focus_span=b-docs-1",
    ])

    // Clicking Set as baseline on trace-b emits callback.
    const setBaselineB = view.host.querySelector(
      '[data-testid="insights-trace-card-trace-b"] button'
    ) as HTMLButtonElement
    await act(async () => {
      setBaselineB.click()
    })
    assert.deepEqual(selectedBaselines, ["trace-b"])
  } finally {
    await view.unmount()
  }
})

test("renders missing-baseline pause alert and recovers when user selects a loaded baseline", async () => {
  const details = abcDetails()
  details.delete("trace-c")
  const selectedBaselines: string[] = []
  let retries = 0

  const pausedModel = buildTraceInsightsModel({
    selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
    baselineTraceId: "trace-c",
    detailsByTraceId: details,
  })
  const view = await mountView({
    model: pausedModel,
    loading: false,
    invalidSelection: false,
    selectedCount: 3,
    isRetryingFailed: false,
    onSelectBaseline: (id) => selectedBaselines.push(id),
    onRetryFailed: () => {
      retries += 1
    },
    traceHref: (traceId) => `/trace?traceId=${traceId}`,
  })
  try {
    const alert = view.host.querySelector(
      '[data-testid="insights-baseline-missing"]'
    )
    assert.ok(alert)
    assert.match(alert.textContent ?? "", /2\/3 loaded/)
    // Comparison table must be paused while baseline is missing.
    assert.equal(view.host.querySelector("table"), null)

    const buttons = [...alert.querySelectorAll("button")]
    const useB = buttons.find((button) =>
      (button.textContent ?? "").includes("Use trace-b as baseline")
    )!
    await act(async () => {
      useB.click()
    })
    assert.deepEqual(selectedBaselines, ["trace-b"])

    const retryBtn = buttons.find((button) =>
      (button.textContent ?? "").includes("Retry failed")
    )!
    await act(async () => {
      retryBtn.click()
    })
    assert.equal(retries, 1)

    // After switching to trace-b, partial 2/3 comparison resumes honestly.
    const partialModel = buildTraceInsightsModel({
      selectedTraceIds: ["trace-a", "trace-b", "trace-c"],
      baselineTraceId: "trace-b",
      detailsByTraceId: details,
    })
    await view.rerender({
      model: partialModel,
      loading: false,
      invalidSelection: false,
      selectedCount: 3,
      isRetryingFailed: false,
      onSelectBaseline: () => {},
      onRetryFailed: () => {},
      traceHref: (traceId) => `/trace?traceId=${traceId}`,
    })
    assert.ok(
      view.host.querySelector('[data-testid="insights-partial-coverage"]')
    )
    assert.equal(
      view.host.querySelector('[data-testid="insights-total-docs.search"]')
        ?.textContent,
      "3"
    )
    assert.match(
      view.host.querySelector(
        '[data-testid="insights-cell-docs.search-trace-c"]'
      )?.textContent ?? "",
      /—.*Unavailable/
    )
  } finally {
    await view.unmount()
  }
})

async function mountPage() {
  const dom = new JSDOM("<div id='root'></div>", {
    url: "https://test.invalid",
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [key, value] of [
    ["IS_REACT_ACT_ENVIRONMENT", true],
    ["window", dom.window],
    ["document", dom.window.document],
    ["HTMLElement", dom.window.HTMLElement],
    ["Node", dom.window.Node],
  ] as const) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, { configurable: true, value })
  }
  const host = dom.window.document.getElementById("root")!
  const root = createRoot(host)
  await act(async () => {
    root.render(createElement(TraceInsightsPage))
  })
  return {
    host,
    async rerender() {
      await act(async () => {
        root.render(createElement(TraceInsightsPage))
      })
    },
    async unmount() {
      await act(async () => {
        root.unmount()
      })
      dom.window.close()
      for (const [key, descriptor] of originals) {
        if (descriptor) Object.defineProperty(globalThis, key, descriptor)
        else Reflect.deleteProperty(globalThis, key)
      }
    },
  }
}

test("empty spaceId renders all_failed alert instead of spinning forever, and agentLoading gates traceQueries", async () => {
  pageHarness.searchParams = new URLSearchParams(
    "trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-c"
  )
  pageHarness.spaceId = null
  pageHarness.agentLoading = false
  pageHarness.configsPending = true
  pageHarness.details = abcDetails()
  pageHarness.queryRefreshTick = 0

  const view = await mountPage()
  try {
    // With empty spaceId (inaccessible Space), never spin forever: render all_failed alert.
    assert.equal(view.host.querySelector('[role="status"]'), null)
    const alert = view.host.querySelector('[role="alert"]')
    assert.ok(alert)
    assert.match(alert.textContent ?? "", /Unable to load selected traces/)
    assert.ok(
      pageHarness.lastQueryOptions.every((option) => option.enabled === false)
    )

    // With spaceId present but agentLoading true, traceQueries stay gated off and loading shows.
    pageHarness.spaceId = "space-a"
    pageHarness.agentLoading = true
    pageHarness.configsPending = false
    await view.rerender()
    assert.ok(
      pageHarness.lastQueryOptions.every((option) => option.enabled === false)
    )
    assert.ok(view.host.querySelector('[role="status"]'))
  } finally {
    pageHarness.spaceId = "space-a"
    pageHarness.agentLoading = false
    pageHarness.configsPending = false
    await view.unmount()
  }
})

test("unattributed MCP span renders neutral New tool badge while existing-service new tool keeps its distinct badge", async () => {
  const details = new Map<string, NativeTraceDetailResponse>([
    ["t1", mkDetail("t1", [mkMcpSpan("t1", "s1", "mcp__docs__search", 100)])],
    [
      "t2",
      mkDetail("t2", [
        mkMcpSpan("t2", "s2", "mcp__docs__search", 100),
        mkMcpSpan("t2", "s3", "mcp__docs__list", 150),
        {
          trace_id: "t2",
          span_id: "s4",
          parent_span_id: "t2-root",
          name: "custom_mcp_call",
          start_time_unix_nano: ns(200),
          end_time_unix_nano: ns(240),
          status: { code: "STATUS_CODE_OK", message: "" },
          attributes: { "agentic.tool.type": "mcp" },
        },
      ]),
    ],
    ["t3", mkDetail("t3", [mkMcpSpan("t3", "s5", "mcp__docs__search", 100)])],
  ])
  const model = buildTraceInsightsModel({
    selectedTraceIds: ["t1", "t2", "t3"],
    baselineTraceId: "t1",
    detailsByTraceId: details,
  })
  const view = await mountView({
    model,
    loading: false,
    invalidSelection: false,
    selectedCount: 3,
    isRetryingFailed: false,
    onSelectBaseline: () => {},
    onRetryFailed: () => {},
    traceHref: (traceId) => `/trace?traceId=${traceId}`,
  })
  try {
    const unattributedBadge = view.host.querySelector(
      '[data-testid="insights-row-custom_mcp_call"] td:nth-child(2)'
    )?.textContent
    assert.equal(unattributedBadge, "New tool")

    const existingServiceNewToolBadge = view.host.querySelector(
      '[data-testid="insights-row-docs.list"] td:nth-child(2)'
    )?.textContent
    assert.equal(existingServiceNewToolBadge, "New tool on existing service")
  } finally {
    await view.unmount()
  }
})

test("baseline switch keeps expanded spans and filter intact while refreshTick/scope/selection change resets them", async () => {
  pageHarness.searchParams = new URLSearchParams(
    "trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-c"
  )
  pageHarness.spaceId = "space-a"
  pageHarness.agentProduct = "Codex"
  pageHarness.agentUuid = "agent"
  pageHarness.agentLoading = false
  pageHarness.configsPending = false
  pageHarness.queryRefreshTick = 0
  pageHarness.details = abcDetails()

  const view = await mountPage()
  try {
    // Expand docs.search and activate the "Extra calls" filter.
    const expandButton = view.host.querySelector(
      '[data-testid="insights-row-docs.search"] button[aria-expanded]'
    ) as HTMLButtonElement
    await act(async () => {
      expandButton.click()
    })
    assert.ok(
      view.host.querySelector('[data-testid="insights-spans-docs.search"]')
    )

    const extraCallsFilter = [
      ...view.host.querySelectorAll('[role="group"] button'),
    ].find((btn) =>
      (btn.textContent ?? "").includes("Extra calls")
    ) as HTMLButtonElement
    await act(async () => {
      extraCallsFilter.click()
    })
    assert.equal(extraCallsFilter.getAttribute("aria-pressed"), "true")
    assert.equal(
      view.host.querySelector('[data-testid="insights-row-crm.search"]'),
      null
    )

    // Switch baseline C -> B: expanded spans and active filter must stay intact.
    pageHarness.searchParams = new URLSearchParams(
      "trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-b"
    )
    await view.rerender()
    assert.ok(
      view.host.querySelector('[data-testid="insights-spans-docs.search"]')
    )
    const extraCallsAfterBaseline = [
      ...view.host.querySelectorAll('[role="group"] button'),
    ].find((btn) =>
      (btn.textContent ?? "").includes("Extra calls")
    ) as HTMLButtonElement
    assert.equal(extraCallsAfterBaseline.getAttribute("aria-pressed"), "true")

    // Increment refreshTick: keyed TraceInsightsView remounts and resets filter & expandedRowKeys.
    pageHarness.queryRefreshTick = 1
    await view.rerender()
    assert.equal(
      view.host.querySelector('[data-testid="insights-spans-docs.search"]'),
      null
    )
    const allFilterAfterRefresh = [
      ...view.host.querySelectorAll('[role="group"] button'),
    ].find((btn) =>
      (btn.textContent ?? "").includes("All")
    ) as HTMLButtonElement
    assert.equal(allFilterAfterRefresh.getAttribute("aria-pressed"), "true")
    assert.ok(
      view.host.querySelector('[data-testid="insights-row-crm.search"]')
    )
  } finally {
    pageHarness.queryRefreshTick = 0
    await view.unmount()
  }
})
