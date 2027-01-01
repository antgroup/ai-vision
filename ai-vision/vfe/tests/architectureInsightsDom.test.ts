import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"
import { createInstance } from "i18next"
import { JSDOM } from "jsdom"
import React, { act, createElement, useState } from "react"
import ts from "typescript"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../src/components/traces-otel/types.ts"

const require = createRequire(import.meta.url)

// Bootstrap React DOM & TanStack Query globals in browser mode.
const bootstrapDOM = new JSDOM("", { url: "https://test.invalid" })
const domGlobals = {
  window: bootstrapDOM.window,
  document: bootstrapDOM.window.document,
}
const originalDOMGlobals = new Map<string, PropertyDescriptor | undefined>()
for (const [name, value] of Object.entries(domGlobals)) {
  originalDOMGlobals.set(
    name,
    Object.getOwnPropertyDescriptor(globalThis, name)
  )
  Object.defineProperty(globalThis, name, {
    configurable: true,
    value,
    writable: true,
  })
}
const { createRoot } =
  require("react-dom/client") as typeof import("react-dom/client")
const { QueryClient, QueryClientProvider } =
  require("@tanstack/react-query") as typeof import("@tanstack/react-query")
for (const [name, descriptor] of originalDOMGlobals) {
  if (descriptor) Object.defineProperty(globalThis, name, descriptor)
  else Reflect.deleteProperty(globalThis, name)
}
bootstrapDOM.window.close()

const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))
const enUS = JSON.parse(
  readFileSync(resolve(sourceRoot, "i18n/locales/en-US.json"), "utf8")
)
const i18n = createInstance()
i18n.init({
  lng: "en-US",
  resources: { "en-US": { translation: enUS } },
  initImmediate: false,
})

function load<T>(
  file: string,
  cache = new Map<string, unknown>(),
  boundaries: Record<string, unknown> = {}
): T {
  const path = resolve(sourceRoot, file)
  if (cache.has(path)) return cache.get(path) as T
  const exports = {}
  cache.set(path, exports)
  const code = ts.transpileModule(readFileSync(path, "utf8"), {
    fileName: path,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText
  new Function("require", "exports", code)((name: string) => {
    if (name in boundaries) return boundaries[name]
    if (name === "react-i18next") {
      return {
        useTranslation: () => ({
          t: i18n.t.bind(i18n),
          i18n: { resolvedLanguage: "en-US" },
        }),
      }
    }
    if (name === "@/components/ui/dialog") {
      return {
        Dialog: ({ children }: { children?: React.ReactNode }) =>
          createElement("div", { role: "dialog" }, children),
        DialogTitle: ({ children, ...props }: Record<string, unknown>) =>
          createElement("h2", props, children as React.ReactNode),
      }
    }
    if (name === "@/components/dialogs/DialogContent") {
      return {
        DialogContent: ({ children }: { children?: React.ReactNode }) =>
          createElement("div", { "data-testid": "dialog-content" }, children),
      }
    }
    if (name === "@/components/ui/button") {
      return {
        Button: ({
          size: _size,
          variant: _variant,
          asChild: _asChild,
          ...props
        }: Record<string, unknown>) => {
          void _size
          void _variant
          void _asChild
          return createElement("button", { type: "button", ...props })
        },
      }
    }
    if (name.startsWith("@/") || name.startsWith(".")) {
      const candidate = name.startsWith("@/")
        ? resolve(sourceRoot, name.slice(2))
        : resolve(dirname(path), name)
      const actual = [candidate, candidate + ".ts", candidate + ".tsx"].find(
        existsSync
      )
      if (!actual) throw Error(`Missing dependency ${name}`)
      return load(actual, cache, boundaries)
    }
    return require(name)
  }, exports)
  return exports as T
}

const { TraceArchitectureInsightsDialog } = load<
  typeof import("../src/pages/traces-otel/TraceArchitectureInsightsDialog.tsx")
>("pages/traces-otel/TraceArchitectureInsightsDialog.tsx")
const { dependencyKey } = load<
  typeof import("../src/pages/traces-otel/architectureInsightsData.ts")
>("pages/traces-otel/architectureInsightsData.ts")

const EPOCH_MS = 1_700_000_000_000
const ns = (ms: number) => String((EPOCH_MS + ms) * 1_000_000)

function mkMcpSpan(
  traceId: string,
  spanId: string,
  service: string,
  tool: string,
  startMs: number
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    name: `${service}.${tool}`,
    start_time_unix_nano: ns(startMs),
    end_time_unix_nano: ns(startMs + 20),
    attributes: {
      "agentic.tool.raw_name": `mcp__${service}__${tool}`,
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

async function withDom(
  fn: (container: HTMLElement, doc: Document) => Promise<void>
) {
  const dom = new JSDOM(
    "<!doctype html><html><body><div id='root'></div></body></html>",
    {
      url: "https://test.invalid/trace",
    }
  )
  const prevWindow = globalThis.window
  const prevDoc = globalThis.document
  const prevAct = (globalThis as Record<string, unknown>)
    .IS_REACT_ACT_ENVIRONMENT
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    value: dom.window,
    writable: true,
  })
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: dom.window.document,
    writable: true,
  })
  ;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true
  try {
    const container = dom.window.document.getElementById("root")!
    await fn(container, dom.window.document)
  } finally {
    Object.defineProperty(globalThis, "window", {
      configurable: true,
      value: prevWindow,
      writable: true,
    })
    Object.defineProperty(globalThis, "document", {
      configurable: true,
      value: prevDoc,
      writable: true,
    })
    ;(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = prevAct
    dom.window.close()
  }
}

async function flushMicrotasks() {
  for (let i = 0; i < 6; i += 1) {
    await act(async () => {
      await new Promise<void>((resolvePromise) => {
        setTimeout(resolvePromise, 5)
      })
    })
  }
}

const SCENARIO_DETAILS: Record<string, NativeTraceDetailResponse> = {
  "trace-a": mkDetail("trace-a", [
    mkMcpSpan("trace-a", "span-a-1", "docs", "search", 100),
    mkMcpSpan("trace-a", "span-a-2", "docs", "search", 200),
  ]),
  "trace-b": mkDetail("trace-b", [
    mkMcpSpan("trace-b", "span-b-1", "docs", "search", 100),
    mkMcpSpan("trace-b", "span-b-2", "crm", "search", 250),
  ]),
  "trace-c": mkDetail("trace-c", [
    mkMcpSpan("trace-c", "span-c-1", "docs", "search", 100),
  ]),
}

test("DOM AC1-AC3: renders counts, distinguishes repeated call vs added service, switches baseline, and preserves selections after opening a source span", async () => {
  await withDom(async (container, doc) => {
    const openedSpans: Array<{ traceId: string; spanId: string }> = []
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    // Host mirrors NativeTracePage's suspendedForDetail return flow.
    function Host() {
      const [selectedIds] = useState(["trace-a", "trace-b", "trace-c"])
      const [baselineTraceId, setBaselineTraceId] = useState<string | null>(
        "trace-c"
      )
      const [detailOpen, setDetailOpen] = useState<{
        traceId: string
        spanId: string
      } | null>(null)

      return createElement(
        QueryClientProvider,
        { client: queryClient },
        detailOpen
          ? createElement(
              "div",
              { "data-testid": "mock-trace-detail" },
              createElement(
                "span",
                null,
                `Detail:${detailOpen.traceId}:${detailOpen.spanId}`
              ),
              createElement(
                "button",
                {
                  type: "button",
                  "data-testid": "close-trace-detail",
                  onClick: () => setDetailOpen(null),
                },
                "Back"
              )
            )
          : createElement(TraceArchitectureInsightsDialog, {
              spaceId: "space-1",
              traceIds: selectedIds,
              baselineTraceId,
              onBaselineChange: setBaselineTraceId,
              onOpenSourceSpan: (traceId: string, spanId: string) => {
                openedSpans.push({ traceId, spanId })
                setDetailOpen({ traceId, spanId })
              },
              onClose: () => {},
              loadTraceDetail: async (traceId: string) =>
                SCENARIO_DETAILS[traceId],
            })
      )
    }

    const root = createRoot(container)
    await act(async () => {
      root.render(createElement(Host))
    })
    await flushMicrotasks()

    // AC1: 4 calls to docs.search, 1 to crm.search, 3/3 coverage.
    const docsKey = dependencyKey("docs", "search")
    const crmKey = dependencyKey("crm", "search")
    assert.equal(
      doc.querySelector('[data-testid="insights-coverage"]')?.textContent,
      "Coverage: 3/3"
    )
    assert.equal(
      doc.querySelector(`[data-testid='insights-total-${docsKey}']`)
        ?.textContent,
      "4"
    )
    assert.equal(
      doc.querySelector(`[data-testid='insights-total-${crmKey}']`)
        ?.textContent,
      "1"
    )

    // AC2: distinguishes repeated call vs added service without inferring retries/success.
    const addedServiceItem = doc.querySelector(
      `[data-testid='insights-change-added_service-trace-b-${crmKey}']`
    )
    const repeatedCallItem = doc.querySelector(
      `[data-testid='insights-change-repeated_call-trace-a-${docsKey}']`
    )
    assert.ok(addedServiceItem, "should render added_service change row")
    assert.ok(repeatedCallItem, "should render repeated_call change row")
    assert.match(addedServiceItem.textContent ?? "", /Added service/)
    assert.match(repeatedCallItem.textContent ?? "", /Repeated call \(\+1\)/)
    const fullText = container.textContent ?? ""
    assert.equal(/retry|retries|task success/i.test(fullText), false)

    // AC3: changing baseline from C to B updates differences immediately.
    const baselineBButton = doc.querySelector<HTMLButtonElement>(
      '[data-testid="insights-baseline-option-trace-b"]'
    )!
    await act(async () => {
      baselineBButton.click()
    })
    assert.ok(
      doc.querySelector(
        `[data-testid='insights-change-missing_dependency-trace-a-${crmKey}']`
      ),
      "switching baseline to B should mark crm.search missing in trace-a"
    )
    assert.ok(
      doc.querySelector(
        `[data-testid='insights-change-missing_dependency-trace-c-${crmKey}']`
      ),
      "switching baseline to B should mark crm.search missing in trace-c"
    )

    // AC3: opening a source call and returning keeps selected traces & baseline intact.
    const spanBtn = doc.querySelector<HTMLButtonElement>(
      'button[title*="span-a-1"]'
    )!
    assert.ok(spanBtn, "should render clickable source span link for span-a-1")
    await act(async () => {
      spanBtn.click()
    })
    assert.deepEqual(openedSpans, [{ traceId: "trace-a", spanId: "span-a-1" }])
    assert.equal(
      doc.querySelector('[data-testid="mock-trace-detail"]')?.textContent,
      "Detail:trace-a:span-a-1Back"
    )

    // Close detail drawer -> Architecture Insights returns with baseline B & 3/3 selection intact!
    await act(async () => {
      doc
        .querySelector<HTMLButtonElement>('[data-testid="close-trace-detail"]')!
        .click()
    })
    await flushMicrotasks()
    assert.equal(
      doc.querySelector('[data-testid="insights-coverage"]')?.textContent,
      "Coverage: 3/3"
    )
    assert.equal(
      doc
        .querySelector('[data-testid="insights-baseline-option-trace-b"]')
        ?.getAttribute("aria-pressed"),
      "true"
    )

    await act(async () => {
      root.unmount()
    })
    queryClient.clear()
  })
})

test("DOM AC2: shows 2/3 coverage on partial load and pauses when baseline fails to load", async () => {
  await withDom(async (container, doc) => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    function Host() {
      const [baselineTraceId, setBaselineTraceId] = useState<string | null>(
        "trace-c"
      )
      return createElement(
        QueryClientProvider,
        { client: queryClient },
        createElement(TraceArchitectureInsightsDialog, {
          spaceId: "space-1",
          traceIds: ["trace-a", "trace-b", "trace-c"],
          baselineTraceId,
          onBaselineChange: setBaselineTraceId,
          onOpenSourceSpan: () => {},
          onClose: () => {},
          loadTraceDetail: async (traceId: string) => {
            if (traceId === "trace-c") throw new Error("trace not found")
            return SCENARIO_DETAILS[traceId]
          },
        })
      )
    }

    const root = createRoot(container)
    await act(async () => {
      root.render(createElement(Host))
    })
    await flushMicrotasks()

    // Coverage is 2/3 and comparison is paused because baseline trace-c failed to load.
    assert.equal(
      doc.querySelector('[data-testid="insights-coverage"]')?.textContent,
      "Coverage: 2/3"
    )
    const alert = doc.querySelector(
      '[data-testid="insights-missing-baseline-alert"]'
    )
    assert.ok(alert, "should pause comparison and ask for a new baseline")
    assert.match(alert.textContent ?? "", /Comparison paused/)
    assert.equal(
      doc.querySelector('[data-testid="insights-changes-list"]'),
      null
    )

    // Picking a new baseline (trace-b) resumes comparison immediately with 2/3 coverage banner.
    const pickB = doc.querySelector<HTMLButtonElement>(
      '[data-testid="insights-pick-baseline-trace-b"]'
    )!
    await act(async () => {
      pickB.click()
    })
    assert.equal(
      doc.querySelector('[data-testid="insights-missing-baseline-alert"]'),
      null
    )
    const crmKey = dependencyKey("crm", "search")
    assert.ok(
      doc.querySelector(
        `[data-testid='insights-change-missing_dependency-trace-a-${crmKey}']`
      ),
      "resuming with trace-b as baseline should compute differences across loaded traces"
    )
    assert.match(container.textContent ?? "", /Partial trace coverage \(2\/3\)/)

    await act(async () => {
      root.unmount()
    })
    queryClient.clear()
  })
})

test("DOM regression: colliding dotted (service, tool) tuples render two distinct rows and distinguishable labels", async () => {
  await withDom(async (container, doc) => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })
    const details: Record<string, NativeTraceDetailResponse> = {
      "trace-a": mkDetail("trace-a", [
        mkMcpSpan("trace-a", "span-a-1", "docs", "v2.search", 100),
      ]),
      "trace-b": mkDetail("trace-b", [
        mkMcpSpan("trace-b", "span-b-1", "docs.v2", "search", 100),
      ]),
      "trace-c": mkDetail("trace-c", [
        mkMcpSpan("trace-c", "span-c-1", "docs.v2", "search", 100),
      ]),
    }

    const root = createRoot(container)
    await act(async () => {
      root.render(
        createElement(
          QueryClientProvider,
          { client: queryClient },
          createElement(TraceArchitectureInsightsDialog, {
            spaceId: "space-1",
            traceIds: ["trace-a", "trace-b", "trace-c"],
            baselineTraceId: "trace-c",
            onBaselineChange: () => {},
            onOpenSourceSpan: () => {},
            onClose: () => {},
            loadTraceDetail: async (traceId: string) => details[traceId],
          })
        )
      )
    })
    await flushMicrotasks()

    const docsV2Key = dependencyKey("docs.v2", "search")
    const docsKey = dependencyKey("docs", "v2.search")

    const rowDocsV2 = doc.querySelector(
      `[data-testid='insights-path-row-${docsV2Key}']`
    )
    const rowDocs = doc.querySelector(
      `[data-testid='insights-path-row-${docsKey}']`
    )
    assert.ok(rowDocsV2, "should render row for (docs.v2, search)")
    assert.ok(rowDocs, "should render row for (docs, v2.search)")
    assert.match(rowDocsV2.textContent ?? "", /docs\.v2 \/ search/)
    assert.match(
      rowDocsV2.textContent ?? "",
      /Service: docs\.v2 · Tool: search/
    )
    assert.match(rowDocs.textContent ?? "", /docs \/ v2\.search/)
    assert.match(rowDocs.textContent ?? "", /Service: docs · Tool: v2\.search/)

    assert.ok(
      doc.querySelector(
        `[data-testid='insights-change-added_service-trace-a-${docsKey}']`
      ),
      "should render added_service change for trace-a"
    )
    assert.ok(
      doc.querySelector(
        `[data-testid='insights-change-missing_dependency-trace-a-${docsV2Key}']`
      ),
      "should render missing_dependency change for trace-a"
    )

    await act(async () => {
      root.unmount()
    })
    queryClient.clear()
  })
})

test("DOM regression: 1/3 coverage with only baseline loaded shows insufficient-peers alert instead of 'No dependency differences'", async () => {
  await withDom(async (container, doc) => {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    })

    const root = createRoot(container)
    await act(async () => {
      root.render(
        createElement(
          QueryClientProvider,
          { client: queryClient },
          createElement(TraceArchitectureInsightsDialog, {
            spaceId: "space-1",
            traceIds: ["trace-a", "trace-b", "trace-c"],
            baselineTraceId: "trace-c",
            onBaselineChange: () => {},
            onOpenSourceSpan: () => {},
            onClose: () => {},
            loadTraceDetail: async (traceId: string) => {
              if (traceId !== "trace-c") throw new Error("peer failed")
              return SCENARIO_DETAILS[traceId]
            },
          })
        )
      )
    })
    await flushMicrotasks()

    assert.equal(
      doc.querySelector('[data-testid="insights-coverage"]')?.textContent,
      "Coverage: 1/3"
    )
    const alert = doc.querySelector(
      '[data-testid="insights-insufficient-peers-alert"]'
    )
    assert.ok(alert, "should render insufficient-peers alert at 1/3 coverage")
    assert.match(alert.textContent ?? "", /Comparison unavailable/)
    assert.equal(
      /No dependency differences/i.test(container.textContent ?? ""),
      false
    )

    await act(async () => {
      root.unmount()
    })
    queryClient.clear()
  })
})

test("NativeTracePage keeps pairwise Compare action alongside Architecture Insights action", () => {
  const source = readFileSync(
    resolve(sourceRoot, "pages/traces-otel/NativeTracePage.tsx"),
    "utf8"
  )
  assert.match(source, /disabled=\{checkedIds\.length !== 2\}/)
  assert.match(source, /\/trace\/compare\?/)
  assert.match(
    source,
    /disabled=\{!isValidInsightsSelectionCount\(checkedIds\.length\)\}/
  )
  assert.match(source, /TraceArchitectureInsightsDialog/)
})
