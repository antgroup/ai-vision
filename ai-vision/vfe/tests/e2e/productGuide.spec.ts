import { expect, test, type Page, type Route } from "@playwright/test"
import {
  guideFixture,
  guideAgent,
  guideComparisonTraceId,
  guideCostScene,
  guideDemoSessionId,
  guideMemoryPolicy,
  guideMemorySpanId,
  guideMemoryTraceId,
  guideSkillSpanId,
  guideSkillTraceId,
  guideSpace,
  guideStart,
  guideSubagentSpanId,
  guideSubagentTraceId,
  guideThirdTraceId,
  guideTraceId,
  guideUnknownUsageSpanId,
  guideUnknownUsageTraceId,
  type FixtureState,
} from "./productGuide.fixtures"
import { guideStorageKey } from "../../src/components/product-guide/state"
import { uiText } from "./traceLabs.fixtures"

async function prepareGuide(
  page: Page,
  overrides: Partial<FixtureState> = {},
  language: string | null = "zh-CN",
  start = guideStart
) {
  const state: FixtureState = {
    runs: 0,
    unexpected: [],
    guidePending: true,
    ...overrides,
  }
  const errors: string[] = []
  page.on("pageerror", (error) => {
    // Playwright's serviceWorkers: "block" init script runs in sandboxed
    // iframes (AVA local analysis and static HTML preview) without allow-same-origin.
    if (
      /Failed to read the 'serviceWorker' property from 'Navigator'/.test(
        error.message
      )
    )
      return
    errors.push(error.message)
  })
  await page.addInitScript((language) => {
    try {
      if (language) localStorage.setItem("language", language)
      else localStorage.removeItem("language")
      localStorage.setItem("vite-ui-theme", "light")
    } catch {
      /* Sandbox frames have no storage. */
    }
  }, language)
  await page.route("**/api/**", async (route) => {
    const request = route.request()
    const result = guideFixture(
      new URL(request.url()).pathname,
      request.method(),
      request.postData() ? request.postDataJSON() : null,
      state,
      new URL(request.url()).searchParams
    )
    await route.fulfill({ status: result.status, json: result.body })
  })
  await page.goto(start)
  const text = (key: string) =>
    uiText(language ?? "en-US", "productGuide." + key)
  const card = page.locator(".product-guide-card")
  return { state, errors, text, card }
}

async function openLangfuseEdit(page: Page, savedFramework = "langchain") {
  const { state } = await prepareGuide(
    page,
    { guidePending: false, savedFramework },
    "en-US",
    `/access/langfuse-onboarding?spaceId=${guideSpace}&agent_uuid=${guideAgent}`
  )
  const toggle = page.getByRole("button", {
    name: "Already using Langfuse tracing",
  })
  const framework = page.getByRole("button", { name: "LangChain", exact: true })
  const install = page
    .locator("pre")
    .filter({ hasText: "pip install langfuse langchain-openai" })
  const verify = page.getByRole("button", {
    name: "Verify this Trace",
    exact: true,
  })
  const saveHint = page.getByText(uiText("en-US", "agentAccess.saveSetupHint"))
  await page
    .getByRole("textbox", { name: "Trace ID for this request" })
    .fill(guideTraceId)
  return { state, toggle, framework, install, verify, saveHint }
}

test("Langfuse edit restores and saves the previous guide after verification refreshes the project", async ({
  page,
}) => {
  const { state, toggle, framework, install, verify, saveHint } =
    await openLangfuseEdit(page)
  async function verifyAndRefresh() {
    const refreshed = page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname ===
          `/api/v2/spaces/${guideSpace}/agents` &&
        response.request().method() === "GET"
    )
    await verify.click()
    await refreshed
    await expect(saveHint).toHaveCount(0)
  }

  await expect(install).toBeVisible()
  await toggle.click()
  await expect(install).toHaveCount(0)
  await expect(saveHint).toBeVisible()
  await verifyAndRefresh()
  expect(state.savedFramework).toBeNull()

  await toggle.click()
  await expect(framework).toHaveAttribute("aria-pressed", "true")
  await expect(install).toBeVisible()
  await expect(saveHint).toBeVisible()
  await verifyAndRefresh()
  expect(state.savedFramework).toBe("langchain")
  expect(state.markWrites).toBe(2)
})

test("Langfuse edit can save the restored legacy framework before the first refresh completes", async ({
  page,
}) => {
  const { state, toggle, framework, install, verify, saveHint } =
    await openLangfuseEdit(page, "LangChain")
  await expect(framework).toHaveAttribute("aria-pressed", "true")
  let delayedRefresh: Route | undefined
  await page.route(
    `**/api/v2/spaces/${guideSpace}/agents`,
    (route) => {
      delayedRefresh = route
    },
    { times: 1 }
  )
  try {
    await toggle.click()
    await verify.click()
    await expect.poll(() => Boolean(delayedRefresh)).toBe(true)
    expect(state.savedFramework).toBeNull()
    await toggle.click()
    await expect(install).toBeVisible()
    await expect(saveHint).toBeVisible()
    await verify.click()
    await expect.poll(() => state.savedFramework).toBe("langchain")
    await expect(saveHint).toHaveCount(0)
  } finally {
    await delayedRefresh?.fallback()
  }
  await page.reload()
  await expect(framework).toHaveAttribute("aria-pressed", "true")
})

test("verifying after undoing a Langfuse edit preserves another tab's saved choice", async ({
  page,
}) => {
  const { state, toggle, verify, saveHint } = await openLangfuseEdit(page)
  await toggle.click()
  await toggle.click()
  await expect(saveHint).toHaveCount(0)
  state.savedFramework = null // Another tab saved existing tracing.
  const write = page.waitForRequest((request) =>
    request.url().endsWith("/mark-connected")
  )
  await verify.click()
  expect((await write).postDataJSON()).toEqual({})
  await expect.poll(() => state.markWrites).toBe(1)
  await expect(toggle).toHaveAttribute("aria-pressed", "true")
})

const secondAgentName = "Second test Agent"
const secondAgentUuid = "22222222-2222-4222-8222-222222222222"

async function switchToSecondAgent(page: Page) {
  await page
    .getByRole("button", {
      name: `${uiText("zh-CN", "agent.selectAgent")}: EZsell（测试响应）`,
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem")
    .filter({ has: page.getByText(secondAgentName, { exact: true }) })
    .click()
  await expect(page).toHaveURL(
    (url) => url.searchParams.get("agent_uuid") === secondAgentUuid
  )
}

test.describe("first-use locale selection", () => {
  test.use({ locale: "en-GB" })
  for (const [saved, expected] of [
    [null, "en-US"],
    ["ja-JP", "ja-JP"],
  ] as const) {
    test(`browser en-GB with ${saved ?? "no saved preference"} requests the ${expected} demo`, async ({
      page,
    }) => {
      const { state, card, text, errors } = await prepareGuide(
        page,
        { noAgent: true, empty: true },
        saved
      )
      const entry = uiText(expected, "productGuide.demo.entry")
      await page.getByRole("button", { name: entry, exact: true }).click()
      const consent = page.getByRole("dialog", { name: entry })
      await consent
        .getByRole("button", {
          name: uiText(expected, "productGuide.demo.confirm"),
          exact: true,
        })
        .click()
      await expect
        .poll(() => state.demoWrites)
        .toEqual([{ consent: true, language: expected }])
      await expect(consent).toHaveCount(0)
      await expect(card).toContainText(text("steps.scope"))
      await expect(page.locator("html")).toHaveAttribute("lang", expected)
      expect(state.unexpected).toEqual([])
      expect(errors).toEqual([])
    })
  }
})

test("returning users can open the scenario picker from the phone-sized header", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 680 })
  const { state, text } = await prepareGuide(
    page,
    { noAgent: true, empty: true, guidePending: false },
    "en-US"
  )
  const trigger = page.getByRole("button", {
    name: text("demo.headerEntry"),
    exact: true,
  })
  await expect(page.locator(".product-guide-offer")).toHaveCount(0)
  await expect(trigger).toBeVisible()
  await trigger.click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await expect(picker.getByRole("radio")).toHaveCount(9)
  await expect(
    picker.getByRole("radio", { name: text("demo.scenarios.guided.title") })
  ).toBeChecked()
  const memoryTitle = text("demo.scenarios.memory.title")
  await picker.getByText(memoryTitle, { exact: true }).click()
  await expect(picker.getByRole("radio", { name: memoryTitle })).toBeChecked()
  await expect(
    picker.getByRole("button", { name: text("demo.confirm") })
  ).toBeInViewport()
  const bounds = await picker.boundingBox()
  expect(bounds?.width).toBeLessThan(390)
  await picker
    .getByRole("button", { name: uiText("en-US", "common.cancel") })
    .click()
  await expect(trigger).toBeFocused()
  expect(state.demoWrites).toBeUndefined()
})

test("the phone header leaves room for the active Space and demo Agent", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 680 })
  const { text } = await prepareGuide(
    page,
    {
      guidePending: false,
      demoWrites: [{ consent: true, language: "en-US" }],
    },
    "en-US"
  )
  const header = page.locator('header[data-product-guide="scope"]')
  await expect(
    header.getByRole("button", { name: text("demo.headerEntry"), exact: true })
  ).toBeInViewport()
  await expect(header.locator('[data-product-guide="demo-data"]')).toBeVisible()

  const labels = header.locator('button[aria-haspopup="menu"][title] .truncate')
  await expect(labels).toHaveCount(2)
  expect(
    await labels.evaluateAll((elements) =>
      elements.map((label) => {
        const button = label.closest("button")!
        const bounds = button.getBoundingClientRect()
        return (
          label.getBoundingClientRect().width >= 24 &&
          [...button.querySelectorAll("svg")].every((icon) => {
            const { left, right } = icon.getBoundingClientRect()
            return left >= bounds.left && right <= bounds.right
          })
        )
      })
    )
  ).toEqual([true, true])
})

const quickScenarios = [
  ["session", { view: "session", sessionId: guideDemoSessionId }],
  ["mcp", { traceId: guideTraceId, focus_span: "3333333333333333" }],
  ["skill", { traceId: guideSkillTraceId, focus_span: guideSkillSpanId }],
  ["decision", { traceId: guideThirdTraceId, focus_span: "2222222222222222" }],
  ["memory", { traceId: guideMemoryTraceId, focus_span: guideMemorySpanId }],
] as const
for (const [scenario, target] of quickScenarios) {
  test(`the ${scenario} scenario opens its exact evidence after consent`, async ({
    page,
  }) => {
    const { state, card, errors, text } = await prepareGuide(page, {
      guidePending: false,
    })
    await page
      .getByRole("button", { name: text("demo.headerEntry"), exact: true })
      .click()
    const picker = page.getByRole("dialog", { name: text("demo.entry") })
    await picker
      .getByText(text(`demo.scenarios.${scenario}.title`), { exact: true })
      .click()
    await expect(
      picker.getByRole("radio", {
        name: text(`demo.scenarios.${scenario}.title`),
      })
    ).toBeChecked()
    expect(state.demoWrites).toBeUndefined()
    await picker
      .getByRole("button", { name: text("demo.confirm"), exact: true })
      .click()
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/trace" &&
        url.searchParams.get("spaceId") === guideSpace &&
        url.searchParams.get("agent_uuid") === guideAgent &&
        url.searchParams.get("range") === "24h" &&
        Object.entries(target).every(
          ([key, value]) => url.searchParams.get(key) === value
        )
    )
    const detail = page.getByTestId(
      scenario === "session" ? "native-session-detail" : "native-trace-detail"
    )
    await expect(detail.locator('[data-product-guide="demo-data"]')).toHaveText(
      text("demo.dataBadge")
    )
    if (scenario === "memory") {
      const run = page.locator("[data-powercontext-run]")
      await expect(run).toBeVisible()
      await expect(run).toContainText(guideMemoryPolicy)
      await expect(run.locator("[data-powercontext-run-hits]")).toBeVisible()
    }
    if (scenario === "skill") {
      await expect(card).toContainText(text("steps.skillShortfall"))
      await expect(detail.getByText("shortfall_gib")).toBeInViewport()
      await card
        .getByRole("button", { name: text("actions.finish"), exact: true })
        .click()
    }
    await expect(card).toHaveCount(0)
    expect(state.demoWrites).toEqual([{ consent: true, language: "zh-CN" }])
    expect(errors).toEqual([])
  })
}

test("a busy demo import retries while keeping the selected direct scene", async ({
  page,
}) => {
  const { state, text, errors } = await prepareGuide(page, {
    guidePending: false,
    noAgent: true,
    empty: true,
    demoPostBusy: true,
  })
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  const choice = picker.getByRole("radio", {
    name: text("demo.scenarios.memory.title"),
    exact: true,
  })
  await picker
    .getByText(text("demo.scenarios.memory.title"), { exact: true })
    .click()
  const firstResponse = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname ===
        `/api/v1/spaces/${guideSpace}/onboarding/demo` &&
      response.status() === 429
  )
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await firstResponse
  await expect(picker.getByRole("status")).toHaveText(text("demo.working"))
  await expect(choice).toBeChecked()
  await expect(choice).toBeDisabled()
  await expect(picker.getByRole("alert")).toHaveCount(0)
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-selected",
    guideMemorySpanId
  )
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("traceId") === guideMemoryTraceId &&
      url.searchParams.get("agent_uuid") === guideAgent &&
      url.searchParams.get("range") === "24h"
  )
  await expect(picker).toHaveCount(0)
  expect(state.demoPostAttempts).toEqual([
    { consent: true, language: "zh-CN" },
    { consent: true, language: "zh-CN" },
  ])
  expect(state.demoWrites).toEqual([{ consent: true, language: "zh-CN" }])
  expect(state.creates ?? 0).toBe(0)
  expect(state.keyWrites ?? 0).toBe(0)
  expect(errors).toEqual([])
})

test("an unavailable demo import waits for manual retry", async ({ page }) => {
  const { state, text, errors } = await prepareGuide(page, {
    guidePending: false,
    noAgent: true,
    empty: true,
    demoPostUnavailable: true,
  })
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.skill.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(picker.getByRole("alert")).toHaveText(text("demo.failed"))
  const retry = picker.getByRole("button", {
    name: text("demo.retry"),
    exact: true,
  })
  await expect(retry).toBeEnabled()
  expect(state.demoPostAttempts).toHaveLength(1)
  expect(state.demoWrites).toBeUndefined()

  state.demoPostUnavailable = false
  await retry.click()
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-selected",
    "5555555555555555"
  )
  expect(state.demoPostAttempts).toHaveLength(2)
  expect(state.demoWrites).toHaveLength(1)
  expect(errors).toEqual([])
})

test("the presenter can switch examples from an open Trace or session", async ({
  page,
}) => {
  const { state, text } = await prepareGuide(page, { guidePending: false })
  const launcherName = text("demo.headerEntry")
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  const trace = page.getByTestId("native-trace-detail")
  const session = page.getByTestId("native-session-detail")
  const choose = async (scene: string, action: "confirm" | "openScene") => {
    await picker
      .getByText(text(`demo.scenarios.${scene}.title`), { exact: true })
      .click()
    await picker
      .getByRole("button", { name: text(`demo.${action}`), exact: true })
      .click()
  }

  await page.getByRole("button", { name: launcherName, exact: true }).click()
  await choose("mcp", "confirm")
  await expect(trace).toHaveAttribute("data-guide-selected", "3333333333333333")
  const fromTrace = trace.getByRole("button", {
    name: launcherName,
    exact: true,
  })
  await fromTrace.press("Enter")
  await expect(picker).toBeVisible()
  await picker
    .getByRole("button", { name: uiText("zh-CN", "common.cancel") })
    .click()
  await expect(fromTrace).toBeFocused()
  expect(state.demoWrites).toHaveLength(1)

  await fromTrace.press("Enter")
  await choose("session", "openScene")
  await expect(session).toHaveAttribute("data-session-id", guideDemoSessionId)
  await session
    .getByRole("button", { name: launcherName, exact: true })
    .press("Enter")
  await choose("memory", "openScene")
  await expect(trace).toHaveAttribute("data-guide-selected", guideMemorySpanId)
  await expect(picker).toHaveCount(0)
  expect(state.demoWrites).toHaveLength(3)
})

async function reachList(page: Page, text: (key: string) => string) {
  await page.getByRole("button", { name: text("browse"), exact: true }).click()
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])
}
async function finishDashboard(
  page: Page,
  text: (key: string) => string,
  steps: string[]
) {
  for (const step of steps) {
    await expect(page.locator(".product-guide-card")).toContainText(
      text("steps." + step)
    )
    if (step === steps.at(-1)) break
    await page
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()
  }
  await page
    .getByRole("button", { name: text("actions.viewTraces"), exact: true })
    .click()
}
async function reachCheck(page: Page, text: (key: string) => string) {
  await reachList(page, text)
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await page.locator('[data-product-guide="open-check"]').click()
  await expect(
    page.locator('[data-product-guide="diagnosis"] select')
  ).toBeVisible()
}

async function expectSpotlightAround(page: Page, selector: string) {
  await expect
    .poll(() =>
      page.evaluate((selector) => {
        const target = document.querySelector(selector)
        const ring = document.querySelector(".product-guide-ring")
        if (!target || !ring) return { aligned: false, hit: false }

        const bounds = target.getBoundingClientRect()
        const highlight = ring.getBoundingClientRect()
        const center = document.elementFromPoint(
          bounds.x + bounds.width / 2,
          bounds.y + bounds.height / 2
        )
        return {
          aligned: (["left", "top", "right", "bottom"] as const).every(
            (edge) => Math.abs(highlight[edge] - bounds[edge]) <= 8
          ),
          hit: target.contains(center),
        }
      }, selector)
    )
    .toEqual({ aligned: true, hit: true })
}

test("the Trace comparison spotlight follows the MCP checkbox when the sidebar folds and unfolds", async ({
  page,
}) => {
  await page.setViewportSize({ width: 900, height: 844 })
  const { state, errors, text, card } = await prepareGuide(page, {
    demoWrites: [{ consent: true, language: "zh-CN" }],
    demoTraceReads: 2,
  })
  await page.evaluate(
    ({ key, traceId, comparisonTraceId }) => {
      localStorage.setItem(
        key,
        JSON.stringify({
          step: "compareCalls",
          status: "active",
          demo: {
            traceId,
            comparisonTraceId,
            ruleUuid: "rule-a",
            evidenceSpanId: "3333333333333333",
            mcpConfigSeen: true,
          },
        })
      )
    },
    {
      key: guideStorageKey("reviewer", guideSpace, guideAgent),
      traceId: guideTraceId,
      comparisonTraceId: guideComparisonTraceId,
    }
  )
  await page.goto(
    `${guideStart.replace("/dashboard", "/trace/compare")}&a=${guideComparisonTraceId}&b=${guideTraceId}`
  )
  await expect(card).toContainText(text("steps.compareCalls"))

  const mcp = '[data-product-guide="compare-mcp-toggle"]'
  const sidebarToggle = page.locator('button[data-sidebar="trigger"]')
  const gap = page.locator('[data-slot="sidebar-gap"]')
  await expect(sidebarToggle).toHaveAttribute("aria-expanded", "true")
  await expectSpotlightAround(page, mcp)
  for (const expanded of [false, true]) {
    await sidebarToggle.click()
    await expect(sidebarToggle).toHaveAttribute(
      "aria-expanded",
      String(expanded)
    )
    await expect
      .poll(() =>
        gap.evaluate((element, expanded) => {
          const isExpanded = element.getBoundingClientRect().width > 100
          return (
            isExpanded === expanded &&
            element
              .getAnimations()
              .every((item) => item.playState !== "running")
          )
        }, expanded)
      )
      .toBe(true)
    await expectSpotlightAround(page, mcp)
  }
  await page.locator(mcp).check()
  await expect(card).toContainText(text("steps.compareSelectCall"))
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("the mobile sidebar temporarily hides the page spotlight and restores it when closed", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 700 })
  const { state, errors, text, card } = await prepareGuide(page)
  await page.getByRole("button", { name: text("browse"), exact: true }).click()
  await expect(card).toContainText(text("steps.scope"))

  const scope = '[data-product-guide="scope"]'
  await expectSpotlightAround(page, scope)
  await page.locator('button[data-sidebar="trigger"]').click()
  const sheet = page.locator('[data-sidebar="sidebar"][data-mobile="true"]')
  await expect(sheet).toBeVisible()
  await expect(card).toBeHidden()
  await expect(page.locator(".product-guide-ring")).toBeHidden()

  await sheet
    .getByRole("button", {
      name: uiText("zh-CN", "nav.collapseSidebar"),
      exact: true,
    })
    .click()
  await expect(sheet).toBeHidden()
  await expect(card).toContainText(text("steps.scope"))
  await expectSpotlightAround(page, scope)
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("an existing account only starts the data-backed dashboard guide from Help", async ({
  page,
}) => {
  const { state, errors, text, card } = await prepareGuide(page, {
    guidePending: false,
  })
  await expect(page.locator('[data-product-guide="metrics"]')).toHaveAttribute(
    "data-guide-state",
    "ready"
  )
  await expect(page.locator(".product-guide-offer")).toHaveCount(0)
  await expect(card).toHaveCount(0)
  await page
    .getByRole("button", {
      name: uiText("zh-CN", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("dashboardAction"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.scope"))
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])
  expect(state.runs).toBe(0)
  expect(state.creates ?? 0).toBe(0)
  expect(state.keyWrites ?? 0).toBe(0)
  expect(state.guideUpdates).toBeUndefined()
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

for (const failure of ["empty", "metricsError"] as const) {
  test(`changing the time range to ${failure} blocks an active dashboard guide`, async ({
    page,
  }) => {
    const { state, errors, text, card } = await prepareGuide(page)
    await page
      .getByRole("button", { name: text("browse"), exact: true })
      .click()
    await page
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()
    await expect(card).toContainText(text("steps.overview"))
    state[failure] = true
    await page.goto(guideStart.replace("range=7d", "range=1d"))
    await expect(card).toContainText(
      text(failure === "empty" ? "steps.noTraceYet" : "steps.queryError"),
      { timeout: 15000 }
    )
    await expect(
      page.getByRole("button", { name: text("actions.next"), exact: true })
    ).toHaveCount(0)
    await expect(
      page.getByRole("button", {
        name: text("actions.viewTraces"),
        exact: true,
      })
    ).toHaveCount(0)
    expect(state.runs).toBe(0)
    expect(errors).toEqual([])
  })
}

for (const unavailable of [
  "dashboardSectionsEmpty",
  "dashboardSectionsError",
] as const) {
  test(`${unavailable} skips unavailable panels without claiming the Trace data is empty`, async ({
    page,
  }) => {
    const { state, errors, text } = await prepareGuide(page, {
      [unavailable]: true,
    })
    await expect(
      page.locator('[data-product-guide="dashboard-operations"]')
    ).toHaveAttribute(
      "data-guide-state",
      unavailable === "dashboardSectionsEmpty" ? "empty" : "error"
    )
    await page
      .getByRole("button", { name: text("browse"), exact: true })
      .click()
    await finishDashboard(
      page,
      text,
      unavailable === "dashboardSectionsEmpty"
        ? ["scope", "overview", "usage"]
        : ["scope", "overview", "usage", "trend"]
    )
    await expect(page.locator('[data-product-guide="trace-row"]')).toBeVisible()
    expect(state.runs).toBe(0)
    expect(errors).toEqual([])
  })
}

test("walkthrough uses real clicks and waits for a finished task AND complete record readback", async ({
  page,
}) => {
  const { state, errors, text, card } = await prepareGuide(page, {
    running: true,
    recordsMissing: true,
  })
  await reachCheck(page, text)
  expect(state.runs).toBe(0)
  await page
    .locator('[data-product-guide="diagnosis"] select')
    .selectOption("rule-a")
  await page
    .locator('[data-product-guide="diagnosis"]')
    .getByRole("button", {
      name: uiText("zh-CN", "diagnose.quick.run"),
      exact: true,
    })
    .click()
  await expect.poll(() => state.runs).toBe(1)
  await expect(card).not.toContainText(text("steps.result"))
  state.running = false
  await expect(page.locator('[data-product-guide="diagnosis"]')).toContainText(
    uiText("zh-CN", "diagnose.quick.recordsWaiting"),
    { timeout: 10000 }
  )
  await expect(card).not.toContainText(text("steps.result"))
  state.recordsMissing = false
  await expect(card).toContainText(text("steps.result"), { timeout: 10000 })
  await page
    .getByRole("button", { name: text("actions.finish"), exact: true })
    .click()
  await expect(card).toHaveCount(0)
  expect(
    await page.evaluate(() =>
      Object.entries(localStorage)
        .filter(([key]) => key.startsWith("ai-vision:product-guide:"))
        .map(([, value]) => JSON.parse(value).status)
    )
  ).toEqual(["completed"])
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("Escape pauses without closing the trace; reload and Help resume without marking completion", async ({
  page,
}) => {
  // A drawer can register its document capture listener before the guide card.
  await page.addInitScript(() => {
    document.addEventListener(
      "keydown",
      (event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          document.documentElement.dataset.unhandledEscape = "true"
        }
      },
      true
    )
  })
  const { state, errors, text, card } = await prepareGuide(page)
  await reachList(page, text)
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await expect(card).toContainText(uiText("zh-CN", "diagnose.quick.open"))
  const trace = page.getByTestId("native-trace-detail")
  await page.keyboard.press("Escape")
  await expect(card).toHaveCount(0)
  await expect(trace).toHaveAttribute("data-state", "open")
  await expect(page.locator("html")).not.toHaveAttribute(
    "data-unhandled-escape",
    "true"
  )
  await page.reload()
  await expect(trace).toHaveAttribute("data-state", "open")
  await expect(card).toHaveCount(0)
  // The URL restores the open drawer. Close it while the guide is paused to access Help.
  await page.keyboard.press("Escape")
  await expect(trace).toHaveCount(0)
  await page
    .getByRole("button", {
      name: uiText("zh-CN", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("continue"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.traces"))
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await expect(card).toContainText(uiText("zh-CN", "diagnose.quick.open"))
  expect(state.runs).toBe(0)
  expect(errors).toEqual([])
})

for (const mode of ["error"] as const) {
  test(`${mode} is handled separately and never reports successful setup`, async ({
    page,
  }) => {
    const { state, errors, text, card } = await prepareGuide(page, {
      [mode]: true,
    })
    await reachList(page, text)
    await expect(card).toContainText(text("steps.queryError"), {
      timeout: 20000,
    })
    await expect(
      page.getByRole("button", { name: text("actions.finish"), exact: true })
    ).toHaveCount(0)
    expect(state.runs).toBe(0)
    expect(errors).toEqual([])
  })
}

test("no Agent starts at the existing access page; no project is created", async ({
  page,
}) => {
  const { state, errors, text, card } = await prepareGuide(page, {
    noAgent: true,
  })
  await page
    .getByRole("button", { name: text("connectAction"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.connect"))
  await page
    .getByRole("button", { name: text("actions.openAccess"), exact: true })
    .click()
  await expect(page).toHaveURL(/\/access\?/)
  await expect(card).toContainText(text("steps.openMarket"))
  expect(state.runs).toBe(0)
  expect(errors).toEqual([])
})

for (const [language, width, theme] of [
  ["zh-CN", 1440, "light"],
  ["en-US", 1440, "dark"],
  ["ja-JP", 390, "light"],
  ["zh-CN", 320, "light"],
] as const) {
  test(`${language} ${theme} at ${width}px keeps the guide visible and operable`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 1000 })
    const { state, errors, text, card } = await prepareGuide(page, {}, language)
    if (theme === "dark")
      await page.evaluate(() => document.documentElement.classList.add("dark"))
    await reachList(page, text)
    await expect(card).toContainText(text("steps.traces"))
    const box = await card.boundingBox()
    expect(box!.x).toBeGreaterThanOrEqual(0)
    expect(box!.x + box!.width).toBeLessThanOrEqual(width)
    expect(box!.y + box!.height).toBeLessThanOrEqual(1000)
    await page.screenshot({
      path: `test-results/guide-${language}-${width}-${theme}.png`,
    })
    await page.getByRole("button", { name: text("pause"), exact: true }).click()
    await expect(card).toHaveCount(0)
    expect(state.runs).toBe(0)
    expect(errors).toEqual([])
  })
}

test("a read-only viewer keeps progress and receives an accurate check-unavailable message", async ({
  page,
}) => {
  const { state, errors, text, card } = await prepareGuide(page, {
    denied: true,
  })
  await reachList(page, text)
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await page.locator('[data-product-guide="open-check"]').click()
  await expect(card).toContainText(text("steps.checkUnavailable"))
  await expect(
    page.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)
  expect(state.runs).toBe(0)
  expect(errors).toEqual([])
})

async function reachVerification(
  page: Page,
  text: (key: string) => string,
  language: string,
  create = false
) {
  await page
    .getByRole("button", { name: text("connectAction"), exact: true })
    .click()
  await expect(page.locator(".product-guide-card")).toContainText(
    text("steps.connect")
  )
  await page.locator('[data-product-guide="access"]').click()
  await expect(page.locator(".product-guide-card")).toContainText(
    text("steps.openMarket")
  )
  await page.locator('[data-product-guide="agent-market-tab"]').click()
  await expect(page.locator(".product-guide-card")).toContainText(
    text("steps.chooseAgent")
  )
  await page.getByTestId("langfuse-compatible-market-card-guide").click()
  await expect(page.locator(".product-guide-card")).toContainText(
    text("steps.framework")
  )
  await page
    .locator('[data-product-guide="onboarding-framework"]')
    .getByRole("button", { name: "LangChain", exact: true })
    .click()
  await page
    .getByRole("button", { name: text("actions.application"), exact: true })
    .click()
  const project = page.locator('[data-product-guide="onboarding-project"]')
  if (create) {
    await project
      .locator('input[maxlength="128"]')
      .fill("Local connection test")
    await project
      .getByRole("button", {
        name: uiText(language, "langfuseOnboarding.createApplication"),
        exact: true,
      })
      .click()
  } else {
    await project.getByRole("combobox").click()
    await page.getByRole("option", { name: /EZsell/ }).click()
  }
  await expect(page.locator(".product-guide-card")).toContainText(
    text("steps.application")
  )
  await page
    .getByRole("button", { name: text("actions.configure"), exact: true })
    .click()
  await expect(page.locator(".product-guide-card")).toContainText(
    text("steps.configure")
  )
  await page
    .getByRole("button", { name: text("actions.verify"), exact: true })
    .click()
  await expect(
    page.locator('[data-product-guide="onboarding-verification"]')
  ).toBeVisible()
}

for (const language of ["zh-CN", "en-US", "ja-JP"]) {
  test(`${language}: first-use connection is guided and data instructions wait for verified readback`, async ({
    page,
  }) => {
    const { state, errors, text, card } = await prepareGuide(
      page,
      { empty: true },
      language
    )
    await expect(
      page.locator('[data-product-guide="metrics"]')
    ).toHaveAttribute("data-guide-state", "empty")
    await expect(
      page.getByRole("button", { name: text("browse"), exact: true })
    ).toHaveCount(0)
    await reachVerification(page, text, language)
    expect(state.creates ?? 0).toBe(0)
    expect(state.keyWrites ?? 0).toBe(0)
    expect(state.markWrites ?? 0).toBe(0)
    await expect(
      page.getByRole("button", {
        name: text("actions.viewDashboard"),
        exact: true,
      })
    ).toHaveCount(0)
    state.empty = false // Simulate a first arriving trace; this is not a live ingest test.
    await page
      .getByRole("textbox", {
        name: uiText(language, "frameworkOnboarding.traceId"),
        exact: true,
      })
      .fill("a1111111111111111111111111111111")
    await page
      .getByRole("button", {
        name: uiText(language, "frameworkOnboarding.verify"),
        exact: true,
      })
      .click()
    await expect(card).toContainText(text("steps.connected"))
    expect(state.markWrites).toBe(1)
    await page.screenshot({
      path: `test-results/connection-${language}-verified.png`,
    })
    await page
      .getByRole("button", { name: text("actions.viewDashboard"), exact: true })
      .click()
    await expect(card).toContainText(text("steps.overview"))
    await expect(
      page.locator('[data-product-guide="metrics"]')
    ).toHaveAttribute("data-guide-state", "ready")
    await finishDashboard(page, text, [
      "overview",
      "usage",
      "trend",
      "operations",
    ])
    await expect(page.locator('[data-product-guide="trace-row"]')).toBeVisible()
    await expect(page).toHaveURL(
      /agent_uuid=11111111-1111-4111-8111-111111111111/
    )
    expect(state.runs).toBe(0)
    expect(state.unexpected).toEqual([])
    expect(errors).toEqual([])
  })
}

test("creating the first Agent keeps the setup form and connection progress mounted", async ({
  page,
}) => {
  const { state, errors, text, card } = await prepareGuide(page, {
    noAgent: true,
    empty: true,
  })
  await reachVerification(page, text, "zh-CN", true)
  expect(state.creates).toBe(1)
  await expect(card).toContainText(
    uiText("zh-CN", "frameworkOnboarding.verify")
  )
  await page
    .getByRole("textbox", {
      name: uiText("zh-CN", "frameworkOnboarding.traceId"),
      exact: true,
    })
    .fill("a1111111111111111111111111111111")
  state.empty = false
  await page
    .getByRole("button", {
      name: uiText("zh-CN", "frameworkOnboarding.verify"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(text("steps.connected"))
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

for (const failure of ["detailError", "partialTrace"] as const) {
  test(`connection ${failure} never unlocks the data walkthrough`, async ({
    page,
  }) => {
    const { state, errors, text, card } = await prepareGuide(page, {
      empty: true,
      [failure]: true,
    })
    await reachVerification(page, text, "zh-CN")
    await page
      .getByRole("textbox", {
        name: uiText("zh-CN", "frameworkOnboarding.traceId"),
        exact: true,
      })
      .fill("a1111111111111111111111111111111")
    await page
      .getByRole("button", {
        name: uiText("zh-CN", "frameworkOnboarding.verify"),
        exact: true,
      })
      .click()
    await expect(card).toContainText(
      text(
        failure === "detailError"
          ? "steps.verificationError"
          : "steps.verificationIncomplete"
      )
    )
    await expect(
      page.getByRole("button", {
        name: text("actions.viewDashboard"),
        exact: true,
      })
    ).toHaveCount(0)
    expect(state.runs).toBe(0)
    expect(errors).toEqual([])
  })
}

test("skipping a new account's welcome persists across Agents and reload, and Help can still start it", async ({
  page,
}) => {
  const { state, text, card, errors } = await prepareGuide(page, {
    empty: true,
    secondApp: secondAgentName,
  })
  const offer = page.locator(".product-guide-offer")
  await expect(offer).toBeVisible()
  await expect(offer).toContainText(text("demo.welcome"))
  await expect(
    offer.getByRole("button", { name: text("browse"), exact: true })
  ).toHaveCount(0)
  await offer
    .getByRole("button", { name: text("skip"), exact: true })
    .filter({ hasText: text("skip") })
    .click()
  await expect
    .poll(() => state.guideUpdates)
    .toEqual([{ product_guide_pending: false }])
  await expect(offer).toHaveCount(0)
  await expect(card).toHaveCount(0)
  await expect(page).toHaveURL(/\/dashboard\?/)

  await switchToSecondAgent(page)
  await expect(offer).toHaveCount(0)

  // Read back the fixture account's saved preference without any browser data.
  await page.evaluate(() => localStorage.clear())
  await page.reload()
  const help = page.getByRole("button", {
    name: uiText("zh-CN", "about.helpMenu"),
    exact: true,
  })
  await expect(help).toBeVisible()
  await expect(offer).toHaveCount(0)
  await help.click()
  await page.getByRole("menuitem", { name: text("title"), exact: true }).click()
  await expect(card).toContainText(text("steps.connect"))

  expect(state.runs).toBe(0)
  expect(state.creates ?? 0).toBe(0)
  expect(state.demoWrites).toBeUndefined()
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("a failed welcome skip can be retried", async ({ page }) => {
  const { state, text, errors } = await prepareGuide(page, {
    noAgent: true,
    guideUpdateError: true,
  })
  const offer = page.locator(".product-guide-offer")
  const skip = offer
    .getByRole("button", { name: text("skip"), exact: true })
    .filter({ hasText: text("skip") })
  const failed = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/v1/user/me" &&
      response.request().method() === "PATCH" &&
      response.status() === 503
  )
  await skip.click()
  await failed
  await expect(skip).toBeEnabled()
  expect(state.guidePending).toBe(true)
  state.guideUpdateError = false
  await skip.click()
  await expect(offer).toHaveCount(0)
  expect(state.guideUpdates).toEqual([
    { product_guide_pending: false },
    { product_guide_pending: false },
  ])
  expect(state.guidePending).toBe(false)
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("skipping an active walkthrough leaves a fresh start in Help", async ({
  page,
}) => {
  const { state, text, card, errors } = await prepareGuide(page, {
    secondApp: secondAgentName,
  })
  await page
    .getByRole("button", { name: text("connectAction"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.connect"))
  await expect(
    card.getByRole("button", { name: text("pause"), exact: true })
  ).toBeVisible()
  const otherUserKey = guideStorageKey("other-user", guideSpace, guideAgent)
  const activeProgress = JSON.stringify({ step: "scope", status: "active" })
  // Connecting a first Agent can leave a copy of active progress in the earlier scope.
  await page.evaluate(
    ({ keys, activeProgress }) => {
      for (const key of keys) localStorage.setItem(key, activeProgress)
    },
    {
      keys: [
        guideStorageKey("reviewer", guideSpace, secondAgentUuid),
        otherUserKey,
      ],
      activeProgress,
    }
  )
  await card
    .getByRole("button", { name: text("skip"), exact: true })
    .filter({ hasText: text("skip") })
    .click()
  await expect(card).toHaveCount(0)
  await switchToSecondAgent(page)
  await expect(card).toHaveCount(0)
  expect(
    await page.evaluate((key) => localStorage.getItem(key), otherUserKey)
  ).toBe(activeProgress)
  await page.reload()
  await page
    .getByRole("button", {
      name: uiText("zh-CN", "about.helpMenu"),
      exact: true,
    })
    .click()
  await expect(page.locator(".product-guide-offer")).toHaveCount(0)
  await expect(card).toHaveCount(0)
  await expect(
    page.getByRole("menuitem", { name: text("continue"), exact: true })
  ).toHaveCount(0)
  await page.getByRole("menuitem", { name: text("title"), exact: true }).click()
  await expect(card).toContainText(text("steps.connect"))
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("demo consent, MCP config readback, diagnosis evidence and comparison require real user actions", async ({
  page,
}) => {
  test.setTimeout(90_000)
  const { state, text, card, errors } = await prepareGuide(page, {
    noAgent: true,
    empty: true,
    partialTrace: true,
    comparisonPartial: true,
    demoReadThrottled: true,
    mcpConfigError: true,
  })
  const entry = page.getByRole("button", { name: "用示例体验", exact: true })
  await entry.click()
  const consent = page.getByRole("dialog", { name: "用示例体验" })
  await expect(consent).toBeVisible()
  expect(state.demoWrites).toBeUndefined()
  await consent.getByRole("button", { name: "取消", exact: true }).click()
  await expect(consent).toHaveCount(0)
  expect(state.demoWrites).toBeUndefined()
  await entry.click()
  await consent.getByRole("button", { name: "创建并导入", exact: true }).click()
  await expect.poll(() => state.demoTraceReads).toBeGreaterThan(2)
  expect(state.demoWrites).toEqual([{ consent: true, language: "zh-CN" }])
  await expect(consent).toBeVisible()
  await expect(card).toHaveCount(0)
  state.partialTrace = false
  await expect.poll(() => state.comparisonTraceReads).toBeGreaterThan(0)
  await expect(consent).toBeVisible()
  await expect(card).toHaveCount(0)
  state.comparisonPartial = false
  await expect(consent).toHaveCount(0)
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])
  const hiddenSummary = await page.addStyleTag({
    content: '[data-product-guide="mcp-summary"] { visibility: hidden; }',
  })
  await page.locator('[data-product-guide="trace-row"]').click()
  const mcp = page.locator('[data-product-guide="mcp-summary"]')
  await expect(card).toContainText(text("steps.avaExerciseOpen"))
  await card
    .getByRole("button", { name: text("actions.skipExercise"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.enhanced"))
  await expect(mcp).toBeHidden()
  await hiddenSummary.evaluate((style) => style.remove())
  await expect(mcp).toBeVisible()
  const contentModes = page
    .getByTestId("trace-content-modes")
    .filter({ visible: true })
  await contentModes
    .getByRole("button", {
      name: uiText("zh-CN", "traceView.raw"),
      exact: true,
    })
    .click()
  await expect(card).toContainText("切换到「增强」查看 MCP 服务和调用。")
  await page
    .locator('[data-product-guide="trace-mode-enhanced"]')
    .filter({ visible: true })
    .click()
  await expect(card).toContainText(text("steps.enhanced"))
  await mcp.getByRole("row").filter({ hasText: "storage_policy" }).click()
  await expect(card).toContainText(text("steps.enhancedCall"))
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-selected",
    "3333333333333333"
  )
  await expect(page.locator('[data-product-guide="mcp-span"]')).toBeVisible()
  await card.getByRole("button", { name: text("actions.importConfig") }).click()
  await page.locator('[data-product-guide="mcp-config-open"]').click()
  const config = page.locator('[data-product-guide="mcp-config"]')
  await expect(config).toHaveAttribute("data-guide-state", "error", {
    timeout: 15000,
  })
  await expect(card).toContainText(text("steps.mcpConfigError"))
  await expect(
    config.getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.open"),
      exact: true,
    })
  ).toHaveCount(0)
  await expect(
    card.getByRole("button", { name: text("actions.backToCall"), exact: true })
  ).toHaveCount(0)
  state.mcpConfigError = false
  await config
    .getByRole("button", { name: uiText("zh-CN", "common.retry"), exact: true })
    .click()
  await expect(config).toHaveAttribute("data-guide-state", "empty")
  await config
    .getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.open"),
      exact: true,
    })
    .click()
  const importer = page.locator('[data-product-guide="mcp-import"]')
  await expect(importer).toBeVisible()
  await expect(
    importer.getByRole("tab", {
      name: uiText("zh-CN", "labs.mcp.import.tabs.search"),
      exact: true,
    })
  ).toHaveAttribute("aria-selected", "true")
  expect(state.mcpConfigWrites).toBeUndefined()
  await importer
    .getByRole("button", {
      name: uiText("zh-CN", "common.cancel"),
      exact: true,
    })
    .click()
  await expect(importer).toHaveCount(0)
  expect(state.mcpConfigWrites).toBeUndefined()
  await config
    .getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.open"),
      exact: true,
    })
    .click()
  await importer
    .getByPlaceholder(
      uiText("zh-CN", "labs.mcp.import.registry.searchPlaceholder")
    )
    .fill("fetch")
  await importer
    .getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.registry.search"),
      exact: true,
    })
    .click()
  await importer
    .getByRole("article")
    .filter({ hasText: "Fetch (UI fixture)" })
    .getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.registry.configure"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(text("steps.mcpRegistryConfigure"))
  await expect(
    importer.getByRole("textbox", {
      name: uiText("zh-CN", "labs.mcp.import.registry.name"),
      exact: true,
    })
  ).toHaveValue("fetch")
  await importer
    .getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.registry.preview"),
      exact: true,
    })
    .click()
  await expect(importer.locator("textarea")).toHaveValue(/mcp-server-fetch/)
  await page.screenshot({
    path: "test-results/guide-demo-registry-preview.png",
  })
  expect(state.registrySearches).toEqual([
    { source: "official", query: "fetch" },
    { source: "mcpservers", query: "fetch" },
  ])
  expect(state.registryDetails).toEqual(["fixture/fetch"])
  state.mcpSaveError = true
  await importer.locator('[data-product-guide="mcp-import-save"]').click()
  await expect(importer.getByRole("alert")).toBeVisible()
  await expect(
    card.getByRole("button", { name: text("actions.backToCall"), exact: true })
  ).toHaveCount(0)
  expect(state.mcpConfigs ?? []).toEqual([])
  state.mcpSaveError = false
  await importer
    .getByRole("button", {
      name: uiText("zh-CN", "labs.mcp.import.save").replace("{{count}}", "1"),
      exact: true,
    })
    .click()
  await expect(importer).toHaveCount(0)
  await expect(config).toHaveAttribute("data-guide-state", "ready")
  await expect(config).toHaveAttribute("data-guide-server", "fetch")
  await expect(config).toContainText("mcp-server-fetch")
  await expect(card).toContainText(text("steps.mcpConfigReady"))
  expect(state.mcpConfigWrites).toHaveLength(2)
  expect(state.mcpConfigWrites![1][0]).toMatchObject({
    serverId: "fetch",
    transport: "stdio",
    command: "uvx",
    args: ["mcp-server-fetch"],
  })
  expect(
    state.mcpConfigs?.some((entry) => entry.serverId === "storage_policy")
  ).toBe(false)
  expect(state.mcpConfigReadbacks).toBeGreaterThan(0)
  expect(
    state.unexpected.filter(
      (request) => request.includes("/tools") && request.startsWith("POST")
    )
  ).toEqual([])
  await card
    .getByRole("button", { name: text("actions.backToCall"), exact: true })
    .click()
  await page.locator('[data-product-guide="open-check"]').click()
  await page
    .locator('[data-product-guide="diagnosis-select"]')
    .selectOption("rule-a")
  await page.locator('[data-product-guide="diagnosis-run"]').click()
  await expect.poll(() => state.runs).toBe(1)
  await expect(
    card.getByRole("button", { name: text("actions.finish") })
  ).toHaveCount(0)
  const completed = page.locator(
    '[data-product-guide="diagnosis"][data-guide-state="succeeded"]'
  )
  await completed.locator('[data-source-span="3333333333333333"]').click()
  await expect(
    page.locator('[data-product-guide="trace-list"]')
  ).toHaveAttribute("data-guide-diagnosis-source", "3333333333333333")
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-selected",
    "3333333333333333"
  )
  await card
    .getByRole("button", { name: text("actions.viewComparison"), exact: true })
    .click()
  await expect(page).toHaveURL(
    new RegExp(`a=${guideComparisonTraceId}&b=${guideTraceId}`)
  )
  await expect(
    page.locator('[data-product-guide="trace-comparison"]')
  ).toHaveAttribute("data-guide-state", "ready")
  await expect(card).toContainText(text("steps.compare"))
  const mcpToggle = page.locator('[data-product-guide="compare-mcp-toggle"]')
  const failedCall = page.locator(
    '[data-product-guide="compare-failed-call"][data-guide-side="B"][data-guide-span="3333333333333333"]'
  )
  await expect(mcpToggle).toBeChecked()
  await expect(failedCall).toBeVisible()
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)
  await card
    .getByRole("button", { name: text("actions.compareCalls"), exact: true })
    .click()
  await page.getByRole("button", { name: text("pause"), exact: true }).click()
  await expect(card).toHaveCount(0)
  await page.reload()
  await expect(card).toHaveCount(0)
  await page
    .getByRole("button", {
      name: uiText("zh-CN", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("continue"), exact: true })
    .click()
  await expect(mcpToggle).toBeChecked()
  await expect(card).toContainText(text("steps.compareSelectCall"))
  await mcpToggle.uncheck()
  await expect(failedCall).toHaveCount(0)
  await expect(card).toContainText(text("steps.compareCalls"))
  await mcpToggle.check()
  await expect(card).toContainText(text("steps.compareSelectCall"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)
  await failedCall.click()
  const comparisonEvidence = page.locator(
    '[data-product-guide="compare-call-evidence"][data-guide-side="B"]'
  )
  await expect(comparisonEvidence).toContainText("客户技术需求")
  await expect(card).toContainText(text("steps.compareEvidence"))
  await page.screenshot({
    path: "test-results/guide-demo-comparison-evidence.png",
  })
  await card
    .getByRole("button", {
      name: text("actions.viewQualityBoard"),
      exact: true,
    })
    .click()
  await expect(page).toHaveURL(
    /\/badcase\?.*view=overview.*job=job-a.*task=task-a/
  )
  await expect(card).toContainText(text("steps.qualityBoard"))
  await expect(page.locator("main").last()).toContainText(
    uiText("zh-CN", "diagnose.diagnoser.builtinNamesV3.tool_success")
  )
  const scoresBox = await page
    .locator('[data-quality-guide="scores"]')
    .first()
    .boundingBox()
  const ringBox = await page.locator(".product-guide-ring").boundingBox()
  expect(scoresBox).not.toBeNull()
  expect(ringBox).not.toBeNull()
  expect(Math.abs(ringBox!.y - (scoresBox!.y - 5))).toBeLessThan(12)
  expect(Math.abs(ringBox!.height - (scoresBox!.height + 10))).toBeLessThan(12)
  await expect(
    card.getByRole("button", {
      name: text("actions.openReleaseReview"),
      exact: true,
    })
  ).toBeVisible()
  await card
    .getByRole("button", { name: text("actions.finish"), exact: true })
    .click()
  await expect(card).toHaveCount(0)
  expect(state.submittedDiagnoser).toBe("rule-a")
  expect(state.creates ?? 0).toBe(0)
  expect(state.keyWrites ?? 0).toBe(0)
  await page.keyboard.press("Escape")
  await page
    .getByRole("button", { name: uiText("zh-CN", "about.helpMenu") })
    .click()
  await page.getByRole("menuitem", { name: "用示例体验" }).click()
  await expect(consent).toBeVisible()
  expect(state.demoWrites).toEqual([{ consent: true, language: "zh-CN" }])
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("the guide keeps Cancel reachable in the compact MCP import dialog", async ({
  page,
}, testInfo) => {
  const spanId = "3333333333333333"
  const { state, text, card, errors } = await prepareGuide(page, {
    demoWrites: [{ consent: true, language: "zh-CN" }],
    demoTraceReads: 2,
    guidePending: false,
  })
  await page.evaluate(
    ({ key, traceId, spanId }) => {
      localStorage.setItem(
        key,
        JSON.stringify({
          step: "mcpConfig",
          status: "active",
          demo: { traceId, ruleUuid: "rule-a", evidenceSpanId: spanId },
        })
      )
    },
    {
      key: guideStorageKey("reviewer", guideSpace, guideAgent),
      traceId: guideTraceId,
      spanId,
    }
  )
  await page.goto(
    `${guideStart.replace("/dashboard", "/trace")}&traceId=${guideTraceId}&focus_span=${spanId}`
  )
  await page.locator('[data-product-guide="mcp-config-open"]').click()
  const config = page.locator('[data-product-guide="mcp-config"]')
  await config
    .getByRole("button", { name: uiText("zh-CN", "labs.mcp.import.open") })
    .click()
  const importer = page.locator('[data-product-guide="mcp-import"]')
  await expect(card).toContainText(text("steps.mcpSearch"))
  await page.screenshot({
    path: testInfo.outputPath("guided-mcp-import.png"),
    animations: "disabled",
  })
  await importer
    .getByRole("button", {
      name: uiText("zh-CN", "common.cancel"),
      exact: true,
    })
    .click({ timeout: 3000 })
  await expect(importer).toHaveCount(0)
  await expect(config).toBeVisible()
  expect(state.mcpConfigWrites).toBeUndefined()
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("the guide keeps keyboard focus when MCP configuration fails and can continue to diagnosis", async ({
  page,
}) => {
  const { state, text, card, errors } = await prepareGuide(page, {
    noAgent: true,
    empty: true,
    mcpConfigError: true,
  })
  await page
    .getByRole("button", { name: text("demo.entry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(picker).toHaveCount(0)
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])
  // Trace details start reading the configuration before the drawer opens.
  const configResponse = Promise.withResolvers<void>()
  let configRequestHeld = false
  await page.route("**/labs/mcp/configs", async (route) => {
    configRequestHeld = true
    await configResponse.promise
    await route.fallback()
  })
  await page.locator('[data-product-guide="trace-row"]').click()
  await expect(card).toContainText(text("steps.avaExerciseOpen"))
  await card
    .getByRole("button", { name: text("actions.skipExercise"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.enhanced"))
  await page
    .locator('[data-product-guide="mcp-summary"]')
    .getByRole("row")
    .filter({ hasText: "storage_policy" })
    .click()
  await expect(card).toContainText(text("steps.enhancedCall"))
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-selected",
    "3333333333333333"
  )
  await expect(page.locator('[data-product-guide="mcp-span"]')).toBeVisible()
  await card
    .getByRole("button", { name: text("actions.importConfig"), exact: true })
    .click()
  const config = page.locator('[data-product-guide="mcp-config"]')
  const continueToDiagnosis = card.getByRole("button", {
    name: text("actions.continueToDiagnosis"),
    exact: true,
  })
  try {
    await page.locator('[data-product-guide="mcp-config-open"]').click()
    await expect.poll(() => configRequestHeld).toBe(true)
    await expect(card).toContainText(text("steps.mcpConfigLoading"))
    await continueToDiagnosis.focus()
    await expect(continueToDiagnosis).toBeFocused()
  } finally {
    configResponse.resolve()
  }
  await expect(card).toContainText(text("steps.mcpConfigError"))
  await expect(continueToDiagnosis).toBeFocused()
  await page.keyboard.press("Enter")

  await expect(config).toHaveCount(0)
  await page.locator('[data-product-guide="open-check"]').click()
  await expect(
    page.locator('[data-product-guide="diagnosis-select"]')
  ).toBeVisible()
  await expect(card).toContainText(text("steps.chooseDiagnoser"))
  expect(state.mcpConfigWrites).toBeUndefined()
  expect(state.runs).toBe(0)
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

for (const failure of ["comparisonDetailError", "comparisonPartial"] as const) {
  test(`a resumed demo with ${failure} cannot finish before both comparison traces load`, async ({
    page,
  }) => {
    const { state, text, card, errors } = await prepareGuide(page, {
      demoWrites: [{ consent: true, language: "zh-CN" }],
      demoTraceReads: 2,
      [failure]: true,
    })
    const key = guideStorageKey("reviewer", guideSpace, guideAgent)
    await page.evaluate(
      ({ key, traceId, comparisonTraceId }) => {
        localStorage.setItem(
          key,
          JSON.stringify({
            step: "compareCalls",
            status: "paused",
            demo: {
              traceId,
              comparisonTraceId,
              ruleUuid: "rule-a",
              evidenceSpanId: "3333333333333333",
              mcpConfigSeen: true,
            },
          })
        )
      },
      { key, traceId: guideTraceId, comparisonTraceId: guideComparisonTraceId }
    )
    await page.reload()
    await page
      .getByRole("button", {
        name: uiText("zh-CN", "about.helpMenu"),
        exact: true,
      })
      .click()
    await page
      .getByRole("menuitem", { name: text("continue"), exact: true })
      .click()
    await expect(page).toHaveURL(/\/trace\/compare\?/)
    await expect(card).toContainText(
      text(
        failure === "comparisonDetailError"
          ? "steps.queryError"
          : "steps.loading"
      )
    )
    await expect(
      card.getByRole("button", { name: text("actions.finish"), exact: true })
    ).toHaveCount(0)
    expect(
      await page.evaluate(
        (key) => JSON.parse(localStorage.getItem(key)!).status,
        key
      )
    ).toBe("active")
    expect(state.runs).toBe(0)
    expect(state.unexpected).toEqual([])
    expect(errors).toEqual([])
  })
}

test("a demo receipt cannot use the failed trace as its own healthy comparison", async ({
  page,
}) => {
  const { state, card, errors } = await prepareGuide(page, {
    noAgent: true,
    empty: true,
    invalidComparisonReceipt: true,
  })
  await page.getByRole("button", { name: "用示例体验", exact: true }).click()
  const consent = page.getByRole("dialog", { name: "用示例体验" })
  await consent.getByRole("button", { name: "创建并导入", exact: true }).click()
  await expect(consent.getByRole("alert")).toBeVisible()
  await expect(card).toHaveCount(0)
  expect(state.demoTraceReads ?? 0).toBe(0)
  expect(state.runs).toBe(0)
  expect(errors).toEqual([])
})

test("switching the picker to a rule cannot complete a previously submitted LLM run", async ({
  page,
}) => {
  const { state, text, card, errors } = await prepareGuide(page, {
    diagnoseModes: ["rule", "llm"],
  })
  await reachCheck(page, text)
  const picker = page.locator('[data-product-guide="diagnosis-select"]')
  await picker.selectOption("llm-a")
  await page.locator('[data-product-guide="diagnosis-run"]').click()
  await expect(
    page.locator('[data-product-guide="diagnosis-results"]')
  ).toBeVisible()
  expect(state.submittedDiagnoser).toBe("llm-a")
  await picker.selectOption("rule-a")
  await expect(card).toContainText(
    text("steps.run").replace(
      "{{action}}",
      uiText("zh-CN", "diagnose.quick.run")
    )
  )
  await expect(
    card.getByRole("button", { name: text("actions.finish") })
  ).toHaveCount(0)
  expect(state.runs).toBe(1)
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("switching Chinese to Japanese and English in the actual language menu retains the verification step", async ({
  page,
}) => {
  const { errors, text } = await prepareGuide(page, { empty: true })
  await reachVerification(page, text, "zh-CN")
  for (const [from, to, label] of [
    ["zh-CN", "ja-JP", "language.ja"],
    ["ja-JP", "en-US", "language.en"],
  ] as const) {
    await page.locator('[data-sidebar="footer"] button').last().click()
    await page
      .getByRole("menuitem", {
        name: uiText(from, "user.language"),
        exact: true,
      })
      .hover()
    await page
      .getByRole("menuitem", { name: uiText(from, label), exact: true })
      .click()
    await expect(page.locator(".product-guide-card")).toContainText(
      uiText(to, "productGuide.steps.verify").split("{{verifyAction}}")[0]
    )
    await expect(
      page.getByRole("button", {
        name: uiText(to, "frameworkOnboarding.verify"),
        exact: true,
      })
    ).toBeVisible()
    expect(
      await page.evaluate(() =>
        Object.entries(localStorage)
          .filter(([key]) => key.startsWith("ai-vision:product-guide:v3:"))
          .map(([, value]) => JSON.parse(value).step)
      )
    ).toEqual(["verify"])
  }
  expect(errors).toEqual([])
})

for (const language of ["zh-CN", "en-US", "ja-JP"] as const) {
  test(`scenario chooser balances card descriptions across widths in ${language}`, async ({
    page,
  }) => {
    const { text, errors } = await prepareGuide(
      page,
      { guidePending: false },
      language
    )
    await page
      .getByRole("button", { name: text("demo.headerEntry"), exact: true })
      .click()
    const picker = page.getByRole("dialog", { name: text("demo.entry") })
    await expect(picker.getByRole("radio")).toHaveCount(9)
    for (const width of [320, 390, 640, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 })
      const metrics = await picker.evaluate((dialog) => {
        const dialogRect = dialog.getBoundingClientRect()
        const balancedNodes = Array.from(
          dialog.querySelectorAll<HTMLElement>(
            '[id$="-title"], [id$="-description"]'
          )
        )
        const wraps = balancedNodes.map((el) => getComputedStyle(el).textWrap)
        const mcpDesc = dialog.querySelector<HTMLElement>(
          '[id$="-mcp-description"]'
        )
        const mcpStyle = mcpDesc ? getComputedStyle(mcpDesc) : null
        const mcpHeight = mcpDesc?.getBoundingClientRect().height ?? 0
        const mcpLineHeight = mcpStyle ? parseFloat(mcpStyle.lineHeight) : 0
        return {
          fitsViewport: dialogRect.width <= window.innerWidth,
          allBalanced: wraps.every((value) => value === "balance"),
          mcpSingleLine: mcpLineHeight > 0 && mcpHeight <= mcpLineHeight * 1.5,
        }
      })
      expect(metrics.fitsViewport, `${language}@${width}`).toBe(true)
      expect(metrics.allBalanced, `${language}@${width}`).toBe(true)
      if (language === "zh-CN") {
        expect(metrics.mcpSingleLine, `zh-CN mcp@${width}`).toBe(true)
      }
    }
    expect(errors).toEqual([])
  })

  test(`local Trace Assistant spend sequence and unknown usage work in ${language} without a model key`, async ({
    page,
  }) => {
    const { state, card, text, errors } = await prepareGuide(
      page,
      { guidePending: false },
      language
    )
    await page
      .getByRole("button", { name: text("demo.headerEntry"), exact: true })
      .click()
    const picker = page.getByRole("dialog", { name: text("demo.entry") })
    await picker
      .getByText(text("demo.scenarios.assistant.title"), { exact: true })
      .click()
    await picker
      .getByRole("button", { name: text("demo.confirm"), exact: true })
      .click()

    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/trace" &&
        url.searchParams.get("range") === "24h" &&
        url.searchParams.get("scene") === guideCostScene &&
        url.searchParams.get("demo_assistant") === "cost"
    )
    const costPanel = page.locator('[data-product-guide="assistant-cost"]')
    await expect(costPanel).toHaveAttribute("data-guide-state", "ready")
    const sceneMetrics = (state.metricsQueries ?? []).filter(
      (query) =>
        query.include_cost === "true" && query.filters?.includes(guideCostScene)
    )
    expect(sceneMetrics.length).toBeGreaterThanOrEqual(2)
    await expect(card).toContainText(text("steps.assistantTotals"))
    await page.getByTestId("page-scope").click()
    await expect(card).toContainText(text("steps.assistantCostTab"))
    await page.getByTestId("ask-cost").click()
    await expect(costPanel).toHaveAttribute("data-guide-state", "ready")
    await expect(card).toContainText(text("steps.assistantTotals"))
    await card
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()

    const prompts = page.getByTestId("aggregate-prompts")
    const askDrivers = uiText(language, "traceAssistant.costQA.askDrivers")
    const askByGrowth = uiText(language, "traceAssistant.costQA.askByGrowth")
    const askSavings = uiText(language, "traceAssistant.costQA.askSavings")

    await expect(card).toContainText(askDrivers)
    await prompts.getByRole("button", { name: askDrivers, exact: true }).click()
    await expect(page.getByTestId("aggregate-answer").last()).toContainText(
      "gpt-4o-mini"
    )

    await expect(card).toContainText(askByGrowth)
    await prompts
      .getByRole("button", { name: askByGrowth, exact: true })
      .click()
    await expect(page.getByTestId("aggregate-answer").last()).toContainText(
      "gpt-4.1-mini"
    )

    await expect(card).toContainText(askSavings)
    await prompts.getByRole("button", { name: askSavings, exact: true }).click()
    await expect(page.getByTestId("aggregate-answer").last()).toContainText(
      "0.0004656"
    )
    await expect(card).toContainText(text("steps.assistantDone"))

    await card
      .getByRole("button", {
        name: text("actions.openUnknownUsage"),
        exact: true,
      })
      .click()
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/trace" &&
        url.searchParams.get("range") === "7d" &&
        !url.searchParams.has("scene") &&
        url.searchParams.get("traceId") === guideUnknownUsageTraceId &&
        url.searchParams.get("focus_span") === guideUnknownUsageSpanId
    )
    const detail = page.getByTestId("native-trace-detail")
    await expect(detail).toHaveAttribute(
      "data-guide-selected",
      guideUnknownUsageSpanId
    )
    await expect(card).toContainText(text("steps.unknownUsage"))
    await card
      .getByRole("button", { name: text("actions.finish"), exact: true })
      .click()
    await expect(card).toHaveCount(0)
    expect(state.unexpected).toEqual([])
    expect(errors).toEqual([])
  })
}

test("Orion release readiness showcases subagent, SKILL.md, tool_approval, dual MCP, and Markdown/HTML previews", async ({
  page,
}) => {
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.subagent.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()

  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace" &&
      url.searchParams.get("traceId") === guideSubagentTraceId &&
      url.searchParams.get("focus_span") === guideSubagentSpanId
  )
  const detail = page.getByTestId("native-trace-detail")
  await expect(detail).toHaveAttribute("data-guide-state", "ready")
  await expect(detail).toHaveAttribute(
    "data-guide-selected",
    guideSubagentSpanId
  )
  await expect(card).toContainText(text("steps.subagentBranch"))
  await card
    .getByRole("button", { name: text("actions.next"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.subagentApproval"))
  await card
    .getByRole("button", { name: text("actions.next"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.subagentPreviews"))

  const tree = detail.getByTestId("trace-tree-results")
  await expect(tree).toContainText("capacity-checklist")
  await expect(tree).toContainText("capacity_registry.reserve_quota")
  await tree.getByText("Tool authorization check").click()
  await expect(detail).toContainText("Auto-approved")
  await expect(detail).toContainText("Confidence: High (94%)")
  await expect(detail).toContainText("reserve_quota")
  await tree.getByText("Draft the release readiness report").click()
  await detail
    .locator('[data-trace-document="markdown"]:visible')
    .first()
    .click()
  const mdDialog = page.getByRole("dialog", { name: /Markdown/i })
  await expect(mdDialog).toContainText("10 GiB/day × 30 days = 300 GiB")
  await mdDialog
    .getByRole("button", { name: uiText("en-US", "common.close") })
    .click()

  await tree.getByText("publish_status_page").click()
  await detail.locator('[data-trace-document="html"]:visible').first().click()
  const htmlDialog = page.getByRole("dialog", { name: /HTML/i })
  await expect(htmlDialog.locator("iframe")).toBeVisible()
  await expect(card).toHaveCount(0)
  await htmlDialog
    .getByRole("button", { name: uiText("en-US", "common.close") })
    .click()
  await expect(card).toContainText(text("steps.subagentPreviews"))

  await card
    .getByRole("button", {
      name: text("actions.openTraceAssistant"),
      exact: true,
    })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace" &&
      url.searchParams.get("scene") === guideCostScene &&
      url.searchParams.get("demo_assistant") === "cost"
  )
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("skillShortfall resumes retention-audit from both active returnToFlow and Help pause/resume", async ({
  page,
}) => {
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.skill.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()

  const detail = page.getByTestId("native-trace-detail")
  await expect(detail).toHaveAttribute("data-guide-state", "ready")
  await expect(detail).toHaveAttribute("data-guide-selected", guideSkillSpanId)
  await expect(card).toContainText(text("steps.skillShortfall"))

  // Closing the drawer while active shows returnToFlow; returning reopens retention-audit (not connect / demo.traceId).
  await detail
    .getByTestId("native-trace-header")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.returnToFlow"))
  await card
    .getByRole("button", { name: text("actions.return"), exact: true })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace" &&
      url.searchParams.get("traceId") === guideSkillTraceId &&
      url.searchParams.get("focus_span") === guideSkillSpanId
  )
  await expect(detail).toHaveAttribute("data-guide-selected", guideSkillSpanId)
  await expect(card).toContainText(text("steps.skillShortfall"))

  // Pausing, closing the drawer, and resuming from Help also reopens retention-audit.
  await card.getByRole("button", { name: text("pause"), exact: true }).click()
  await expect(card).toHaveCount(0)
  await detail
    .getByTestId("native-trace-header")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await page
    .getByRole("button", {
      name: uiText("en-US", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("continue"), exact: true })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace" &&
      url.searchParams.get("traceId") === guideSkillTraceId &&
      url.searchParams.get("focus_span") === guideSkillSpanId
  )
  await expect(detail).toHaveAttribute("data-guide-selected", guideSkillSpanId)
  await expect(card).toContainText(text("steps.skillShortfall"))
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

for (const language of ["zh-CN", "en-US", "ja-JP"] as const) {
  test(`Quality Board step highlights scores and localizes tool_success in ${language}`, async ({
    page,
  }) => {
    const key = guideStorageKey("reviewer", guideSpace, guideAgent)
    const qualityUrl = `/badcase?view=overview&spaceId=${guideSpace}&agent=langfuse&agent_uuid=${guideAgent}&job=job-a&task=task-a`
    await page.addInitScript(
      ({ storageKey, url, traceId }) => {
        try {
          localStorage.setItem(
            storageKey,
            JSON.stringify({
              step: "qualityBoard",
              status: "active",
              demo: {
                traceId,
                ruleUuid: "rule-a",
                qualityUrl: url,
                subagentTraceId: "e1111111111111111111111111111111",
                subagentSpanId: "a2a2a2a2a2a2a2a2",
              },
            })
          )
        } catch {
          /* Sandbox frames have no storage. */
        }
      },
      { storageKey: key, url: qualityUrl, traceId: guideTraceId }
    )
    const { state, card, text, errors } = await prepareGuide(
      page,
      { guidePending: false },
      language,
      qualityUrl
    )
    await expect(card).toContainText(text("steps.qualityBoard"))
    await expect(page.locator("main").last()).toContainText(
      uiText(language, "diagnose.diagnoser.builtinNamesV3.tool_success")
    )
    const scoresBox = await page
      .locator('[data-quality-guide="scores"]')
      .first()
      .boundingBox()
    const badcaseTabBox = await page
      .locator('[data-quality-guide="badcase-list"]')
      .first()
      .boundingBox()
    const ringBox = await page.locator(".product-guide-ring").boundingBox()
    expect(scoresBox).not.toBeNull()
    expect(badcaseTabBox).not.toBeNull()
    expect(ringBox).not.toBeNull()
    expect(Math.abs(ringBox!.y - (scoresBox!.y - 5))).toBeLessThan(12)
    expect(Math.abs(ringBox!.y - badcaseTabBox!.y)).toBeGreaterThan(40)
    expect(state.unexpected).toEqual([])
    expect(errors).toEqual([])
  })
}

test("switching from demo Trace Assistant to another Agent clears demo scene before the first query and preserves user filters", async ({
  page,
}) => {
  const { state, text, errors } = await prepareGuide(
    page,
    { guidePending: false, secondAgentName: "Control Agent" },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.assistant.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace" &&
      url.searchParams.get("scene") === guideCostScene &&
      url.searchParams.get("demo_cost_scene") === guideCostScene &&
      url.searchParams.get("demo_assistant") === "cost"
  )
  await expect(
    page.locator('[data-product-guide="assistant-cost"]')
  ).toHaveAttribute("data-guide-state", "ready")

  // Add an explicit user filter (env) alongside the demo-owned scene before switching Agents.
  await page.evaluate(() => {
    const url = new URL(window.location.href)
    url.searchParams.set("env", "local-preview")
    window.history.replaceState(null, "", url.pathname + url.search)
  })
  await page.reload()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("scene") === guideCostScene &&
      url.searchParams.get("env") === "local-preview"
  )
  state.traceListQueries = []

  // Switch to the second Agent from the top-bar selector.
  await page.getByRole("button", { name: /EZsell/ }).click()
  await page.getByRole("menuitem", { name: /Control Agent/ }).click()

  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("agent_uuid") ===
        "22222222-2222-4222-8222-222222222222" &&
      !url.searchParams.has("scene") &&
      !url.searchParams.has("demo_cost_scene") &&
      !url.searchParams.has("demo_assistant") &&
      !url.searchParams.has("demo_scene") &&
      url.searchParams.get("env") === "local-preview"
  )
  await expect(page.getByText("Control trace 601")).toBeVisible()
  const secondAgentQueries = (state.traceListQueries ?? []).filter(
    (entry) => entry.agentUuid === "22222222-2222-4222-8222-222222222222"
  )
  expect(secondAgentQueries.length).toBeGreaterThanOrEqual(1)
  expect(JSON.stringify(secondAgentQueries[0].filters)).not.toContain(
    guideCostScene
  )
  expect(JSON.stringify(secondAgentQueries[0].filters)).toContain(
    "local-preview"
  )

  // Also verify the guided handoff path (Orion -> Open Trace Assistant -> switch Agent).
  await page.getByRole("button", { name: /Control Agent/ }).click()
  await page.getByRole("menuitem", { name: /EZsell/ }).click()
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  await picker
    .getByText(text("demo.scenarios.subagent.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.openScene"), exact: true })
    .click()
  const card = page.locator(".product-guide-card")
  await card
    .getByRole("button", { name: text("actions.next"), exact: true })
    .click()
  await card
    .getByRole("button", { name: text("actions.next"), exact: true })
    .click()
  await card
    .getByRole("button", {
      name: text("actions.openTraceAssistant"),
      exact: true,
    })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("scene") === guideCostScene &&
      url.searchParams.get("demo_cost_scene") === guideCostScene &&
      url.searchParams.get("demo_assistant") === "cost"
  )
  state.traceListQueries = []
  await page.getByRole("button", { name: /EZsell/ }).click()
  await page.getByRole("menuitem", { name: /Control Agent/ }).click()
  await expect(page.getByText("Control trace 601")).toBeVisible()
  const guidedSwitchQueries = (state.traceListQueries ?? []).filter(
    (entry) => entry.agentUuid === "22222222-2222-4222-8222-222222222222"
  )
  expect(guidedSwitchQueries.length).toBeGreaterThanOrEqual(1)
  expect(JSON.stringify(guidedSwitchQueries[0].filters)).not.toContain(
    guideCostScene
  )
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("direct scenario walkthroughs withhold completion on mismatched trace or span and return to the sample", async ({
  page,
}) => {
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false, demoTraceReads: 2 },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.unknownUsage.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  const detail = page.getByTestId("native-trace-detail")
  await expect(detail).toHaveAttribute(
    "data-guide-selected",
    guideUnknownUsageSpanId
  )
  await expect(card).toContainText(text("steps.unknownUsage"))

  // Deselecting the span inside the same trace withholds Finish.
  await detail
    .getByRole("button", { name: "Back to trace", exact: true })
    .click()
  await expect(card).toContainText(text("steps.demoSelectUnknownSpan"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)

  // Closing the drawer and opening an unrelated trace withholds Finish and shows demoOtherTrace.
  await detail
    .getByTestId("native-trace-header")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await expect(detail).toHaveAttribute("data-guide-trace", guideTraceId)
  await expect(card).toContainText(text("steps.demoOtherTrace"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)

  // Returning jumps straight back to the legacy-gateway sample and restores Finish.
  await card
    .getByRole("button", { name: text("actions.return"), exact: true })
    .click()
  await expect(detail).toHaveAttribute(
    "data-guide-trace",
    guideUnknownUsageTraceId
  )
  await expect(detail).toHaveAttribute(
    "data-guide-selected",
    guideUnknownUsageSpanId
  )
  await expect(card).toContainText(text("steps.unknownUsage"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toBeVisible()

  // Also verify Skill and Orion scenarios reject unrelated traces and withhold completion.
  for (const [scenarioKey, expectedTrace, expectedStep] of [
    ["skill", guideSkillTraceId, "steps.skillShortfall"],
    ["subagent", guideSubagentTraceId, "steps.subagentBranch"],
  ] as const) {
    await detail
      .getByRole("button", { name: text("demo.headerEntry"), exact: true })
      .click()
    await picker
      .getByText(text(`demo.scenarios.${scenarioKey}.title`), { exact: true })
      .click()
    await picker
      .getByRole("button", { name: text("demo.openScene"), exact: true })
      .click()
    await expect(detail).toHaveAttribute("data-guide-trace", expectedTrace)
    await expect(card).toContainText(text(expectedStep))
    await detail
      .getByTestId("native-trace-header")
      .getByRole("button", {
        name: uiText("en-US", "common.close"),
        exact: true,
      })
      .click()
    await page.locator('[data-product-guide="trace-row"]').first().click()
    await expect(detail).toHaveAttribute("data-guide-trace", guideTraceId)
    await expect(card).toContainText(text("steps.demoOtherTrace"))
    await expect(
      card.getByRole("button", { name: text("actions.finish"), exact: true })
    ).toHaveCount(0)
    await card
      .getByRole("button", { name: text("actions.return"), exact: true })
      .click()
    await expect(detail).toHaveAttribute("data-guide-trace", expectedTrace)
    await expect(card).toContainText(text(expectedStep))
  }
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("Quality Board waits for the selected batch across loading, HTTP 503 retry, and scoreless signal batches", async ({
  page,
}) => {
  const key = guideStorageKey("reviewer", guideSpace, guideAgent)
  const qualityUrl = `/badcase?view=overview&spaceId=${guideSpace}&agent=langfuse&agent_uuid=${guideAgent}&job=job-a&task=task-a`
  await page.addInitScript(
    ({ storageKey, url, traceId }) => {
      try {
        localStorage.setItem(
          storageKey,
          JSON.stringify({
            step: "qualityBoard",
            status: "active",
            demo: {
              traceId,
              ruleUuid: "rule-a",
              qualityUrl: url,
              subagentTraceId: "e1111111111111111111111111111111",
              subagentSpanId: "a1a1a1a1a1a1a1a1",
            },
          })
        )
      } catch {
        /* Sandbox frames have no storage. */
      }
    },
    { storageKey: key, url: qualityUrl, traceId: guideTraceId }
  )

  let releaseStats = () => {}
  const statsGate = new Promise<void>((resolve) => {
    releaseStats = resolve
  })
  let holdingStats = true
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false, diagnoseStatsStatus: 503 },
    "en-US",
    "/dashboard?spaceId=space-a&agent=langfuse&agent_uuid=" + guideAgent
  )
  await page.route("**/diagnose/stats*", async (route) => {
    if (holdingStats) {
      await statsGate
    }
    const request = route.request()
    const result = guideFixture(
      new URL(request.url()).pathname,
      request.method(),
      null,
      state,
      new URL(request.url()).searchParams
    )
    await route.fulfill({ status: result.status, json: result.body })
  })

  await page.goto(qualityUrl)
  // While loading, Finish and continuation are withheld.
  await expect(card).toContainText(text("steps.qualityLoading"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)

  // Release 503 failure: guide shows qualityError and withholds Finish.
  holdingStats = false
  releaseStats()
  await expect(
    page.locator('[data-product-guide="quality-overview"]')
  ).toHaveAttribute("data-guide-state", "error")
  await expect(card).toContainText(text("steps.qualityError"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toHaveCount(0)

  // Recover with a scoreless signal-only batch: Finish & continuation unlock once ready.
  state.diagnoseStatsStatus = 200
  state.diagnoseStatsSignalOnly = true
  await page.locator('[data-product-guide="quality-retry"]').click()
  await expect(
    page.locator('[data-product-guide="quality-overview"]')
  ).toHaveAttribute("data-guide-state", "ready")
  await expect(page.locator("main").last()).toContainText(
    uiText("en-US", "diagnose.diagnoser.builtinNamesV3.tool_success")
  )
  await expect(card).toContainText(text("steps.qualityBoard"))
  await expect(
    card.getByRole("button", { name: text("actions.finish"), exact: true })
  ).toBeVisible()
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("local Trace Assistant guards previous-period savings and restarts prompts after reopening", async ({
  page,
}) => {
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.assistant.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  const costPanel = page.locator('[data-product-guide="assistant-cost"]')
  await expect(costPanel).toHaveAttribute("data-guide-state", "ready")
  await card
    .getByRole("button", { name: text("actions.next"), exact: true })
    .click()

  const prompts = page.getByTestId("aggregate-prompts")
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askByGrowth")
  )

  // Asking about the previous period on assistantGrowth hides the growth chip;
  // guide prompts the visible current-period shortcut and recovers to drivers -> growth.
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askPrevious"),
      exact: true,
    })
    .click()
  await expect(card).not.toContainText(
    uiText("en-US", "traceAssistant.costQA.askByGrowth")
  )
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askTotal")
  )
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askTotal"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askDrivers")
  )
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askByGrowth")
  )

  // Asking for 20% savings early on assistantGrowth also hides the growth chip;
  // guide falls back to the visible drivers prompt so growth stays reachable.
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askSavings"),
      exact: true,
    })
    .click()
  await expect(card).not.toContainText(
    uiText("en-US", "traceAssistant.costQA.askByGrowth")
  )
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askDrivers")
  )
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askByGrowth"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askSavings")
  )

  // Selecting previous period prompts returning to the current period first.
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askPrevious"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askTotal")
  )
  // Running the 20% question while still on the previous period must not complete the step,
  // and falls back to the visible drivers prompt rather than pointing at a hidden chip.
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askSavings"),
      exact: true,
    })
    .click()
  await expect(page.getByTestId("aggregate-answer").last()).toContainText(
    "0.00001424"
  )
  await expect(card).not.toContainText(text("steps.assistantDone"))
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askDrivers")
  )

  // Recover via drivers -> growth -> previous -> current period -> savings to verify current-period completion.
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askByGrowth"),
      exact: true,
    })
    .click()
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askPrevious"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askTotal")
  )
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askTotal"),
      exact: true,
    })
    .click()
  // Returning to the current period resets to total spend, so the guide prompts
  // the visible drivers chip and lets the full current-period sequence finish.
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askDrivers")
  )
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askByGrowth"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askSavings")
  )

  // Closing and reopening the assistant panel while in progress resets at the first available starting prompt.
  await page
    .getByTestId("trace-assistant")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await page.getByTestId("trace-assistant-open").click()
  await page.getByTestId("ask-cost").click()
  await expect(costPanel).toHaveAttribute("data-guide-state", "ready")
  await expect(card).toContainText(
    uiText("en-US", "traceAssistant.costQA.askDrivers")
  )

  // Completing the current-period sequence from the restarted panel reaches assistantDone.
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askDrivers"),
      exact: true,
    })
    .click()
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askByGrowth"),
      exact: true,
    })
    .click()
  await prompts
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.costQA.askSavings"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(text("steps.assistantDone"))
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("pausing during diagnosis submission keeps the walkthrough paused after the response arrives", async ({
  page,
}) => {
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.guided.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.scope"))
  for (let i = 0; i < 4; i++) {
    await card
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()
  }
  await card
    .getByRole("button", { name: text("actions.viewTraces"), exact: true })
    .click()
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await page.locator('[data-product-guide="open-check"]').click()
  await page
    .locator('[data-product-guide="diagnosis-select"]')
    .selectOption("rule-a")

  let releaseRun = () => {}
  const runGate = new Promise<void>((resolve) => {
    releaseRun = resolve
  })
  await page.route("**/diagnose/runs", async (route) => {
    if (route.request().method() === "POST") {
      await runGate
    }
    const request = route.request()
    const result = guideFixture(
      new URL(request.url()).pathname,
      request.method(),
      request.postData() ? request.postDataJSON() : null,
      state,
      new URL(request.url()).searchParams
    )
    await route.fulfill({ status: result.status, json: result.body })
  })

  await page.locator('[data-product-guide="diagnosis-run"]').click()
  await card.getByRole("button", { name: text("pause"), exact: true }).click()
  await expect(card).toHaveCount(0)

  releaseRun()
  await expect(
    page.locator(
      '[data-product-guide="diagnosis"][data-guide-state="succeeded"]'
    )
  ).toBeVisible()
  await expect(card).toHaveCount(0)
  const saved = await page.evaluate(
    (key) => JSON.parse(localStorage.getItem(key) || "null"),
    guideStorageKey("reviewer", guideSpace, guideAgent)
  )
  expect(saved?.status).toBe("paused")
  expect(saved?.demo?.qualityUrl).toMatch(/^\/badcase\?/)
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("independent diagnosis while paused preserves the guided Quality Board batch", async ({
  page,
}) => {
  const { state, card, text, errors } = await prepareGuide(
    page,
    { guidePending: false, extraRuleOption: true, demoTraceReads: 2 },
    "en-US"
  )
  await page
    .getByRole("button", { name: text("demo.headerEntry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByText(text("demo.scenarios.guided.title"), { exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.scope"))
  for (let i = 0; i < 4; i++) {
    await card
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()
  }
  await card
    .getByRole("button", { name: text("actions.viewTraces"), exact: true })
    .click()
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await page.locator('[data-product-guide="open-check"]').click()
  await page
    .locator('[data-product-guide="diagnosis-select"]')
    .selectOption("rule-a")
  await page.locator('[data-product-guide="diagnosis-run"]').click()
  const completed = page.locator(
    '[data-product-guide="diagnosis"][data-guide-state="succeeded"]'
  )
  await completed.locator('[data-source-span="3333333333333333"]').click()
  await card
    .getByRole("button", { name: text("actions.viewComparison"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.compare"))
  await card
    .getByRole("button", { name: text("actions.compareCalls"), exact: true })
    .click()
  await expect(card).toContainText(text("steps.compareSelectCall"))
  await page
    .locator(
      '[data-product-guide="compare-failed-call"][data-guide-side="B"][data-guide-span="3333333333333333"]'
    )
    .click()
  await expect(card).toContainText(text("steps.compareEvidence"))
  await card
    .getByRole("button", {
      name: text("actions.viewQualityBoard"),
      exact: true,
    })
    .click()

  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/badcase" &&
      url.searchParams.get("job") === "job-a" &&
      url.searchParams.get("task") === "task-a"
  )
  await expect(
    page.locator('[data-product-guide="quality-overview"]')
  ).toHaveAttribute("data-guide-state", "ready")
  await expect(card).toContainText(text("steps.qualityBoard"))
  await card.getByRole("button", { name: text("pause"), exact: true }).click()
  await expect(card).toHaveCount(0)

  // Independently run a second rule on the same trace while the guide is paused.
  await page.goto(
    `/trace?spaceId=${guideSpace}&agent=langfuse&agent_uuid=${guideAgent}&range=24h&source_system=signoz`
  )
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await page.locator('[data-product-guide="open-check"]').click()
  await page
    .locator('[data-product-guide="diagnosis-select"]')
    .selectOption("rule-b")
  await page.locator('[data-product-guide="diagnosis-run"]').click()
  await expect(
    page.locator(
      '[data-product-guide="diagnosis"][data-guide-state="succeeded"]'
    )
  ).toBeVisible()
  await expect(
    page.locator('[data-product-guide="open-quality-results"]')
  ).toHaveAttribute("href", /job=job-b.*task=task-b/)
  await expect(card).toHaveCount(0)

  const saved = await page.evaluate(
    (key) => JSON.parse(localStorage.getItem(key) || "null"),
    guideStorageKey("reviewer", guideSpace, guideAgent)
  )
  expect(saved?.status).toBe("paused")
  expect(saved?.demo?.qualityUrl).toContain("job=job-a")
  expect(saved?.demo?.qualityUrl).toContain("task=task-a")

  // Resuming from Dashboard opens the original guided batch (job-a / task-a), never job-b / task-b.
  await page.goto(
    `/dashboard?spaceId=${guideSpace}&agent=langfuse&agent_uuid=${guideAgent}&range=24h`
  )
  await page
    .getByRole("button", {
      name: uiText("en-US", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("continue"), exact: true })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/badcase" &&
      url.searchParams.get("job") === "job-a" &&
      url.searchParams.get("task") === "task-a"
  )
  await expect(
    page.locator('[data-product-guide="quality-overview"]')
  ).toHaveAttribute("data-guide-state", "ready")
  await expect(page.locator("main").last()).toContainText(
    uiText("en-US", "diagnose.diagnoser.builtinNamesV3.tool_success")
  )
  await expect(card).toContainText(text("steps.qualityBoard"))
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

for (const { language, viewport } of [
  { language: "en-US" as const, viewport: { width: 375, height: 812 } },
  { language: "zh-CN" as const, viewport: { width: 375, height: 812 } },
  { language: "ja-JP" as const, viewport: { width: 375, height: 812 } },
  { language: "en-US" as const, viewport: { width: 375, height: 667 } },
  { language: "en-US" as const, viewport: { width: 390, height: 844 } },
  { language: "en-US" as const, viewport: { width: 768, height: 720 } },
]) {
  test(`Orion call list stays reachable between Markdown and HTML previews at ${viewport.width}x${viewport.height} (${language})`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport)
    const { state, card, text, errors } = await prepareGuide(
      page,
      { guidePending: false },
      language
    )
    await page
      .getByRole("button", { name: text("demo.headerEntry"), exact: true })
      .click()
    const picker = page.getByRole("dialog", { name: text("demo.entry") })
    await picker
      .getByText(text("demo.scenarios.subagent.title"), { exact: true })
      .click()
    await picker
      .getByRole("button", { name: text("demo.confirm"), exact: true })
      .click()

    const detail = page.getByTestId("native-trace-detail")
    await expect(detail).toHaveAttribute("data-guide-state", "ready")
    await expect(card).toContainText(text("steps.subagentBranch"))
    await card
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()
    await expect(card).toContainText(text("steps.subagentApproval"))
    await card
      .getByRole("button", { name: text("actions.next"), exact: true })
      .click()
    await expect(card).toContainText(text("steps.subagentExpandCallList"))

    const callListToggle = detail.getByTestId("trace-call-list-toggle")
    await expect(callListToggle).toHaveAttribute("aria-expanded", "false")
    await callListToggle.click()
    await expect(callListToggle).toHaveAttribute("aria-expanded", "true")
    await expect(card).toContainText(text("steps.subagentPreviews"))

    // Open and close Markdown preview first.
    await detail
      .getByTestId("trace-tree-results")
      .getByText("Draft the release readiness report")
      .click()
    await expect(callListToggle).toHaveAttribute("aria-expanded", "false")
    await detail
      .locator('[data-trace-document="markdown"]:visible')
      .first()
      .click()
    const mdDialog = page.getByRole("dialog", { name: /Markdown/i })
    await expect(mdDialog).toContainText("10 GiB/day × 30 days = 300 GiB")
    await expect(card).toHaveCount(0)
    await mdDialog
      .getByRole("button", { name: uiText(language, "common.close") })
      .click()
    await expect(card).toContainText(text("steps.subagentPreviews"))

    // Call list toggle must remain uncovered and directly clickable without pausing.
    await expect(callListToggle).toHaveAttribute("aria-expanded", "false")
    await callListToggle.click()
    await expect(callListToggle).toHaveAttribute("aria-expanded", "true")
    await detail
      .getByTestId("trace-tree-results")
      .getByText("publish_status_page")
      .click()
    await detail.locator('[data-trace-document="html"]:visible').first().click()
    const htmlDialog = page.getByRole("dialog", { name: /HTML/i })
    await expect(htmlDialog.locator("iframe")).toBeVisible()
    await expect(card).toHaveCount(0)
    await htmlDialog
      .getByRole("button", { name: uiText(language, "common.close") })
      .click()
    await expect(card).toContainText(text("steps.subagentPreviews"))
    expect(state.unexpected).toEqual([])
    expect(errors).toEqual([])
  })
}

function buildExerciseTrace(
  traceId: string,
  rootName: string,
  toolCalls: Array<{
    spanId: string
    name: string
    toolAttr: string
    durationMs: number
    startMs: number
    error?: string
    result: string
  }>
) {
  const base = Date.parse("2026-11-11T01:00:00.000Z")
  const rootSpanId =
    traceId === guideTraceId ? "1111111111111111" : "4444444444444444"
  const chatSpanId =
    traceId === guideTraceId ? "2222222222222222" : "5555555555555555"
  const totalDuration = toolCalls.reduce(
    (max, item) => Math.max(max, item.startMs + item.durationMs),
    1200
  )
  const make = (
    span_id: string,
    parent_span_id: string | undefined,
    name: string,
    start: number,
    duration: number,
    attributes: Record<string, unknown>,
    error?: string
  ) => ({
    trace_id: traceId,
    span_id,
    parent_span_id,
    name,
    start_time_unix_nano: new Date(base + start).toISOString(),
    end_time_unix_nano: new Date(base + start + duration).toISOString(),
    attributes,
    status: {
      code: error ? "STATUS_CODE_ERROR" : "STATUS_CODE_OK",
      message: error ?? "",
    },
  })
  const spans = [
    make(rootSpanId, undefined, rootName, 0, totalDuration + 200, {
      "gen_ai.operation.name": "invoke_agent",
    }),
    make(chatSpanId, rootSpanId, "ChatOpenAI", 0, 800, {
      "gen_ai.operation.name": "chat",
      "gen_ai.request.model": "gpt-4o-mini",
      "gen_ai.usage.input_tokens": 900,
      "gen_ai.usage.output_tokens": 200,
    }),
    ...toolCalls.map((call) =>
      make(
        call.spanId,
        rootSpanId,
        call.name,
        call.startMs,
        call.durationMs,
        {
          "gen_ai.operation.name": "execute_tool",
          "gen_ai.tool.name": call.toolAttr,
          "gen_ai.tool.call.arguments": '{"tenant":"atlas"}',
          "gen_ai.tool.call.result": call.result,
          "output.value": call.result,
        },
        call.error
      )
    ),
  ]
  return {
    meta: { complete: true, expectedSpanCount: spans.length },
    traceId,
    spans,
    semantics: {
      rootObservationId: rootSpanId,
      rootSelectionReason: "trace_root:explicit",
      missingParentIds: [],
      input: "Check Atlas storage policy.",
      output: "Done.",
      outputState: "available",
    },
  }
}

test("AVA timeout investigation exercise checks trace B, excludes retry, clears on trace A, makes zero inference calls, and routes to user project", async ({
  page,
}) => {
  test.setTimeout(90_000)
  const failedSpanId = "3333333333333333"
  const retrySpanId = "3444444444444444"
  const traceB = buildExerciseTrace(guideTraceId, "Policy lookup", [
    {
      spanId: failedSpanId,
      name: "retrieve_policy",
      toolAttr: "mcp__storage_policy__retrieve_policy",
      startMs: 1000,
      durationMs: 3200,
      error: "504 Gateway Timeout",
      result: '{"error":"504 Gateway Timeout"}',
    },
    {
      spanId: retrySpanId,
      name: "retrieve_policy",
      toolAttr: "mcp__storage_policy__retrieve_policy",
      startMs: 4300,
      durationMs: 600,
      result: '{"policy":"retention-30d"}',
    },
  ])
  const traceA = buildExerciseTrace(
    guideComparisonTraceId,
    "Policy lookup (healthy)",
    [
      {
        spanId: "6666666666666666",
        name: "retrieve_policy",
        toolAttr: "mcp__storage_policy__retrieve_policy",
        startMs: 850,
        durationMs: 500,
        result: '{"policy":"retention-30d"}',
      },
    ]
  )
  const { state, text, card, errors } = await prepareGuide(
    page,
    {
      noAgent: true,
      empty: true,
      demoTraceReads: 2,
      demoTraceOverride: traceB,
      comparisonTraceOverride: traceA,
    },
    "en-US",
    "/dashboard?spaceId=space-a&range=7d"
  )

  await page
    .getByRole("button", { name: text("demo.entry"), exact: true })
    .click()
  const consent = page.getByRole("dialog", { name: text("demo.entry") })
  await consent
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(consent).toHaveCount(0)
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])

  await page.locator('[data-product-guide="trace-row"]').first().click()
  const detail = page.getByTestId("native-trace-detail")
  await expect(detail).toHaveAttribute("data-guide-state", "ready")
  await expect(detail).toHaveAttribute("data-guide-trace", guideTraceId)

  // Before revealing the timeout in MCP enhanced view, the guide enters the skippable AVA exercise.
  await expect(card).toContainText(text("steps.avaExerciseOpen"))
  await expect(
    card.getByRole("button", {
      name: text("actions.skipExercise"),
      exact: true,
    })
  ).toBeVisible()

  // Open local AVA on trace B and ask "Which tools failed?"
  await detail.getByTestId("trace-assistant-open").click()
  const assistant = detail.getByTestId("trace-assistant")
  await expect(assistant).toBeVisible()
  await expect(card).toContainText(text("exerciseQuestion"))

  const input = assistant.locator("textarea")
  await input.fill("Which tools failed?")
  await expect(input).toHaveValue("Which tools failed?")
  await input.press("Enter")

  // In trace B, cite ONLY the first failed retrieve_policy call; exclude the successful retry.
  const evidenceB = assistant.getByTestId("trace-evidence")
  await expect(evidenceB).toHaveCount(1)
  await expect(evidenceB.first()).toHaveAttribute(
    "data-guide-span",
    failedSpanId
  )
  await expect(evidenceB.first()).toHaveAttribute("data-guide-status", "error")
  await expect(evidenceB.first()).toContainText("retrieve_policy")
  await expect(
    assistant.locator(
      `[data-testid="trace-evidence"][data-guide-span="${retrySpanId}"]`
    )
  ).toHaveCount(0)
  await expect(card).toContainText("storage_policy.retrieve_policy")

  // Open the original call from AVA and inspect 504 Gateway Timeout.
  await evidenceB.first().click()
  await expect(detail).toHaveAttribute("data-guide-selected", failedSpanId)
  await expect(detail.getByTestId("span-status-message")).toContainText(
    "504 Gateway Timeout"
  )
  await expect(detail.locator('[data-product-guide="mcp-span"]')).toContainText(
    "504 Gateway Timeout"
  )
  await expect(card).toContainText("retrieve_policy")
  await expect(card).toContainText("504 Gateway Timeout")

  // Switch to trace A and verify no references or results from trace B remain.
  await card
    .getByRole("button", { name: text("actions.switchToTraceA"), exact: true })
    .click()
  await expect(detail).toHaveAttribute(
    "data-guide-trace",
    guideComparisonTraceId
  )
  await expect(detail).toHaveAttribute("data-guide-state", "ready")
  await expect(card).toContainText(text("steps.avaExerciseOpenA"))

  await detail.getByTestId("trace-assistant-open").click()
  const assistantA = detail.getByTestId("trace-assistant")
  await expect(assistantA).toBeVisible()
  await expect(assistantA.getByTestId("trace-evidence")).toHaveCount(0)
  await expect(assistantA).not.toContainText("504 Gateway Timeout")
  await expect(card).toContainText(text("exerciseQuestion"))

  // Ask the same question independently in trace A.
  const inputA = assistantA.locator("textarea")
  await inputA.fill("Which tools failed?")
  await expect(inputA).toHaveValue("Which tools failed?")
  await inputA.press("Enter")
  await expect(assistantA).toHaveAttribute(
    "data-guide-tool-error-query",
    "answered"
  )
  await expect(assistantA).toHaveAttribute("data-guide-tool-error-count", "0")
  await expect(assistantA.getByTestId("trace-evidence")).toHaveCount(0)
  await expect(card).toContainText(text("steps.avaExerciseDoneClean"))

  // Zero model inference requests throughout the exercise.
  expect(state.assistantModelRequests ?? []).toEqual([])

  // Completion offers a route to the user's own project (blank space -> /access).
  await card
    .getByRole("button", { name: text("actions.openOwnProject"), exact: true })
    .click()
  await expect(page).toHaveURL(/\/access\?.*spaceId=space-a/)
  await expect(card).toHaveCount(0)
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("AVA exercise derives guidance dynamically when trace B failed call and trace A result change", async ({
  page,
}) => {
  test.setTimeout(90_000)
  const failedBSpanId = "3333333333333333"
  const retryBSpanId = "3444444444444444"
  const failedASpanId = "6666666666666666"
  const traceB = buildExerciseTrace(guideTraceId, "Knowledge lookup", [
    {
      spanId: failedBSpanId,
      name: "knowledge_search",
      toolAttr: "knowledge_search",
      startMs: 900,
      durationMs: 2800,
      error: "503 Service Unavailable",
      result: '{"error":"503 Service Unavailable"}',
    },
    {
      spanId: retryBSpanId,
      name: "knowledge_search",
      toolAttr: "knowledge_search",
      startMs: 3900,
      durationMs: 400,
      result: '{"hits":3}',
    },
  ])
  const traceA = buildExerciseTrace(
    guideComparisonTraceId,
    "Billing verification",
    [
      {
        spanId: failedASpanId,
        name: "billing_lookup",
        toolAttr: "billing_lookup",
        startMs: 900,
        durationMs: 1100,
        error: "502 Bad Gateway",
        result: '{"error":"502 Bad Gateway"}',
      },
    ]
  )
  const { state, text, card, errors } = await prepareGuide(
    page,
    {
      noAgent: true,
      empty: true,
      demoTraceReads: 2,
      demoTraceOverride: traceB,
      comparisonTraceOverride: traceA,
    },
    "en-US",
    "/dashboard?spaceId=space-a&range=7d"
  )

  await page
    .getByRole("button", { name: text("demo.entry"), exact: true })
    .click()
  const consent = page.getByRole("dialog", { name: text("demo.entry") })
  await consent
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(consent).toHaveCount(0)
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])

  await page.locator('[data-product-guide="trace-row"]').first().click()
  const detail = page.getByTestId("native-trace-detail")
  await expect(card).toContainText(text("steps.avaExerciseOpen"))
  await detail.getByTestId("trace-assistant-open").click()
  const assistantB = detail.getByTestId("trace-assistant")
  await expect(card).toContainText(text("exerciseQuestion"))
  const inputB = assistantB.locator("textarea")
  await inputB.fill("Which tools failed?")
  await expect(inputB).toHaveValue("Which tools failed?")
  await inputB.press("Enter")

  const evidenceB = assistantB.getByTestId("trace-evidence")
  await expect(evidenceB).toHaveCount(1)
  await expect(evidenceB.first()).toHaveAttribute(
    "data-guide-span",
    failedBSpanId
  )
  await expect(evidenceB.first()).toContainText("knowledge_search")
  await expect(card).toContainText("knowledge_search")
  await expect(card).not.toContainText("retrieve_policy")
  await expect(card).not.toContainText("504")

  await evidenceB.first().click()
  await expect(detail).toHaveAttribute("data-guide-selected", failedBSpanId)
  await expect(card).toContainText("knowledge_search")
  await expect(card).toContainText("503 Service Unavailable")
  await expect(card).not.toContainText("retrieve_policy")
  await expect(card).not.toContainText("504 Gateway Timeout")

  // Switch to trace A where billing_lookup fails instead of 0 failures.
  await card
    .getByRole("button", { name: text("actions.switchToTraceA"), exact: true })
    .click()
  await expect(detail).toHaveAttribute(
    "data-guide-trace",
    guideComparisonTraceId
  )
  await detail.getByTestId("trace-assistant-open").click()
  const assistantA = detail.getByTestId("trace-assistant")
  await expect(assistantA.getByTestId("trace-evidence")).toHaveCount(0)
  await expect(assistantA).not.toContainText("knowledge_search")
  await expect(card).toContainText(text("exerciseQuestion"))

  const inputA = assistantA.locator("textarea")
  await inputA.fill("Which tools failed?")
  await expect(inputA).toHaveValue("Which tools failed?")
  await inputA.press("Enter")
  const evidenceA = assistantA.getByTestId("trace-evidence")
  await expect(evidenceA).toHaveCount(1)
  await expect(evidenceA.first()).toHaveAttribute(
    "data-guide-span",
    failedASpanId
  )
  await expect(evidenceA.first()).toContainText("billing_lookup")
  await expect(card).toContainText("billing_lookup")
  await expect(card).not.toContainText("0 failed tool calls")
  await expect(card).not.toContainText("knowledge_search")
  await expect(card).not.toContainText("retrieve_policy")

  // Reloading on avaExerciseDone must never fabricate "0 failed tool calls" when AVA unmounts;
  // it must recover cleanly to avaExerciseOpenA on trace A.
  await page.reload()
  await expect(detail).toHaveAttribute(
    "data-guide-trace",
    guideComparisonTraceId
  )
  await expect(detail).toHaveAttribute("data-guide-state", "ready")
  await expect(card).toContainText(text("steps.avaExerciseOpenA"))
  await expect(card).not.toContainText("0 failed tool calls")
  await expect(
    card.getByRole("button", {
      name: text("actions.openOwnProject"),
      exact: true,
    })
  ).toHaveCount(0)

  expect(state.assistantModelRequests ?? []).toEqual([])
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})

test("AVA exercise supports mid-exercise skip, manual trace switching, replay, and never auto-launches on ordinary projects", async ({
  page,
}) => {
  test.setTimeout(90_000)
  const { state, text, card, errors } = await prepareGuide(
    page,
    {
      guidePending: false,
      secondAgentName: "Production Assistant",
      includeComparisonTraceInList: true,
      demoTraceReads: 2,
    },
    "en-US"
  )

  // Ordinary (non-demo) project: opening a trace must NOT auto-launch the AVA exercise.
  await page.goto(
    `/trace?spaceId=${guideSpace}&agent=langfuse&agent_uuid=${guideAgent}&range=24h&source_system=signoz`
  )
  await page.locator('[data-product-guide="trace-row"]').first().click()
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-state",
    "ready"
  )
  await expect(card).toHaveCount(0)

  // Launch the built-in demo from Help -> Try an example.
  await page
    .getByTestId("native-trace-header")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await page
    .getByRole("button", {
      name: uiText("en-US", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("demo.entry"), exact: true })
    .click()
  const picker = page.getByRole("dialog", { name: text("demo.entry") })
  await picker
    .getByRole("button", { name: text("demo.confirm"), exact: true })
    .click()
  await expect(picker).toHaveCount(0)
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])

  // Open trace B, enter AVA, then skip mid-exercise -> returns cleanly to MCP enhanced view.
  await page
    .locator(
      `[data-product-guide="trace-row"][data-guide-trace="${guideTraceId}"]`
    )
    .click()
  const detail = page.getByTestId("native-trace-detail")
  await expect(card).toContainText(text("steps.avaExerciseOpen"))
  await detail.getByTestId("trace-assistant-open").click()
  await expect(detail.getByTestId("trace-assistant")).toBeVisible()
  await card
    .getByRole("button", { name: text("actions.skipExercise"), exact: true })
    .click()
  await expect(detail.getByTestId("trace-assistant")).toBeHidden()
  await expect(
    detail.locator('[data-product-guide="mcp-summary"]')
  ).toBeVisible()
  await expect(card).toContainText(text("steps.enhanced"))

  // Replay the demo -> exercise is repeatable cleanly, and manual trace list switch works.
  await detail
    .getByTestId("native-trace-header")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await page
    .getByRole("button", {
      name: uiText("en-US", "about.helpMenu"),
      exact: true,
    })
    .click()
  await page
    .getByRole("menuitem", { name: text("demo.entry"), exact: true })
    .click()
  await picker
    .getByRole("button", { name: text("demo.openScene"), exact: true })
    .click()
  await expect(picker).toHaveCount(0)
  await finishDashboard(page, text, [
    "scope",
    "overview",
    "usage",
    "trend",
    "operations",
  ])
  await page
    .locator(
      `[data-product-guide="trace-row"][data-guide-trace="${guideTraceId}"]`
    )
    .click()
  await expect(card).toContainText(text("steps.avaExerciseOpen"))
  await detail.getByTestId("trace-assistant-open").click()
  const assistant = detail.getByTestId("trace-assistant")
  await expect(card).toContainText(text("exerciseQuestion"))
  const input = assistant.locator("textarea")
  await input.fill("Which tools failed?")
  await expect(input).toHaveValue("Which tools failed?")
  await input.press("Enter")
  await assistant.getByTestId("trace-evidence").first().click()
  await expect(
    card.getByRole("button", {
      name: text("actions.switchToTraceA"),
      exact: true,
    })
  ).toBeVisible()

  // Switch manually via the trace list instead of the button.
  await detail
    .getByTestId("native-trace-header")
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await page
    .locator(
      `[data-product-guide="trace-row"][data-guide-trace="${guideComparisonTraceId}"]`
    )
    .click()
  await expect(detail).toHaveAttribute(
    "data-guide-trace",
    guideComparisonTraceId
  )
  await expect(card).toContainText(text("steps.avaExerciseOpenA"))
  await detail.getByTestId("trace-assistant-open").click()
  const assistantA = detail.getByTestId("trace-assistant")
  await expect(card).toContainText(text("exerciseQuestion"))
  const inputA = assistantA.locator("textarea")
  await inputA.fill("Which tools failed?")
  await expect(inputA).toHaveValue("Which tools failed?")
  await inputA.press("Enter")
  await expect(card).toContainText(text("steps.avaExerciseDoneClean"))

  // With an existing non-demo Agent in the space, "Use in my project" navigates straight to that project's traces without launching the exercise.
  await card
    .getByRole("button", { name: text("actions.openOwnProject"), exact: true })
    .click()
  await expect(page).toHaveURL(
    /\/trace\?.*agent_uuid=22222222-2222-4222-8222-222222222222/
  )
  await expect(card).toHaveCount(0)
  expect(state.assistantModelRequests ?? []).toEqual([])
  expect(state.unexpected).toEqual([])
  expect(errors).toEqual([])
})
