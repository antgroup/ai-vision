import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import test from "node:test"
import { JSDOM } from "jsdom"
import { act, createElement, type ComponentType, type ReactNode } from "react"
import { createInstance } from "i18next"
import { nativeUiHarness } from "./nativeUiHarness.ts"
import type * as SkillDisplay from "../src/labs/skill/skillDisplay.ts"
import type {
  SkillCallRef,
  SkillOverview as SkillOverviewData,
  SkillStat,
} from "../src/labs/skill/types.ts"

const require = createRequire(import.meta.url)
const {
  hasSkillEventReference,
  hasSkillInvocationError,
  hasSkillReadFailure,
  matchesSkillCatalogueFilter,
  skillFailureBreakdown,
} = nativeUiHarness().load<typeof SkillDisplay>("labs/skill/skillDisplay.ts")

function enTranslator() {
  const resources = JSON.parse(
    readFileSync(
      new URL("../src/i18n/locales/en-US.json", import.meta.url),
      "utf8"
    )
  )
  const i18n = createInstance()
  i18n.init({
    lng: "en-US",
    resources: { "en-US": { translation: resources } },
    initImmediate: false,
  })
  return i18n.t.bind(i18n)
}

function abcScenario(): {
  overview: SkillOverviewData
  skills: SkillStat[]
} {
  const skillA: SkillStat = {
    name: "skill-a",
    derived: true,
    calls: 0,
    errors: 0,
    failedReads: 2,
    reportedStatusCalls: 0,
    unknownStatusCalls: 0,
    errorRate: null,
    totalMs: null,
    p50Ms: null,
    p95Ms: null,
    lastSeen: null,
    sourceAgents: ["Codex"],
    provenance: { inferred: 0, reported: 0 },
  }
  const skillB: SkillStat = {
    name: "skill-b",
    derived: false,
    calls: 4,
    errors: 1,
    failedReads: 0,
    reportedStatusCalls: 4,
    unknownStatusCalls: 0,
    errorRate: 0.25,
    totalMs: 400,
    p50Ms: 100,
    p95Ms: 120,
    lastSeen: "2026-10-27T01:00:00Z",
    sourceAgents: ["Codex"],
    provenance: { inferred: 0, reported: 4 },
  }
  const skillC: SkillStat = {
    name: "skill-c",
    derived: false,
    calls: 1,
    errors: 1,
    failedReads: 1,
    reportedStatusCalls: 1,
    unknownStatusCalls: 0,
    errorRate: 1,
    totalMs: 80,
    p50Ms: 80,
    p95Ms: 80,
    lastSeen: "2026-10-27T02:00:00Z",
    sourceAgents: ["Codex"],
    provenance: { inferred: 1, reported: 0 },
  }
  const overview: SkillOverviewData = {
    skillCount: 3,
    calls: 5,
    errors: 2,
    failedReads: 3,
    reportedStatusCalls: 5,
    unknownStatusCalls: 0,
    errorRate: 0.4,
    p50Ms: 100,
    p95Ms: 120,
    scanned: 3,
    provenance: { inferred: 1, reported: 4 },
  }
  return { overview, skills: [skillA, skillB, skillC] }
}

test("classifies and deduplicates failed reads and invocation errors for the A/B/C scenario", () => {
  const { overview, skills } = abcScenario()
  const breakdown = skillFailureBreakdown(skills, overview)
  assert.deepEqual(breakdown, {
    failedReads: 3,
    failedReadSkills: 2,
    invocationErrors: 2,
    invocationErrorSkills: 2,
    allErrorSkills: 3,
  })

  // Duplicate rows for the same skill must not double-count affected skills.
  const withDuplicate = skillFailureBreakdown([...skills, skills[2]], overview)
  assert.deepEqual(withDuplicate, breakdown)

  // Read filter shows A and C; invocation filter shows B and C; All errors shows 3 distinct skills.
  const filterNames = (filter: string) =>
    skills
      .filter((stat) => matchesSkillCatalogueFilter(stat, false, true, filter))
      .map((stat) => stat.name)

  assert.deepEqual(filterNames("readError"), ["skill-a", "skill-c"])
  assert.deepEqual(filterNames("callError"), ["skill-b", "skill-c"])
  assert.deepEqual(filterNames("error"), ["skill-a", "skill-b", "skill-c"])
  // Source filters are retained.
  assert.deepEqual(filterNames("inferred"), ["skill-a", "skill-c"])
  assert.deepEqual(filterNames("reported"), ["skill-b"])
})

test("missing failure data stays unknown and is not coerced to zero or false matches", () => {
  const missingReadData = [
    { name: "legacy-a", calls: 2, errors: 1 },
    { name: "legacy-b", calls: 3, errors: 0 },
  ]
  const breakdownMissingReads = skillFailureBreakdown(missingReadData, {
    errors: 1,
  })
  assert.equal(breakdownMissingReads.failedReads, null)
  assert.equal(breakdownMissingReads.failedReadSkills, null)
  assert.equal(breakdownMissingReads.invocationErrors, 1)
  assert.equal(breakdownMissingReads.invocationErrorSkills, 1)
  assert.equal(breakdownMissingReads.allErrorSkills, null)

  const missingInvocationData = [
    { name: "partial-a", calls: 0, failedReads: 2 },
  ]
  const breakdownMissingErrors = skillFailureBreakdown(missingInvocationData, {
    failedReads: 2,
  })
  assert.equal(breakdownMissingErrors.failedReads, 2)
  assert.equal(breakdownMissingErrors.failedReadSkills, 1)
  assert.equal(breakdownMissingErrors.invocationErrors, null)
  assert.equal(breakdownMissingErrors.invocationErrorSkills, null)
  assert.equal(breakdownMissingErrors.allErrorSkills, null)

  assert.equal(hasSkillReadFailure(missingReadData[0]), false)
  assert.equal(hasSkillInvocationError(missingInvocationData[0]), false)
  assert.equal(
    matchesSkillCatalogueFilter(missingReadData[0], false, true, "readError"),
    false
  )
  assert.equal(
    matchesSkillCatalogueFilter(
      missingInvocationData[0],
      false,
      true,
      "callError"
    ),
    false
  )
})

test("event reference validation requires non-empty traceId and spanId", () => {
  assert.equal(
    hasSkillEventReference({ traceId: "trace-1", spanId: "span-1" }),
    true
  )
  assert.equal(hasSkillEventReference({ traceId: "", spanId: "span-1" }), false)
  assert.equal(
    hasSkillEventReference({ traceId: "trace-1", spanId: "   " }),
    false
  )
  assert.equal(hasSkillEventReference({ traceId: "", spanId: "" }), false)
  assert.equal(hasSkillEventReference(null), false)
})

async function domSkillPageFixture(result: {
  overview: SkillOverviewData
  skills: SkillStat[]
}) {
  const React = require("react") as typeof import("react")
  const query =
    require("@tanstack/react-query") as typeof import("@tanstack/react-query")
  const t = enTranslator()
  const dom = new JSDOM("<!doctype html><div id='root'></div>", {
    url: "https://test.invalid/labs/skill",
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
    HTMLSelectElement: dom.window.HTMLSelectElement,
    Event: dom.window.Event,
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
  const client = new query.QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  })
  const pass = ({ children }: { children?: ReactNode }) => children
  const baseOverrides = {
    react: React,
    "react-i18next": {
      useTranslation: () => ({ t, i18n: { language: "en-US" } }),
    },
    "lucide-react": {
      Blocks: () => null,
      CircleHelp: () => null,
      Info: () => null,
    },
    "@/components/ui/tooltip": {
      Tooltip: pass,
      TooltipTrigger: pass,
      TooltipContent: () => null,
    },
    "@/components/ui/popover": {
      Popover: pass,
      PopoverTrigger: pass,
      PopoverContent: () => null,
    },
    "@/components/labs/shared/LabsMetricLabel": {
      LabsMetricLabel: ({ label }: { label: string }) =>
        createElement("span", null, label),
    },
  }
  const shared = nativeUiHarness(baseOverrides)
  const labsStatStrip = shared.load("components/labs/shared/LabsStatStrip.tsx")
  const sharedWithStrip = nativeUiHarness({
    ...baseOverrides,
    "@/components/labs/shared/LabsStatStrip": labsStatStrip,
  })
  const skillDisplay = sharedWithStrip.load("labs/skill/skillDisplay.ts")
  const skillOverview = sharedWithStrip.load("labs/skill/SkillOverview.tsx")
  const skillCard = sharedWithStrip.load("labs/skill/SkillCard.tsx")
  const { load } = nativeUiHarness({
    react: React,
    "react-i18next": {
      useTranslation: () => ({ t, i18n: { language: "en-US" } }),
    },
    "lucide-react": {
      Blocks: () => null,
      FileText: () => null,
      Loader2: () => null,
      Search: () => null,
      CircleHelp: () => null,
      Info: () => null,
      ExternalLink: () => null,
    },
    "@/components/ui/button": {
      Button: ({
        children,
        onClick,
        disabled,
      }: {
        children?: ReactNode
        onClick?: () => void
        disabled?: boolean
      }) =>
        createElement(
          "button",
          { type: "button", onClick, disabled },
          children
        ),
    },
    "@/components/ui/input": {
      Input: (props: Record<string, unknown>) => createElement("input", props),
    },
    "@/components/ui/tooltip": {
      Tooltip: pass,
      TooltipTrigger: pass,
      TooltipContent: () => null,
    },
    "@/components/ui/popover": {
      Popover: pass,
      PopoverTrigger: pass,
      PopoverContent: () => null,
    },
    "@tanstack/react-query": query,
    "react-router-dom": {
      useLocation: () => ({ search: "" }),
      useSearchParams: () => [new URLSearchParams(), () => {}],
      Link: ({ to, children }: { to: string; children?: ReactNode }) =>
        createElement("a", { href: to }, children),
    },
    "@/contexts/SpaceContext": {
      useSpace: () => ({ currentSpace: { id: "space-a", role: 1 } }),
    },
    "@/contexts/AgentContext": {
      useAgent: () => ({
        currentAgent: { agent_product: "Codex" },
        loading: false,
        error: null,
        refreshAgents: () => {},
      }),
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
    "@/components/labs/shared/LabsIntroBanner": { LabsIntroBanner: () => null },
    "@/components/labs/shared/LabsAgentQueryNotice": {
      LabsAgentQueryNotice: () => null,
    },
    "@/components/bizcharts/QueryStateNotice": { QueryStateNotice: () => null },
    "@/labs/skill/skillDisplay": skillDisplay,
    "@/labs/skill/SkillOverview": skillOverview,
    "@/labs/skill/SkillCard": skillCard,
    "@/labs/skill/SkillConfigImportDialog": {
      SkillConfigImportDialog: () => null,
    },
    "@/labs/skill/SkillDrawer": { SkillDrawer: () => null },
    "@/labs/skill/skillApi": {
      listSkillStats: async () => result,
      listSkillConfigSummaries: async () => [],
      getSkillConfig: async () => null,
      listSkillCallHistory: async () => ({
        calls: [],
        page: 1,
        limit: 5,
        total: 0,
        unfilteredTotal: 0,
        totalPages: 1,
        complete: true,
        spanCount: 0,
      }),
    },
    sonner: { toast: { success: () => {} } },
  })
  const { SkillPage } = load<{ SkillPage: ComponentType }>(
    "labs/skill/SkillPage.tsx"
  )
  await act(async () => {
    root.render(
      createElement(
        query.QueryClientProvider,
        { client },
        createElement(SkillPage)
      )
    )
  })
  for (let i = 0; i < 6; i++) {
    await act(async () => {
      await new Promise<void>((resolve) => {
        setTimeout(resolve, 0)
      })
    })
  }
  return {
    document: dom.window.document,
    cardNames: () =>
      [...dom.window.document.querySelectorAll("article h3")].map(
        (el) => el.textContent?.trim() ?? ""
      ),
    async clickFilter(key: "readError" | "callError" | "error") {
      const btn = dom.window.document.querySelector<HTMLButtonElement>(
        `[data-skill-failure-filter="${key}"]`
      )
      assert.ok(btn, `Expected filter button ${key}`)
      await act(async () => btn.click())
    },
    async close() {
      await act(async () => root.unmount())
      client.clear()
      dom.window.close()
      for (const [key, original] of originals) {
        if (original) Object.defineProperty(globalThis, key, original)
        else Reflect.deleteProperty(globalThis, key)
      }
    },
  }
}

test("SkillPage displays separate counts, leaves invocation error rate unchanged, and filters A/B/C accurately", async () => {
  const ui = await domSkillPageFixture(abcScenario())
  try {
    const text = ui.document.body.textContent ?? ""
    // Overview shows 5 calls (failed reads do NOT count as calls) and 40.0% invocation error rate.
    assert.match(text, /3 failed reads · 2 skills/)
    assert.match(text, /2 invocation errors · 2 skills/)
    assert.match(text, /40\.0%/)

    // Breakdown group shows separate counts and 3 distinct skills for All errors.
    const breakdown = ui.document.querySelector(
      "[data-skill-failure-breakdown]"
    )
    assert.ok(breakdown)
    assert.match(
      breakdown.querySelector('[data-skill-failure-filter="readError"]')
        ?.textContent ?? "",
      /3 failed reads · 2 skills/
    )
    assert.match(
      breakdown.querySelector('[data-skill-failure-filter="callError"]')
        ?.textContent ?? "",
      /2 invocation errors · 2 skills/
    )
    assert.match(
      breakdown.querySelector('[data-skill-failure-filter="error"]')
        ?.textContent ?? "",
      /3 skills/
    )

    // Filter dropdown retains All errors, Read failures, Invocation errors, and source hints.
    const select = ui.document.querySelector<HTMLSelectElement>(
      'select[aria-label="Filter Skills"]'
    )
    assert.ok(select)
    const optionValues = [...select.options].map((option) => option.value)
    assert.deepEqual(optionValues, [
      "all",
      "observed",
      "imported",
      "error",
      "readError",
      "callError",
      "inferred",
      "reported",
    ])

    // Read filter shows A and C.
    await ui.clickFilter("readError")
    assert.deepEqual(ui.cardNames().sort(), ["skill-a", "skill-c"])
    assert.equal(select.value, "readError")

    // Invocation filter shows B and C.
    await ui.clickFilter("callError")
    assert.deepEqual(ui.cardNames().sort(), ["skill-b", "skill-c"])
    assert.equal(select.value, "callError")

    // Combined view ("All errors") shows 3 distinct skills (A, B, C).
    await ui.clickFilter("error")
    assert.deepEqual(ui.cardNames().sort(), ["skill-a", "skill-b", "skill-c"])
    assert.equal(select.value, "error")

    // Clicking active filter toggles back to All.
    await ui.clickFilter("error")
    assert.equal(select.value, "all")
  } finally {
    await ui.close()
  }
})

test("SkillPage keeps missing failure data as Unknown instead of zero", async () => {
  const ui = await domSkillPageFixture({
    overview: {
      skillCount: 1,
      calls: 2,
      errorRate: 0,
      p50Ms: 50,
      p95Ms: 50,
      scanned: 1,
    },
    skills: [
      {
        name: "legacy-skill",
        derived: false,
        calls: 2,
        errors: 0,
        errorRate: 0,
        totalMs: 100,
        p50Ms: 50,
        p95Ms: 50,
        lastSeen: "2026-10-27T01:00:00Z",
        sourceAgents: ["Codex"],
      },
    ],
  })
  try {
    const readBtn = ui.document.querySelector(
      '[data-skill-failure-filter="readError"]'
    )
    assert.ok(readBtn)
    assert.match(readBtn.textContent ?? "", /Unknown/)
    assert.doesNotMatch(readBtn.textContent ?? "", /0 failed reads/)
  } finally {
    await ui.close()
  }
})

test("SkillDrawer opens original event when reference exists and shows unavailable otherwise", async () => {
  const React = require("react") as typeof import("react")
  const t = enTranslator()
  const dom = new JSDOM("<!doctype html><div id='root'></div>")
  const originals = new Map<string, PropertyDescriptor | undefined>()
  for (const [key, value] of Object.entries({
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    HTMLElement: dom.window.HTMLElement,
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
  const pass = ({ children }: { children?: ReactNode }) => children
  const shared = nativeUiHarness({
    react: React,
    "react-i18next": { useTranslation: () => ({ t }) },
  })
  const { SkillDrawer } = nativeUiHarness({
    react: React,
    "react-i18next": { useTranslation: () => ({ t }) },
    "./skillDisplay": shared.load("labs/skill/skillDisplay.ts"),
    "react-router-dom": {
      Link: ({ to, children }: { to: string; children?: ReactNode }) =>
        createElement("a", { href: to }, children),
    },
    "@/components/ui/sheet": {
      Sheet: pass,
      SheetContent: ({ children }: { children?: ReactNode }) =>
        createElement("div", { role: "dialog" }, children),
      SheetTitle: ({ children }: { children?: ReactNode }) =>
        createElement("h2", null, children),
      SheetDescription: ({ children }: { children?: ReactNode }) =>
        createElement("p", null, children),
    },
    "@/components/ui/tabs": {
      Tabs: pass,
      TabsList: pass,
      TabsTrigger: ({ children }: { children?: ReactNode }) =>
        createElement("button", { type: "button" }, children),
      TabsContent: ({
        value,
        children,
      }: {
        value: string
        children?: ReactNode
      }) => createElement("section", { "data-tab": value }, children),
    },
    "@/components/ui/button": {
      Button: ({
        children,
        onClick,
      }: {
        children?: ReactNode
        onClick?: () => void
      }) => createElement("button", { type: "button", onClick }, children),
    },
    "lucide-react": {
      Blocks: () => null,
      Check: () => null,
      Copy: () => null,
      FileText: () => null,
      X: () => null,
    },
    "react-markdown": { default: () => null },
    "remark-gfm": { default: () => null },
    "@tanstack/react-query": { useQuery: () => ({}) },
    "@/components/bizcharts/QueryStateNotice": { QueryStateNotice: () => null },
  }).load<{ SkillDrawer: ComponentType<Record<string, unknown>> }>(
    "labs/skill/SkillDrawer.tsx"
  )

  const navigated: Array<[string, string | undefined]> = []
  const withRef: SkillCallRef = {
    name: "skill-c",
    derived: true,
    failedRead: true,
    status: "error",
    traceId: "trace-read-1",
    spanId: "span-read-1",
    agentProduct: "Codex",
    durationMs: 12,
    timestamp: "2026-10-27T02:00:00Z",
    lastError: "ENOENT: SKILL.md",
  }
  const withoutRef: SkillCallRef = {
    name: "skill-c",
    derived: false,
    failedRead: false,
    status: "error",
    traceId: "",
    spanId: "",
    agentProduct: "Codex",
    durationMs: 80,
    timestamp: "2026-10-27T02:01:00Z",
    lastError: "Invalid argument",
  }
  const derivedInvocationError: SkillCallRef = {
    name: "skill-c",
    derived: true,
    failedRead: false,
    status: "error",
    traceId: "",
    spanId: "",
    agentProduct: "Codex",
    durationMs: 45,
    timestamp: "2026-10-27T02:02:00Z",
    lastError: "Tool execution error",
  }
  const stat: SkillStat = {
    ...abcScenario().skills[2],
    recentCalls: [withRef, withoutRef, derivedInvocationError],
  }

  try {
    await act(async () => {
      root.render(
        createElement(SkillDrawer, {
          skillName: "skill-c",
          stat,
          onClose: () => {},
          onNavigateToTrace: (traceId: string, spanId?: string) =>
            navigated.push([traceId, spanId]),
        })
      )
    })
    const callsTab = dom.window.document.querySelector('[data-tab="calls"]')
    assert.ok(callsTab)
    const tabText = callsTab.textContent ?? ""
    // Shows both failed reads and invocation errors separately.
    assert.match(tabText, /1 failed read/)
    assert.match(tabText, /1 invocation error/)

    const items = [...callsTab.querySelectorAll("ul > li")]
    assert.equal(items.length, 3)

    // First item has failedRead: true + reference -> renders Read failed and opens original event.
    assert.match(items[0].textContent ?? "", /Read failed/)
    const openBtn = [...items[0].querySelectorAll("button")].find(
      (btn) => btn.textContent?.trim() === "View trace"
    )
    assert.ok(openBtn, "Expected View trace button when reference exists")
    await act(async () => openBtn.click())
    assert.deepEqual(navigated, [["trace-read-1", "span-read-1"]])

    // Second item has no reference -> shows unavailable message and no View trace action.
    const secondButtons = [...items[1].querySelectorAll("button")].filter(
      (btn) => btn.textContent?.trim() === "View trace"
    )
    assert.equal(secondButtons.length, 0)
    assert.match(items[1].textContent ?? "", /Node failed/)
    assert.match(
      items[1].textContent ?? "",
      /Original event details unavailable/
    )

    // Third item has derived: true with explicit failedRead: false -> must render Node failed, not Read failed.
    assert.match(items[2].textContent ?? "", /Node failed/)
    assert.doesNotMatch(items[2].textContent ?? "", /Read failed/)
    assert.match(
      items[2].textContent ?? "",
      /Original event details unavailable/
    )
  } finally {
    await act(async () => root.unmount())
    dom.window.close()
    for (const [key, original] of originals) {
      if (original) Object.defineProperty(globalThis, key, original)
      else Reflect.deleteProperty(globalThis, key)
    }
  }
})
