import assert from "node:assert/strict"
import { createRequire } from "node:module"
import test from "node:test"
import { JSDOM } from "jsdom"
import { act, createElement, type ComponentType, type ReactNode } from "react"
import { nativeUiHarness } from "./nativeUiHarness.ts"
import type {
  SkillCallRef,
  SkillObservabilityResult,
  SkillStat,
} from "../src/labs/skill/types.ts"

const require = createRequire(import.meta.url)

function makeSkill(
  name: string,
  overrides: Partial<SkillStat> = {}
): SkillStat {
  return {
    name,
    derived: false,
    calls: 0,
    errors: 0,
    failedReads: 0,
    errorRate: null,
    totalMs: null,
    p50Ms: null,
    p95Ms: null,
    lastSeen: null,
    sourceAgents: ["Codex"],
    provenance: { inferred: 0, reported: 0 },
    ...overrides,
  }
}

function acceptanceDataset(): SkillObservabilityResult {
  // A: 2 failed reads, 0 calls
  const skillA = makeSkill("skill-a", {
    derived: true,
    calls: 0,
    errors: 0,
    failedReads: 2,
    errorRate: null,
    provenance: { inferred: 0, reported: 0 },
  })
  // B: 1 invocation error in 4 calls
  const skillB = makeSkill("skill-b", {
    derived: false,
    calls: 4,
    errors: 1,
    failedReads: 0,
    errorRate: 0.25,
    reportedStatusCalls: 4,
    unknownStatusCalls: 0,
    p50Ms: 120,
    p95Ms: 240,
    lastSeen: "2026-10-27T02:00:00Z",
    provenance: { inferred: 0, reported: 4 },
  })
  // C: 1 failed read and 1 invocation error
  const skillC = makeSkill("skill-c", {
    derived: false,
    calls: 1,
    errors: 1,
    failedReads: 1,
    errorRate: 1,
    reportedStatusCalls: 1,
    unknownStatusCalls: 0,
    p50Ms: 80,
    p95Ms: 80,
    lastSeen: "2026-10-27T02:10:00Z",
    provenance: { inferred: 0, reported: 1 },
  })
  // Healthy skill D for contrast
  const skillD = makeSkill("skill-d", {
    derived: false,
    calls: 3,
    errors: 0,
    failedReads: 0,
    errorRate: 0,
    reportedStatusCalls: 3,
    unknownStatusCalls: 0,
    p50Ms: 50,
    p95Ms: 60,
    lastSeen: "2026-10-27T02:15:00Z",
    provenance: { inferred: 1, reported: 2 },
  })

  return {
    overview: {
      skillCount: 4,
      calls: 8,
      errors: 2,
      failedReads: 3,
      errorRate: 0.25,
      reportedStatusCalls: 8,
      unknownStatusCalls: 0,
      measuredCalls: 8,
      p50Ms: 120,
      p95Ms: 240,
      scanned: 11,
      provenance: { inferred: 1, reported: 7 },
    },
    skills: [skillA, skillB, skillC, skillD],
  }
}

async function mountDom() {
  const dom = new JSDOM("<!doctype html><div id='root'></div>", {
    pretendToBeVisual: true,
    url: "https://example.test/labs/skill?spaceId=space-a",
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    HTMLSelectElement: dom.window.HTMLSelectElement,
    HTMLButtonElement: dom.window.HTMLButtonElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    NodeFilter: dom.window.NodeFilter,
    DocumentFragment: dom.window.DocumentFragment,
    MutationObserver: dom.window.MutationObserver,
    CustomEvent: dom.window.CustomEvent,
    Event: dom.window.Event,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
    cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
    IS_REACT_ACT_ENVIRONMENT: true,
  })) {
    originals.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, {
      configurable: true,
      writable: true,
      value,
    })
  }
  const { createRoot } = await import("react-dom/client")
  const root = createRoot(dom.window.document.getElementById("root")!)
  const flush = async () => {
    for (let i = 0; i < 6; i++)
      await act(async () => {
        await new Promise((resolve) => {
          setTimeout(resolve, 0)
        })
      })
  }
  return {
    dom,
    document: dom.window.document,
    root,
    flush,
    async cleanup() {
      await act(async () => root.unmount())
      await flush()
      dom.window.close()
      for (const [name, original] of originals) {
        if (original) Object.defineProperty(globalThis, name, original)
        else delete (globalThis as Record<string, unknown>)[name]
      }
    },
  }
}

test("summarizeSkillFailures separates failed reads from invocation errors, deduplicates skills, and keeps missing data unknown", () => {
  const { load } = nativeUiHarness()
  const display = load<typeof import("../src/labs/skill/skillDisplay.ts")>(
    "labs/skill/skillDisplay.ts"
  )

  const dataset = acceptanceDataset()
  const summary = display.summarizeSkillFailures(
    dataset.skills,
    dataset.overview
  )
  assert.deepEqual(summary, {
    failedReads: 3,
    failedReadSkills: 2,
    invocationErrors: 2,
    invocationErrorSkills: 2,
    allErrorSkills: 3,
  })

  // Duplicate rows for the same skill still deduplicate affected skill counts.
  const duplicated = display.summarizeSkillFailures([
    ...dataset.skills,
    dataset.skills[2],
  ])
  assert.equal(duplicated.failedReadSkills, 2)
  assert.equal(duplicated.invocationErrorSkills, 2)
  assert.equal(duplicated.allErrorSkills, 3)

  // Missing failedReads stays unknown (null), never fabricated as 0.
  const legacySkill = makeSkill("legacy", {
    calls: 4,
    errors: 1,
    failedReads: undefined,
    errorRate: 0.25,
  })
  const missingReadSummary = display.summarizeSkillFailures([legacySkill], {
    errors: 1,
  })
  assert.deepEqual(missingReadSummary, {
    failedReads: null,
    failedReadSkills: null,
    invocationErrors: 1,
    invocationErrorSkills: 1,
    allErrorSkills: null,
  })

  // Missing errors stays unknown (null).
  const missingErrorSkill = makeSkill("partial", {
    calls: 2,
    errors: undefined as unknown as number,
    failedReads: 2,
    errorRate: null,
  })
  const missingErrorSummary = display.summarizeSkillFailures(
    [missingErrorSkill],
    { failedReads: 2 }
  )
  assert.deepEqual(missingErrorSummary, {
    failedReads: 2,
    failedReadSkills: 1,
    invocationErrors: null,
    invocationErrorSkills: null,
    allErrorSkills: null,
  })

  // Empty period with reported zeros vs missing overview fields.
  assert.deepEqual(
    display.summarizeSkillFailures([], { errors: 0, failedReads: 0 }),
    {
      failedReads: 0,
      failedReadSkills: 0,
      invocationErrors: 0,
      invocationErrorSkills: 0,
      allErrorSkills: 0,
    }
  )
  assert.deepEqual(display.summarizeSkillFailures([], {}), {
    failedReads: null,
    failedReadSkills: null,
    invocationErrors: null,
    invocationErrorSkills: null,
    allErrorSkills: null,
  })

  // Event reference validation.
  assert.equal(
    display.hasSkillEventRef({ traceId: "trace-1", spanId: "span-1" }),
    true
  )
  assert.equal(
    display.hasSkillEventRef({ traceId: "", spanId: "span-1" }),
    false
  )
  assert.equal(
    display.hasSkillEventRef({ traceId: "trace-1", spanId: "   " }),
    false
  )
  assert.equal(display.hasSkillEventRef(null), false)
})

test("SkillPage shows separate read/invocation failure counts, filters A/C, B/C, and deduplicated A/B/C without altering invocation error rate", async () => {
  const ui = await mountDom()
  const query = require("@tanstack/react-query")
  const client = new query.QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const dataset = acceptanceDataset()
  const pass = ({ children }: { children?: ReactNode }) => children ?? null
  let renderedOverview: Record<string, unknown> | undefined
  const { load } = nativeUiHarness({
    react: require("react"),
    "@tanstack/react-query": query,
    "react-i18next": {
      useTranslation: () => ({
        t: (key: string, values?: Record<string, unknown>) =>
          values && "count" in values ? `${key}:${values.count}` : key,
        i18n: { language: "en-US" },
      }),
    },
    "react-router-dom": {
      useLocation: () => ({ search: "?spaceId=space-a" }),
      useSearchParams: () => [new URLSearchParams("spaceId=space-a"), () => {}],
    },
    "@/contexts/SpaceContext": {
      useSpace: () => ({ currentSpace: { id: "space-a", role: 1 } }),
    },
    "@/contexts/AgentContext": {
      useAgent: () => ({ currentAgent: { agent_product: "Codex" } }),
    },
    "@/contexts/TimeFilterContext": {
      useTimeFilter: () => ({
        timeRange: "3h",
        isCustom: false,
        refreshTick: 0,
      }),
    },
    "@/lib/timeFilter": {
      getPresetTimeWindow: () => ({
        from: "2026-10-27T00:00:00Z",
        to: "2026-10-27T03:00:00Z",
      }),
    },
    "@/components/error/SpaceAgentGuard": { SpaceAgentGuard: pass },
    "@/components/layout/PageBreadcrumb": { PageBreadcrumb: () => null },
    "@/components/bizcharts/QueryStateNotice": { QueryStateNotice: () => null },
    "@/labs/skill/SkillCard": {
      SkillCard: ({
        stat,
        config,
      }: {
        stat: SkillStat | null
        config?: { name: string }
      }) =>
        createElement(
          "article",
          {
            "data-skill": stat?.name ?? config?.name ?? "",
            "data-calls": String(stat?.calls ?? 0),
          },
          stat?.name ?? config?.name ?? ""
        ),
    },
    "@/labs/skill/SkillConfigImportDialog": {
      SkillConfigImportDialog: () => null,
    },
    "@/labs/skill/SkillOverview": {
      SkillOverview: (props: Record<string, unknown>) => {
        renderedOverview = props
        return createElement("div", { "data-testid": "skill-overview" })
      },
    },
    "@/labs/skill/SkillDrawer": { SkillDrawer: () => null },
    "@/labs/skill/skillApi": {
      listSkillStats: async () => dataset,
      listSkillConfigSummaries: async () => [
        {
          name: "skill-c",
          description: "configured C",
          path: "skills/skill-c/SKILL.md",
          source: "skillmd",
          allowedTools: [],
          license: "",
          compatibility: "",
          importedAt: "2026-10-27T00:00:00Z",
        },
      ],
      getSkillConfig: async () => null,
      deleteSkillConfig: async () => {},
      listSkillCallHistory: async () => ({
        calls: [],
        page: 1,
        limit: 5,
        total: 0,
        unfilteredTotal: 0,
        totalPages: 1,
        complete: true,
        spanCount: 0,
        from: "",
        to: "",
        agentProduct: "Codex",
      }),
    },
    sonner: { toast: { success: () => {} } },
  })
  const { SkillPage } = load<{ SkillPage: ComponentType }>(
    "labs/skill/SkillPage.tsx"
  )

  try {
    await act(async () => {
      ui.root.render(
        createElement(
          query.QueryClientProvider,
          { client },
          createElement(SkillPage)
        )
      )
    })
    await ui.flush()

    // Overview keeps invocation calls/errorRate unchanged by failed reads.
    const overview = renderedOverview?.overview as
      | SkillObservabilityResult["overview"]
      | undefined
    assert.equal(overview?.calls, 8)
    assert.equal(overview?.errors, 2)
    assert.equal(overview?.errorRate, 0.25)
    assert.equal(overview?.failedReads, 3)

    // Failure breakdown group renders 3 failed reads (2 skills), 2 invocation errors (2 skills), and 3 distinct error skills.
    const group = ui.document.querySelector(
      '[role="group"][aria-label="labs.skill.failures.summaryLabel"]'
    )
    assert.ok(group)
    const buttons = [...group.querySelectorAll("button")]
    assert.equal(buttons.length, 3)
    const [readBtn, invocationBtn, allErrorsBtn] = buttons
    assert.match(readBtn.textContent ?? "", /labs\.skill\.failures\.readTitle/)
    assert.match(readBtn.textContent ?? "", /3/)
    assert.match(
      readBtn.textContent ?? "",
      /labs\.skill\.failures\.affectedSkills:2/
    )
    assert.match(
      invocationBtn.textContent ?? "",
      /labs\.skill\.failures\.invocationTitle/
    )
    assert.match(invocationBtn.textContent ?? "", /2/)
    assert.match(
      invocationBtn.textContent ?? "",
      /labs\.skill\.failures\.affectedSkills:2/
    )
    assert.match(
      allErrorsBtn.textContent ?? "",
      /labs\.skill\.topic\.filtererror/
    )
    assert.match(
      allErrorsBtn.textContent ?? "",
      /labs\.skill\.failures\.affectedSkills:3/
    )

    const visibleSkillNames = () =>
      [...ui.document.querySelectorAll("article[data-skill]")].map((node) =>
        node.getAttribute("data-skill")
      )

    // Initial view: all 4 skills; skill-a has 0 calls (failed reads do not count as calls).
    assert.equal(visibleSkillNames().length, 4)
    assert.equal(
      ui.document
        .querySelector('article[data-skill="skill-a"]')
        ?.getAttribute("data-calls"),
      "0"
    )

    // Filter select retains All errors + separate read/invocation filters + source hints.
    const select = ui.document.querySelector(
      'select[aria-label="labs.skill.topic.filter"]'
    ) as HTMLSelectElement
    assert.ok(select)
    const optionValues = [...select.options].map((option) => option.value)
    assert.deepEqual(optionValues, [
      "all",
      "observed",
      "imported",
      "error",
      "failedReads",
      "invocationError",
      "inferred",
      "reported",
    ])

    // Read filter shows A and C.
    await act(async () => {
      readBtn.click()
    })
    assert.equal(readBtn.getAttribute("aria-pressed"), "true")
    assert.equal(select.value, "failedReads")
    assert.deepEqual(visibleSkillNames().sort(), ["skill-a", "skill-c"])

    // Invocation filter shows B and C.
    await act(async () => {
      invocationBtn.click()
    })
    assert.equal(invocationBtn.getAttribute("aria-pressed"), "true")
    assert.equal(readBtn.getAttribute("aria-pressed"), "false")
    assert.equal(select.value, "invocationError")
    assert.deepEqual(visibleSkillNames().sort(), ["skill-b", "skill-c"])

    // Combined "All errors" filter shows 3 distinct skills: A, B, and C.
    await act(async () => {
      allErrorsBtn.click()
    })
    assert.equal(allErrorsBtn.getAttribute("aria-pressed"), "true")
    assert.equal(select.value, "error")
    assert.deepEqual(visibleSkillNames().sort(), [
      "skill-a",
      "skill-b",
      "skill-c",
    ])

    // Clicking active filter button toggles back to all.
    await act(async () => {
      allErrorsBtn.click()
    })
    assert.equal(select.value, "all")
    assert.equal(visibleSkillNames().length, 4)
  } finally {
    client.clear()
    await ui.cleanup()
  }
})

test("SkillPage keeps missing failure metrics unknown instead of displaying zero", async () => {
  const ui = await mountDom()
  const query = require("@tanstack/react-query")
  const client = new query.QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  })
  const pass = ({ children }: { children?: ReactNode }) => children ?? null
  const { load } = nativeUiHarness({
    react: require("react"),
    "@tanstack/react-query": query,
    "react-i18next": {
      useTranslation: () => ({
        t: (key: string, values?: Record<string, unknown>) =>
          values && "count" in values ? `${key}:${values.count}` : key,
        i18n: { language: "en-US" },
      }),
    },
    "react-router-dom": {
      useLocation: () => ({ search: "?spaceId=space-a" }),
      useSearchParams: () => [new URLSearchParams("spaceId=space-a"), () => {}],
    },
    "@/contexts/SpaceContext": {
      useSpace: () => ({ currentSpace: { id: "space-a", role: 1 } }),
    },
    "@/contexts/AgentContext": {
      useAgent: () => ({ currentAgent: { agent_product: "Codex" } }),
    },
    "@/contexts/TimeFilterContext": {
      useTimeFilter: () => ({
        timeRange: "3h",
        isCustom: false,
        refreshTick: 0,
      }),
    },
    "@/lib/timeFilter": {
      getPresetTimeWindow: () => ({
        from: "2026-10-27T00:00:00Z",
        to: "2026-10-27T03:00:00Z",
      }),
    },
    "@/components/error/SpaceAgentGuard": { SpaceAgentGuard: pass },
    "@/components/layout/PageBreadcrumb": { PageBreadcrumb: () => null },
    "@/components/bizcharts/QueryStateNotice": { QueryStateNotice: () => null },
    "@/labs/skill/SkillCard": { SkillCard: () => null },
    "@/labs/skill/SkillConfigImportDialog": {
      SkillConfigImportDialog: () => null,
    },
    "@/labs/skill/SkillOverview": { SkillOverview: () => null },
    "@/labs/skill/SkillDrawer": { SkillDrawer: () => null },
    "@/labs/skill/skillApi": {
      listSkillStats: async () => ({
        overview: {
          skillCount: 1,
          calls: 4,
          errors: 1,
          errorRate: 0.25,
          p50Ms: 50,
          p95Ms: 80,
          scanned: 4,
        },
        skills: [
          makeSkill("legacy-skill", {
            calls: 4,
            errors: 1,
            failedReads: undefined,
            errorRate: 0.25,
          }),
        ],
      }),
      listSkillConfigSummaries: async () => [],
      getSkillConfig: async () => null,
      deleteSkillConfig: async () => {},
      listSkillCallHistory: async () => ({
        calls: [],
        page: 1,
        limit: 5,
        total: 0,
        unfilteredTotal: 0,
        totalPages: 1,
        complete: true,
        spanCount: 0,
        from: "",
        to: "",
        agentProduct: "Codex",
      }),
    },
    sonner: { toast: { success: () => {} } },
  })
  const { SkillPage } = load<{ SkillPage: ComponentType }>(
    "labs/skill/SkillPage.tsx"
  )

  try {
    await act(async () => {
      ui.root.render(
        createElement(
          query.QueryClientProvider,
          { client },
          createElement(SkillPage)
        )
      )
    })
    await ui.flush()

    const group = ui.document.querySelector(
      '[role="group"][aria-label="labs.skill.failures.summaryLabel"]'
    )
    assert.ok(group)
    const [readBtn, invocationBtn, allErrorsBtn] = [
      ...group.querySelectorAll("button"),
    ]
    assert.match(readBtn.textContent ?? "", /—/)
    assert.match(readBtn.textContent ?? "", /spanContent\.statusUnknown/)
    assert.match(invocationBtn.textContent ?? "", /1/)
    assert.match(
      invocationBtn.textContent ?? "",
      /labs\.skill\.failures\.affectedSkills:1/
    )
    assert.match(allErrorsBtn.textContent ?? "", /—/)
    assert.match(allErrorsBtn.textContent ?? "", /spanContent\.statusUnknown/)
  } finally {
    client.clear()
    await ui.cleanup()
  }
})

test("SkillDrawer opens original event when reference exists and shows details unavailable otherwise", async () => {
  const ui = await mountDom()
  const navigated: [string, string | undefined][] = []
  const { load } = nativeUiHarness({
    react: require("react"),
    "react-i18next": {
      useTranslation: () => ({
        t: (key: string, values?: Record<string, unknown>) =>
          values && "count" in values ? `${key}:${values.count}` : key,
      }),
    },
    "react-router-dom": {
      Link: ({
        to,
        children,
        className,
      }: {
        to: string
        children?: ReactNode
        className?: string
      }) => createElement("a", { href: to, className }, children),
    },
    "./skillDisplay": nativeUiHarness().load("labs/skill/skillDisplay.ts"),
    "@/components/ui/sheet": {
      Sheet: ({ open, children }: { open?: boolean; children?: ReactNode }) =>
        open ? createElement("div", { role: "dialog" }, children) : null,
      SheetContent: ({ children }: { children?: ReactNode }) =>
        createElement("div", null, children),
      SheetTitle: ({ children }: { children?: ReactNode }) =>
        createElement("h2", null, children),
      SheetDescription: ({ children }: { children?: ReactNode }) =>
        createElement("p", null, children),
    },
    "@/components/ui/tabs": {
      Tabs: ({ children }: { children?: ReactNode }) =>
        createElement("div", null, children),
      TabsList: ({ children }: { children?: ReactNode }) =>
        createElement("div", { role: "tablist" }, children),
      TabsTrigger: ({ children }: { children?: ReactNode }) =>
        createElement("button", { role: "tab", type: "button" }, children),
      TabsContent: ({
        value,
        children,
      }: {
        value: string
        children?: ReactNode
      }) => createElement("div", { "data-tab": value }, children),
    },
  })
  const { SkillDrawer } = load<{
    SkillDrawer: ComponentType<Record<string, unknown>>
  }>("labs/skill/SkillDrawer.tsx")

  const linkedFailedRead: SkillCallRef = {
    name: "skill-c",
    derived: true,
    failedRead: true,
    traceId: "trace-read-1",
    spanId: "span-read-1",
    agentProduct: "Codex",
    status: "error",
    durationMs: 12,
    timestamp: "2026-10-27T02:00:00Z",
    lastError: "",
  }
  const missingRefInvocation: SkillCallRef = {
    name: "skill-c",
    derived: false,
    failedRead: false,
    traceId: "",
    spanId: "",
    agentProduct: "Codex",
    status: "error",
    durationMs: 45,
    timestamp: "2026-10-27T02:05:00Z",
    lastError: "bad arguments",
  }

  try {
    await act(async () => {
      ui.root.render(
        createElement(SkillDrawer, {
          skillName: "skill-c",
          stat: makeSkill("skill-c", {
            calls: 1,
            errors: 1,
            failedReads: 1,
            errorRate: 1,
            recentCalls: [linkedFailedRead, missingRefInvocation],
          }),
          onClose() {},
          onNavigateToTrace(traceId: string, spanId?: string) {
            navigated.push([traceId, spanId])
          },
        })
      )
    })
    await ui.flush()

    const callsTab = ui.document.querySelector('[data-tab="calls"]')
    assert.ok(callsTab)
    // Both failed read and invocation error summaries appear separately.
    assert.match(
      callsTab.textContent ?? "",
      /labs\.skill\.provenance\.failedReads:1/
    )
    assert.match(
      callsTab.textContent ?? "",
      /labs\.skill\.failures\.invocationErrorsCount:1/
    )

    const items = [...callsTab.querySelectorAll("li")]
    assert.equal(items.length, 2)

    // First item has a valid event reference -> renders View trace button and navigates on click.
    const viewButton = [...items[0].querySelectorAll("button")].find(
      (btn) => btn.textContent === "labs.skill.drawer.viewTrace"
    )
    assert.ok(viewButton)
    await act(async () => {
      viewButton.click()
    })
    assert.deepEqual(navigated, [["trace-read-1", "span-read-1"]])

    // Second item has no reference -> does NOT render View trace; shows details unavailable.
    const secondViewBtn = [...items[1].querySelectorAll("button")].find(
      (btn) => btn.textContent === "labs.skill.drawer.viewTrace"
    )
    assert.equal(secondViewBtn, undefined)
    assert.match(
      items[1].textContent ?? "",
      /labs\.skill\.drawer\.eventDetailsUnavailable/
    )

    // When a skill has failures but no recent event records, show details unavailable instead of noCalls.
    await act(async () => {
      ui.root.render(
        createElement(SkillDrawer, {
          skillName: "skill-a",
          stat: makeSkill("skill-a", {
            calls: 0,
            errors: 0,
            failedReads: 2,
            errorRate: null,
            recentCalls: [],
          }),
          onClose() {},
          traceHref: () => "/trace",
        })
      )
    })
    await ui.flush()
    const emptyCallsTab = ui.document.querySelector('[data-tab="calls"]')
    assert.match(
      emptyCallsTab?.textContent ?? "",
      /labs\.skill\.drawer\.eventDetailsUnavailable/
    )
    assert.doesNotMatch(
      emptyCallsTab?.textContent ?? "",
      /labs\.skill\.drawer\.noCalls/
    )
  } finally {
    await ui.cleanup()
  }
})
