import assert from "node:assert/strict"
import test from "node:test"
import { existsSync, readFileSync, statSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { JSDOM } from "jsdom"
import { createInstance, type TFunction } from "i18next"
import React, { act, createElement, useState } from "react"
import ts from "typescript"
import type { OTelSpan } from "../src/components/traces-otel/types.ts"
import {
  guideStorageKey,
  readGuideProgress,
  saveGuideProgress,
  type GuideProgress,
} from "../src/components/product-guide/state.ts"
import * as realAnalysis from "../src/components/traces/assistant/analysis.ts"

const require = createRequire(import.meta.url)

// Initialize React DOM client before restoring globals.
const bootstrapDOM = new JSDOM("", { url: "https://test.invalid" })
const bootstrapGlobals = {
  window: bootstrapDOM.window,
  document: bootstrapDOM.window.document,
}
const savedBootstrapGlobals = new Map<string, PropertyDescriptor | undefined>()
for (const [name, value] of Object.entries(bootstrapGlobals)) {
  savedBootstrapGlobals.set(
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
for (const [name, descriptor] of savedBootstrapGlobals) {
  if (descriptor) Object.defineProperty(globalThis, name, descriptor)
  else Reflect.deleteProperty(globalThis, name)
}
bootstrapDOM.window.close()

const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))
const enUS = JSON.parse(
  readFileSync(
    new URL("../src/i18n/locales/en-US.json", import.meta.url),
    "utf8"
  )
)

async function createTranslator(): Promise<TFunction> {
  const i18n = createInstance()
  await i18n.init({
    lng: "en-US",
    resources: { "en-US": { translation: enUS } },
    interpolation: { escapeValue: false },
  })
  return i18n.t.bind(i18n)
}

function resolveSourceFile(fromFile: string, specifier: string): string | null {
  const base = specifier.startsWith("@/")
    ? resolve(sourceRoot, specifier.slice(2))
    : specifier.startsWith(".")
      ? resolve(dirname(fromFile), specifier)
      : null
  if (!base) return null
  for (const candidate of [
    `${base}.ts`,
    `${base}.tsx`,
    base,
    resolve(base, "index.ts"),
    resolve(base, "index.tsx"),
  ]) {
    if (existsSync(candidate) && statSync(candidate).isFile()) return candidate
  }
  return null
}

function createModuleLoader(boundaries: Record<string, unknown>) {
  const cache = new Map<string, Record<string, unknown>>()
  function load(relPath: string): Record<string, unknown> {
    const absPath = resolve(sourceRoot, relPath)
    return loadAbs(absPath)
  }
  function loadAbs(absPath: string): Record<string, unknown> {
    if (cache.has(absPath)) return cache.get(absPath)!
    const exports: Record<string, unknown> = {}
    cache.set(absPath, exports)
    if (absPath.endsWith(".css")) return exports
    const code = ts.transpileModule(readFileSync(absPath, "utf8"), {
      fileName: absPath,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
      },
    }).outputText
    new Function("require", "exports", code)((specifier: string) => {
      if (specifier in boundaries) return boundaries[specifier]
      if (specifier.endsWith(".css")) return {}
      const resolved = resolveSourceFile(absPath, specifier)
      if (resolved) {
        const rel = resolved.slice(sourceRoot.length).replaceAll("\\", "/")
        if (`@/${rel}` in boundaries) return boundaries[`@/${rel}`]
        if (`@/${rel.replace(/\.(ts|tsx)$/, "")}` in boundaries)
          return boundaries[`@/${rel.replace(/\.(ts|tsx)$/, "")}`]
        return loadAbs(resolved)
      }
      return require(specifier)
    }, exports)
    return exports
  }
  return { load }
}

const TRACE_B_ID = "b".repeat(32)
const TRACE_A_ID = "a".repeat(32)
const FAILED_POLICY_SPAN_ID = "1111111111111112"
const RETRY_POLICY_SPAN_ID = "1111111111111113"
const TRACE_A_POLICY_SPAN_ID = "2222222222222222"
const SPACE_ID = "space-blank"
const USER_UUID = "user-1"
const DEMO_AGENT_UUID = "demo-agent-1"
const USER_AGENT_UUID = "user-agent-1"

function makeTraceBSpans(): OTelSpan[] {
  return [
    {
      trace_id: TRACE_B_ID,
      span_id: "1111111111111110",
      name: "retention_assistant",
      start_time_unix_nano: "1790000000000000000",
      end_time_unix_nano: "1790000003500000000",
      status: { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "invoke_agent",
      },
    },
    {
      trace_id: TRACE_B_ID,
      span_id: "1111111111111111",
      parent_span_id: "1111111111111110",
      name: "chat",
      start_time_unix_nano: "1790000000100000000",
      end_time_unix_nano: "1790000000800000000",
      status: { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "gpt-4o-mini",
        "gen_ai.usage.total_tokens": 420,
      },
    },
    {
      trace_id: TRACE_B_ID,
      span_id: FAILED_POLICY_SPAN_ID,
      parent_span_id: "1111111111111110",
      name: "retrieve_policy",
      start_time_unix_nano: "1790000000900000000",
      end_time_unix_nano: "1790000002400000000",
      status: {
        code: "STATUS_CODE_ERROR",
        message: "504 Gateway Timeout: policy index exceeded deadline",
      },
      attributes: {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "mcp__storage_policy__retrieve_policy",
        "gen_ai.tool.call.arguments": '{"tenant":"orion"}',
        "gen_ai.tool.call.result": '{"error":"504 Gateway Timeout"}',
      },
    },
    {
      trace_id: TRACE_B_ID,
      span_id: RETRY_POLICY_SPAN_ID,
      parent_span_id: "1111111111111110",
      name: "retrieve_policy",
      start_time_unix_nano: "1790000002500000000",
      end_time_unix_nano: "1790000003100000000",
      status: { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "mcp__storage_policy__retrieve_policy",
        "gen_ai.tool.call.arguments": '{"tenant":"orion"}',
        "gen_ai.tool.call.result": '{"policy":"90d retention"}',
      },
    },
  ]
}

function makeTraceASpans(failPolicy = false): OTelSpan[] {
  return [
    {
      trace_id: TRACE_A_ID,
      span_id: "2222222222222220",
      name: "retention_assistant",
      start_time_unix_nano: "1790000010000000000",
      end_time_unix_nano: "1790000011200000000",
      status: { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "invoke_agent",
      },
    },
    {
      trace_id: TRACE_A_ID,
      span_id: "2222222222222221",
      parent_span_id: "2222222222222220",
      name: "chat",
      start_time_unix_nano: "1790000010100000000",
      end_time_unix_nano: "1790000010500000000",
      status: { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "gpt-4o-mini",
        "gen_ai.usage.total_tokens": 310,
      },
    },
    {
      trace_id: TRACE_A_ID,
      span_id: TRACE_A_POLICY_SPAN_ID,
      parent_span_id: "2222222222222220",
      name: "retrieve_policy",
      start_time_unix_nano: "1790000010600000000",
      end_time_unix_nano: "1790000011000000000",
      status: failPolicy
        ? { code: "STATUS_CODE_ERROR", message: "503 Service Unavailable" }
        : { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "mcp__storage_policy__retrieve_policy",
        "gen_ai.tool.call.arguments": '{"tenant":"orion"}',
        "gen_ai.tool.call.result": failPolicy
          ? '{"error":"503 Service Unavailable"}'
          : '{"policy":"90d retention"}',
      },
    },
  ]
}

async function flushUi(ticks = 6) {
  for (let i = 0; i < ticks; i++) {
    await act(async () => {
      await new Promise<void>((resolve) => {
        setTimeout(resolve, 15)
      })
    })
  }
}

async function withDomHarness(
  options: {
    initialPath: string
    initialProgress: GuideProgress | null
    agents: Array<{
      uuid: string
      agent_product: string
      name: string
      is_demo?: boolean
      metadata?: Record<string, unknown>
    }>
    currentAgentUuid: string
    traceBSpans?: OTelSpan[]
    traceASpans?: OTelSpan[]
  },
  run: (ctx: {
    document: Document
    navigations: string[]
    modelInferenceCalls: unknown[]
    setTraceId: (traceId: string) => void
    setTraceASpans: (spans: OTelSpan[]) => void
    storageKey: string
  }) => Promise<void>
) {
  const t = await createTranslator()
  const dom = new JSDOM(
    "<!doctype html><html><body><div id='root'></div></body></html>",
    {
      url: `https://test.invalid${options.initialPath}`,
    }
  )
  const storage = new Map<string, string>()
  const localStorageMock = {
    get length() {
      return storage.size
    },
    key: (index: number) => Array.from(storage.keys())[index] ?? null,
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
    removeItem: (key: string) => storage.delete(key),
    clear: () => storage.clear(),
  }
  const globals: Record<string, unknown> = {
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    DOMRect: class DOMRect {
      x: number
      y: number
      width: number
      height: number
      top: number
      left: number
      right: number
      bottom: number
      constructor(x = 0, y = 0, width = 0, height = 0) {
        this.x = x
        this.y = y
        this.width = width
        this.height = height
        this.top = y
        this.left = x
        this.right = x + width
        this.bottom = y + height
      }
    },
    MutationObserver: dom.window.MutationObserver,
    ResizeObserver: class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
    getComputedStyle: () => ({
      visibility: "visible",
      overflowX: "visible",
      overflowY: "visible",
      position: "static",
    }),
    requestAnimationFrame: (cb: FrameRequestCallback) =>
      setTimeout(() => cb(Date.now()), 0),
    cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) =>
      clearTimeout(id),
    localStorage: localStorageMock,
    innerWidth: 1280,
    innerHeight: 800,
    IS_REACT_ACT_ENVIRONMENT: true,
  }
  const prevGlobals = new Map<string, PropertyDescriptor | undefined>()
  for (const [key, value] of Object.entries(globals)) {
    prevGlobals.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, {
      configurable: true,
      writable: true,
      value,
    })
  }
  Object.defineProperty(
    dom.window.HTMLElement.prototype,
    "getBoundingClientRect",
    {
      configurable: true,
      value() {
        if (this.hasAttribute("hidden") || this.classList.contains("hidden")) {
          return new (globalThis.DOMRect as typeof DOMRect)(0, 0, 0, 0)
        }
        return new (globalThis.DOMRect as typeof DOMRect)(10, 10, 240, 48)
      },
    }
  )
  Object.defineProperty(dom.window.HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value() {},
  })

  const storageKey = guideStorageKey(
    USER_UUID,
    SPACE_ID,
    options.currentAgentUuid
  )
  if (options.initialProgress) {
    saveGuideProgress(storageKey, options.initialProgress)
  }

  const navigations: string[] = []
  const modelInferenceCalls: unknown[] = []
  let currentUrl = options.initialPath
  let updateLocation: ((next: string) => void) | null = null
  let setExternalTraceId: ((id: string) => void) | null = null
  let setExternalTraceASpans: ((spans: OTelSpan[]) => void) | null = null

  const currentAgent =
    options.agents.find((a) => a.uuid === options.currentAgentUuid) ?? null

  let analyzeQueue = Promise.resolve()
  const runAnalyze = (
    rows: Parameters<typeof realAnalysis.analyze>[0],
    signal: AbortSignal
  ) => {
    const task = analyzeQueue.then(async () => {
      if (signal.aborted) throw new DOMException("Aborted", "AbortError")
      // @antv/ava/browser uses an iframe sandbox when globalThis.document is
      // present, which hangs in jsdom. Hide only document while keeping window
      // intact for React.
      const savedDocument = Object.getOwnPropertyDescriptor(
        globalThis,
        "document"
      )
      Reflect.deleteProperty(globalThis, "document")
      try {
        return await realAnalysis.analyze(rows, signal)
      } finally {
        if (savedDocument)
          Object.defineProperty(globalThis, "document", savedDocument)
      }
    })
    analyzeQueue = task.then(
      () => {},
      () => {}
    )
    return task
  }

  const { load } = createModuleLoader({
    react: React,
    "react/jsx-runtime": require("react/jsx-runtime"),
    "react-dom": require("react-dom"),
    "react-i18next": {
      useTranslation: () => ({ t, i18n: { language: "en-US" } }),
    },
    "react-router-dom": {
      Link: ({ to, children, ...rest }: Record<string, unknown>) =>
        createElement(
          "a",
          { href: String(to), ...rest },
          children as React.ReactNode
        ),
      useLocation: () => {
        const parsed = new URL(currentUrl, "https://test.invalid")
        return { pathname: parsed.pathname, search: parsed.search }
      },
      useNavigate: () => (to: string) => {
        navigations.push(to)
        currentUrl = to
        updateLocation?.(to)
        const traceParam = new URL(to, "https://test.invalid").searchParams.get(
          "traceId"
        )
        if (traceParam) setExternalTraceId?.(traceParam)
      },
    },
    "@tanstack/react-query": {
      useQueryClient: () => ({
        invalidateQueries: async () => {},
      }),
      useQuery: () => ({
        data: { items: [] },
        isSuccess: true,
        isError: false,
        refetch: async () => {},
      }),
    },
    sonner: { toast: { error: () => {} } },
    "@/hooks/use-mobile": { useIsMobile: () => false },
    "@/contexts/UserContext": {
      useUser: () => ({
        user: { user_uuid: USER_UUID, product_guide_pending: false },
        dismissProductGuideOffer: async () => {},
      }),
    },
    "@/contexts/SpaceContext": {
      useSpace: () => ({
        currentSpace: {
          id: SPACE_ID,
          role: 1,
          permissions: [
            "agent.manage",
            "agent.ingest_token.mint",
            "diagnosis.execute",
            "telemetry.trace.read",
            "telemetry.trace.read_sensitive",
            "model_connection.read",
          ],
        },
      }),
    },
    "@/contexts/AgentContext": {
      useAgent: () => ({
        agents: options.agents,
        currentAgent,
        refreshAgents: async () => options.agents,
      }),
    },
    "@/contexts/TimeFilterContext": {
      useTimeFilter: () => ({ setTimeRange: () => {} }),
    },
    "@/agents/lib/dashboardQueryAdapter": { clearResultCache: () => {} },
    "@/agents/lib/agent-display": {
      isOnboardingDemoAgent: (
        agent: { is_demo?: boolean } | null | undefined
      ) => Boolean(agent?.is_demo),
    },
    "@/features/model-connections/api": {
      listModelConnections: async () => ({ items: [] }),
    },
    "@/features/model-connections/navigation": {
      modelConnectionsPath: (spaceId: string) =>
        `/settings/model-connections?spaceId=${spaceId}`,
    },
    "@/components/ui/button": {
      Button: ({
        size: _size,
        variant: _variant,
        ...props
      }: Record<string, unknown>) => {
        void _size
        void _variant
        return createElement("button", { type: "button", ...props })
      },
    },
    "@/components/ui/sheet": {
      Sheet: ({ children }: { children: React.ReactNode }) =>
        createElement("div", null, children),
      SheetContent: ({ children }: { children: React.ReactNode }) =>
        createElement("div", null, children),
      SheetTitle: ({ children }: { children: React.ReactNode }) =>
        createElement("div", null, children),
    },
    "@/components/traces-otel/shared/TraceBadge": {
      ModelBadge: ({ model }: { model: string }) =>
        createElement("span", null, model),
    },
    "@/components/traces/assistant/analysis": {
      ...realAnalysis,
      analyze: runAnalyze,
    },
    "@/components/traces/assistant/answers": {
      askModel: async (...args: unknown[]) => {
        modelInferenceCalls.push(args)
        throw new Error(
          "Model inference must not be called in local AVA exercise"
        )
      },
    },
    "@/components/traces/assistant/execution": {
      createConversation: () => ({
        key: "conv-local",
        start: () => undefined,
      }),
    },
    "@/components/traces/assistant/runs": {
      recordQuestion: () => ({
        analyzed: () => {},
        finish: () => undefined,
      }),
      useQuestionRuns: () => ({ add: () => {} }),
    },
    "@/components/traces/assistant/AssistantPlot": {
      AssistantPlot: () => null,
    },
    "@/components/traces/assistant/ExecutionLink": {
      ExecutionLink: () => null,
    },
    "@/components/traces/assistant/observability/ExecutionHistory": {
      ExecutionHistory: () => null,
    },
    "@/components/traces/assistant/observability/panel": {
      ExecutionPanel: React.createContext(null),
      useExecutionPanel: () => null,
      usePanelState: () => ({ inspection: null, close: () => {} }),
    },
    "@/components/product-guide/DemoConsentDialog": {
      DemoConsentDialog: () => null,
    },
  })

  const { ProductGuideProvider } = load(
    "components/product-guide/ProductGuide.tsx"
  ) as {
    ProductGuideProvider: React.ComponentType<{ children: React.ReactNode }>
  }
  const { TraceAssistant, TraceAssistantButton } = load(
    "components/traces/assistant/TraceAssistant.tsx"
  ) as {
    TraceAssistant: React.ComponentType<Record<string, unknown>>
    TraceAssistantButton: React.ComponentType<{
      open: boolean
      onClick: () => void
    }>
  }

  function HarnessApp() {
    const [, setUrlTick] = useState(0)
    const [activeTraceId, setActiveTraceId] = useState(TRACE_B_ID)
    const [traceASpans, setTraceASpans] = useState<OTelSpan[]>(
      () => options.traceASpans ?? makeTraceASpans(false)
    )
    const [assistantOpen, setAssistantOpen] = useState(false)
    const [selectedSpanId, setSelectedSpanId] = useState("")
    updateLocation = () => setUrlTick((n) => n + 1)
    setExternalTraceId = (nextTraceId: string) => {
      setActiveTraceId(nextTraceId)
      setSelectedSpanId("")
      setAssistantOpen(false)
    }
    setExternalTraceASpans = (spans: OTelSpan[]) => {
      setTraceASpans(spans)
    }
    const spans =
      activeTraceId === TRACE_A_ID
        ? traceASpans
        : (options.traceBSpans ?? makeTraceBSpans())
    const selectedSpan = spans.find((s) => s.span_id === selectedSpanId)

    return createElement(
      QueryClientProvider,
      { client: new QueryClient() },
      createElement(
        ProductGuideProvider,
        null,
        createElement(
          "div",
          {
            "data-testid": "native-trace-detail",
            "data-guide-state": "ready",
            "data-guide-trace": activeTraceId,
            "data-guide-selected": selectedSpanId,
            "data-guide-content-mode": "enhanced",
          },
          createElement(TraceAssistantButton, {
            open: assistantOpen,
            onClick: () => setAssistantOpen((open) => !open),
          }),
          assistantOpen
            ? createElement(TraceAssistant, {
                key: `${SPACE_ID}:${activeTraceId}:${spans.length}`,
                source: "nativeSpans",
                snapshotKey: `${activeTraceId}:${spans
                  .map((s) => `${s.span_id}:${s.status?.code ?? ""}`)
                  .join("|")}`,
                items: spans,
                spaceId: SPACE_ID,
                onClose: () => setAssistantOpen(false),
                onInspect: (spanId: string) => {
                  setSelectedSpanId(spanId)
                  setAssistantOpen(false)
                },
              })
            : createElement(
                "div",
                { "data-product-guide": "span-details" },
                selectedSpan
                  ? createElement(
                      "div",
                      { "data-product-guide": "mcp-span" },
                      createElement("span", null, selectedSpan.name),
                      createElement(
                        "span",
                        null,
                        selectedSpan.status?.message ?? ""
                      ),
                      createElement(
                        "span",
                        null,
                        String(
                          selectedSpan.attributes?.[
                            "gen_ai.tool.call.result"
                          ] ?? ""
                        )
                      )
                    )
                  : createElement("div", {
                      "data-product-guide": "mcp-summary",
                    })
              )
        )
      )
    )
  }

  const container = dom.window.document.getElementById("root")!
  const root = createRoot(container)
  try {
    await act(async () => {
      root.render(createElement(HarnessApp))
    })
    await act(async () => {
      dom.window.dispatchEvent(new dom.window.Event("resize"))
    })
    await flushUi()
    await run({
      document: dom.window.document,
      navigations,
      modelInferenceCalls,
      setTraceId: (id) => {
        act(() => {
          setExternalTraceId?.(id)
        })
      },
      setTraceASpans: (spans) => {
        act(() => {
          setExternalTraceASpans?.(spans)
        })
      },
      storageKey,
    })
  } finally {
    await analyzeQueue
    await act(async () => {
      root.unmount()
    })
    await analyzeQueue
    await flushUi(3)
    for (const [key, descriptor] of prevGlobals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor)
      else Reflect.deleteProperty(globalThis, key)
    }
    dom.window.close()
  }
}

async function askInAva(document: Document, question: string) {
  const panel = document.querySelector<HTMLElement>(
    '[data-testid="trace-assistant"]'
  )
  assert.ok(panel, "AVA panel should be rendered")
  const prevTurns = Number(panel.dataset.guideTurns ?? "0")
  const textarea = panel.querySelector<HTMLTextAreaElement>("textarea")
  assert.ok(textarea, "AVA textarea should be rendered")
  const setter = Object.getOwnPropertyDescriptor(
    textarea.ownerDocument.defaultView!.HTMLTextAreaElement.prototype,
    "value"
  )?.set
  await act(async () => {
    setter?.call(textarea, question)
    textarea.dispatchEvent(
      new textarea.ownerDocument.defaultView!.Event("input", { bubbles: true })
    )
  })
  await flushUi(2)
  const sendButton = panel.querySelector<HTMLButtonElement>(
    `button[aria-label="${enUS.traceAssistant.send}"]`
  )
  assert.ok(
    sendButton && !sendButton.disabled,
    "AVA send button should be enabled"
  )
  await act(async () => {
    sendButton.click()
  })
  const deadline = Date.now() + 3000
  while (Date.now() < deadline) {
    await flushUi(2)
    const currentPanel = document.querySelector<HTMLElement>(
      '[data-testid="trace-assistant"]'
    )
    const currentTurns = Number(currentPanel?.dataset.guideTurns ?? "0")
    if (currentTurns > prevTurns) break
    const alert = currentPanel?.querySelector('[role="alert"]')
    if (alert) {
      throw new Error(`AVA showed alert: ${alert.textContent}`)
    }
  }
  const finalPanel = document.querySelector<HTMLElement>(
    '[data-testid="trace-assistant"]'
  )
  assert.ok(
    Number(finalPanel?.dataset.guideTurns ?? "0") > prevTurns,
    `AVA did not answer (turns=${finalPanel?.dataset.guideTurns}, text=${finalPanel?.textContent})`
  )
  await flushUi(4)
}

test("demo trace B cites only the first failed retrieve_policy call (504), trace A stays isolated, fixture changes update the answer, and zero model inference requests occur", async () => {
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=langfuse&agent_uuid=${DEMO_AGENT_UUID}&range=24h`,
      initialProgress: {
        step: "traces",
        status: "active",
        demo: {
          traceId: TRACE_B_ID,
          comparisonTraceId: TRACE_A_ID,
          ruleUuid: "rule-tool-success",
        },
      },
      agents: [
        {
          uuid: DEMO_AGENT_UUID,
          agent_product: "langfuse",
          name: "Example Agent",
          is_demo: true,
        },
      ],
      currentAgentUuid: DEMO_AGENT_UUID,
    },
    async ({
      document,
      navigations,
      modelInferenceCalls,
      setTraceASpans,
      storageKey,
    }) => {
      // 1. Opening trace B enters the skippable AVA exercise before revealing the timeout.
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseOpen")
      const card = () => document.querySelector(".product-guide-card")
      assert.ok(
        card()?.textContent?.includes(enUS.productGuide.steps.avaExerciseOpen)
      )

      // 2. Open AVA on trace B -> advances to avaExerciseAskB.
      const openAva = document.querySelector<HTMLButtonElement>(
        '[data-testid="trace-assistant-open"]'
      )
      assert.ok(openAva)
      await act(async () => {
        openAva.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseAskB")

      // 3. Ask "Which tools failed?" locally in trace B.
      await askInAva(document, "Which tools failed?")

      // Acceptance criterion 1 & 2: zero model inference requests; cites ONLY first failed retrieve_policy, excluding retry.
      assert.equal(modelInferenceCalls.length, 0)
      const citationsB = Array.from(
        document.querySelectorAll<HTMLButtonElement>(
          '[data-testid="trace-evidence"]'
        )
      )
      assert.equal(citationsB.length, 1)
      assert.equal(citationsB[0].dataset.guideSpan, FAILED_POLICY_SPAN_ID)
      assert.notEqual(citationsB[0].dataset.guideSpan, RETRY_POLICY_SPAN_ID)
      assert.match(citationsB[0].textContent ?? "", /retrieve_policy/)
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseInspectB")
      assert.equal(
        readGuideProgress(storageKey)?.demo?.avaExerciseSpanId,
        FAILED_POLICY_SPAN_ID
      )

      // 4. Open the cited original call from AVA -> shows 504 Gateway Timeout and advances to avaExerciseSwitchA.
      await act(async () => {
        citationsB[0].click()
      })
      await flushUi()
      const mcpSpan = document.querySelector('[data-product-guide="mcp-span"]')
      assert.ok(mcpSpan)
      assert.match(mcpSpan.textContent ?? "", /retrieve_policy/)
      assert.match(mcpSpan.textContent ?? "", /504 Gateway Timeout/)
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseSwitchA")

      // 5. Switch to trace A via the guide action.
      const switchButton = Array.from(
        card()?.querySelectorAll<HTMLButtonElement>("button") ?? []
      ).find((btn) =>
        btn.textContent?.includes(enUS.productGuide.actions.switchToTraceA)
      )
      assert.ok(switchButton)
      await act(async () => {
        switchButton.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseAskA")
      assert.ok(
        navigations.some((url) => url.includes(`traceId=${TRACE_A_ID}`))
      )

      // 6. Open AVA on trace A: zero failure references or results from B remain.
      const openAvaA = document.querySelector<HTMLButtonElement>(
        '[data-testid="trace-assistant-open"]'
      )
      assert.ok(openAvaA)
      await act(async () => {
        openAvaA.click()
      })
      await flushUi()
      assert.equal(
        document.querySelectorAll('[data-testid="trace-evidence"]').length,
        0
      )
      assert.equal(
        document.querySelector('[data-testid="trace-assistant"] [role="log"]')
          ?.textContent ?? "",
        ""
      )

      // 7. Ask "Which tools failed?" independently on trace A -> 0 failed, 0 citations, zero inference requests.
      await askInAva(document, "Which tools failed?")
      assert.equal(modelInferenceCalls.length, 0)
      assert.equal(
        document.querySelectorAll('[data-testid="trace-evidence"]').length,
        0
      )
      const logA =
        document.querySelector('[data-testid="trace-assistant"] [role="log"]')
          ?.textContent ?? ""
      assert.match(logA, /0 failed/)
      assert.doesNotMatch(logA, /504 Gateway Timeout/)
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseDone")

      // 8. Completion offers a route to the user's project (/access in a blank space).
      const projectBtn = Array.from(
        card()?.querySelectorAll<HTMLButtonElement>("button") ?? []
      ).find((btn) =>
        btn.textContent?.includes(enUS.productGuide.actions.connectYourProject)
      )
      assert.ok(
        projectBtn,
        "Completion should offer a route to connect the user's project"
      )

      // 9. Changing the fixture of trace A changes AVA's local answer (no hardcoded results).
      setTraceASpans(makeTraceASpans(true))
      await flushUi()
      await askInAva(document, "Which tools failed?")
      assert.equal(modelInferenceCalls.length, 0)
      const mutatedCitations = Array.from(
        document.querySelectorAll<HTMLButtonElement>(
          '[data-testid="trace-evidence"]'
        )
      )
      assert.equal(mutatedCitations.length, 1)
      assert.equal(
        mutatedCitations[0].dataset.guideSpan,
        TRACE_A_POLICY_SPAN_ID
      )

      // 10. Clicking the project route completes the guide and navigates to /access.
      await act(async () => {
        projectBtn.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.status, "completed")
      assert.ok(
        navigations.some((url) => url === `/access?spaceId=${SPACE_ID}`)
      )
    }
  )
})

test("skipping the exercise returns to the original guide from trace B and from trace A", async () => {
  // Skip from trace B (avaExerciseOpen) -> returns directly to enhanced.
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=langfuse&agent_uuid=${DEMO_AGENT_UUID}&range=24h`,
      initialProgress: {
        step: "avaExerciseOpen",
        status: "active",
        demo: {
          traceId: TRACE_B_ID,
          comparisonTraceId: TRACE_A_ID,
          ruleUuid: "rule-tool-success",
        },
      },
      agents: [
        {
          uuid: DEMO_AGENT_UUID,
          agent_product: "langfuse",
          name: "Example Agent",
          is_demo: true,
        },
      ],
      currentAgentUuid: DEMO_AGENT_UUID,
    },
    async ({ document, storageKey }) => {
      const skipBtn = Array.from(
        document.querySelectorAll<HTMLButtonElement>(
          ".product-guide-card button"
        )
      ).find((btn) =>
        btn.textContent?.includes(enUS.productGuide.actions.skipExercise)
      )
      assert.ok(skipBtn)
      await act(async () => {
        skipBtn.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.step, "enhanced")
      assert.ok(
        document
          .querySelector(".product-guide-card")
          ?.textContent?.includes(enUS.productGuide.steps.enhanced)
      )
    }
  )

  // Skip from trace A (avaExerciseAskA) -> navigates back to trace B at enhanced.
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=langfuse&agent_uuid=${DEMO_AGENT_UUID}&range=24h&traceId=${TRACE_A_ID}`,
      initialProgress: {
        step: "avaExerciseAskA",
        status: "active",
        demo: {
          traceId: TRACE_B_ID,
          comparisonTraceId: TRACE_A_ID,
          ruleUuid: "rule-tool-success",
        },
      },
      agents: [
        {
          uuid: DEMO_AGENT_UUID,
          agent_product: "langfuse",
          name: "Example Agent",
          is_demo: true,
        },
      ],
      currentAgentUuid: DEMO_AGENT_UUID,
    },
    async ({ document, navigations, setTraceId, storageKey }) => {
      setTraceId(TRACE_A_ID)
      await flushUi()
      const skipBtn = Array.from(
        document.querySelectorAll<HTMLButtonElement>(
          ".product-guide-card button"
        )
      ).find((btn) =>
        btn.textContent?.includes(enUS.productGuide.actions.skipExercise)
      )
      assert.ok(skipBtn)
      await act(async () => {
        skipBtn.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.step, "enhanced")
      assert.ok(
        navigations.some((url) => url.includes(`traceId=${TRACE_B_ID}`))
      )
    }
  )
})

test("completion routes directly to an existing user project when present and ordinary projects never auto-launch the exercise", async () => {
  // Completion with an existing non-demo agent routes to that user project.
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=langfuse&agent_uuid=${DEMO_AGENT_UUID}&range=24h&traceId=${TRACE_A_ID}`,
      initialProgress: {
        step: "avaExerciseDone",
        status: "active",
        demo: {
          traceId: TRACE_B_ID,
          comparisonTraceId: TRACE_A_ID,
          ruleUuid: "rule-tool-success",
          avaExerciseSpanId: FAILED_POLICY_SPAN_ID,
        },
      },
      agents: [
        {
          uuid: DEMO_AGENT_UUID,
          agent_product: "langfuse",
          name: "Example Agent",
          is_demo: true,
        },
        {
          uuid: USER_AGENT_UUID,
          agent_product: "claudecode",
          name: "My Real Project",
          is_demo: false,
        },
      ],
      currentAgentUuid: DEMO_AGENT_UUID,
    },
    async ({ document, navigations, setTraceId, storageKey }) => {
      setTraceId(TRACE_A_ID)
      await flushUi()
      const openProjectBtn = Array.from(
        document.querySelectorAll<HTMLButtonElement>(
          ".product-guide-card button"
        )
      ).find((btn) =>
        btn.textContent?.includes(enUS.productGuide.actions.openYourProject)
      )
      assert.ok(openProjectBtn)
      await act(async () => {
        openProjectBtn.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.status, "completed")
      assert.ok(
        navigations.some(
          (url) =>
            url.startsWith("/trace?") &&
            url.includes(`agent_uuid=${USER_AGENT_UUID}`) &&
            url.includes("agent=claudecode")
        )
      )
    }
  )

  // Ordinary (non-demo) project at step "traces" goes straight to "check", never launching the AVA exercise.
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=claudecode&agent_uuid=${USER_AGENT_UUID}&range=24h`,
      initialProgress: {
        step: "traces",
        status: "active",
      },
      agents: [
        {
          uuid: USER_AGENT_UUID,
          agent_product: "claudecode",
          name: "My Real Project",
          is_demo: false,
        },
      ],
      currentAgentUuid: USER_AGENT_UUID,
    },
    async ({ storageKey }) => {
      assert.equal(readGuideProgress(storageKey)?.step, "check")
    }
  )
})

test("changing trace B's failed call derives guidance from cited evidence or falls back to neutral wording without claiming 504", async () => {
  const ALT_SPAN_ID = "1111111111111199"
  const makeCustomTraceBSpans = (
    toolName: string,
    errorMessage: string
  ): OTelSpan[] => [
    {
      trace_id: TRACE_B_ID,
      span_id: "1111111111111110",
      name: "retention_assistant",
      start_time_unix_nano: "1790000000000000000",
      end_time_unix_nano: "1790000003500000000",
      status: { code: "STATUS_CODE_OK", message: "" },
      attributes: {
        "gen_ai.operation.name": "invoke_agent",
      },
    },
    {
      trace_id: TRACE_B_ID,
      span_id: ALT_SPAN_ID,
      parent_span_id: "1111111111111110",
      name: toolName,
      start_time_unix_nano: "1790000000900000000",
      end_time_unix_nano: "1790000002400000000",
      status: {
        code: "STATUS_CODE_ERROR",
        message: errorMessage,
      },
      attributes: {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": `mcp__knowledge__${toolName}`,
        "gen_ai.tool.call.arguments": '{"query":"retention"}',
        "gen_ai.tool.call.result": JSON.stringify({ error: errorMessage }),
      },
    },
  ]

  // 1. Trace B cites knowledge_search returning 503 Service Unavailable -> guide reports knowledge_search and 503, never 504 or retrieve_policy.
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=langfuse&agent_uuid=${DEMO_AGENT_UUID}&range=24h`,
      initialProgress: {
        step: "traces",
        status: "active",
        demo: {
          traceId: TRACE_B_ID,
          comparisonTraceId: TRACE_A_ID,
          ruleUuid: "rule-tool-success",
        },
      },
      agents: [
        {
          uuid: DEMO_AGENT_UUID,
          agent_product: "langfuse",
          name: "Example Agent",
          is_demo: true,
        },
      ],
      currentAgentUuid: DEMO_AGENT_UUID,
      traceBSpans: makeCustomTraceBSpans(
        "knowledge_search",
        "503 Service Unavailable"
      ),
      traceASpans: makeTraceASpans(true),
    },
    async ({ document, modelInferenceCalls, storageKey }) => {
      const card = () => document.querySelector(".product-guide-card")
      const openAva = document.querySelector<HTMLButtonElement>(
        '[data-testid="trace-assistant-open"]'
      )
      assert.ok(openAva)
      await act(async () => {
        openAva.click()
      })
      await flushUi()

      await askInAva(document, "Which tools failed?")
      assert.equal(modelInferenceCalls.length, 0)
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseInspectB")
      const inspectText = card()?.textContent ?? ""
      assert.match(inspectText, /knowledge_search/)
      assert.doesNotMatch(inspectText, /retrieve_policy/)
      assert.doesNotMatch(inspectText, /504/)

      const citation = document.querySelector<HTMLButtonElement>(
        `[data-testid="trace-evidence"][data-guide-span="${ALT_SPAN_ID}"]`
      )
      assert.ok(citation)
      await act(async () => {
        citation.click()
      })
      await flushUi()

      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseSwitchA")
      const switchText = card()?.textContent ?? ""
      assert.match(switchText, /503 Service Unavailable/)
      assert.doesNotMatch(switchText, /504/)
      assert.doesNotMatch(switchText, /Gateway Timeout/)

      // Switch to trace A (also modified to fail) and confirm local AVA reports trace A's failure independently.
      const switchButton = Array.from(
        card()?.querySelectorAll<HTMLButtonElement>("button") ?? []
      ).find((btn) =>
        btn.textContent?.includes(enUS.productGuide.actions.switchToTraceA)
      )
      assert.ok(switchButton)
      await act(async () => {
        switchButton.click()
      })
      await flushUi()
      const openAvaA = document.querySelector<HTMLButtonElement>(
        '[data-testid="trace-assistant-open"]'
      )
      assert.ok(openAvaA)
      await act(async () => {
        openAvaA.click()
      })
      await flushUi()
      await askInAva(document, "Which tools failed?")
      assert.equal(modelInferenceCalls.length, 0)
      const traceACitations = Array.from(
        document.querySelectorAll<HTMLButtonElement>(
          '[data-testid="trace-evidence"]'
        )
      )
      assert.equal(traceACitations.length, 1)
      assert.equal(traceACitations[0].dataset.guideSpan, TRACE_A_POLICY_SPAN_ID)
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseDone")
      const doneText = card()?.textContent ?? ""
      assert.doesNotMatch(doneText, /504/)
      assert.doesNotMatch(doneText, /retrieve_policy/)
    }
  )

  // 2. Trace B fails with a non-HTTP error -> guide uses neutral wording and never claims 504.
  await withDomHarness(
    {
      initialPath: `/trace?spaceId=${SPACE_ID}&agent=langfuse&agent_uuid=${DEMO_AGENT_UUID}&range=24h`,
      initialProgress: {
        step: "traces",
        status: "active",
        demo: {
          traceId: TRACE_B_ID,
          comparisonTraceId: TRACE_A_ID,
          ruleUuid: "rule-tool-success",
        },
      },
      agents: [
        {
          uuid: DEMO_AGENT_UUID,
          agent_product: "langfuse",
          name: "Example Agent",
          is_demo: true,
        },
      ],
      currentAgentUuid: DEMO_AGENT_UUID,
      traceBSpans: makeCustomTraceBSpans(
        "knowledge_search",
        "upstream connection reset"
      ),
    },
    async ({ document, storageKey }) => {
      const card = () => document.querySelector(".product-guide-card")
      const openAva = document.querySelector<HTMLButtonElement>(
        '[data-testid="trace-assistant-open"]'
      )
      assert.ok(openAva)
      await act(async () => {
        openAva.click()
      })
      await flushUi()
      await askInAva(document, "Which tools failed?")
      const citation = document.querySelector<HTMLButtonElement>(
        `[data-testid="trace-evidence"][data-guide-span="${ALT_SPAN_ID}"]`
      )
      assert.ok(citation)
      await act(async () => {
        citation.click()
      })
      await flushUi()
      assert.equal(readGuideProgress(storageKey)?.step, "avaExerciseSwitchA")
      const switchText = card()?.textContent ?? ""
      assert.match(switchText, /Review the error in the original span/)
      assert.doesNotMatch(switchText, /504/)
      assert.doesNotMatch(switchText, /Gateway Timeout/)
    }
  )
})
