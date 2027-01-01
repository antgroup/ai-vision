import { expect, test, type Page } from "@playwright/test"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../../src/components/traces-otel/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

// Synthetic telemetry fixtures only; no real SigNoz instance or MCP server is
// involved. A calls docs.search twice, B calls docs.search and crm.search
// once each, C calls docs.search once and the unselected D calls docs.search
// five times and billing.charge three times.
const timestamp = (ms: number) =>
  new Date(Date.UTC(2026, 9, 29) + ms).toISOString()

const SCOPE = {
  spaceId: "space-a",
  agent: "Codex",
  agent_uuid: "agent",
  from: "2026-10-29T00:00:00.000Z",
  to: "2026-10-29T01:00:00.000Z",
}

const CALLS: Record<string, [spanId: string, rawName: string][]> = {
  "trace-A": [
    ["a1", "mcp__docs__search"],
    ["a2", "mcp__docs__search"],
  ],
  "trace-B": [
    ["b1", "mcp__docs__search"],
    ["b2", "mcp__crm__search"],
  ],
  "trace-C": [["c1", "mcp__docs__search"]],
  "trace-D": [
    ...Array.from({ length: 5 }, (_, i): [string, string] => [
      `d${i}`,
      "mcp__docs__search",
    ]),
    ...Array.from({ length: 3 }, (_, i): [string, string] => [
      `e${i}`,
      "mcp__billing__charge",
    ]),
  ],
}

function detail(traceId: string): NativeTraceDetailResponse {
  const spans: OTelSpan[] = [
    {
      trace_id: traceId,
      span_id: "root",
      name: `${traceId} run`,
      start_time_unix_nano: timestamp(0),
      end_time_unix_nano: timestamp(5_000),
      attributes: {},
      status: { code: "OK", message: "" },
    },
    ...CALLS[traceId].map(
      ([spanId, rawName], index): OTelSpan => ({
        trace_id: traceId,
        span_id: spanId,
        parent_span_id: "root",
        name: rawName,
        start_time_unix_nano: timestamp(100 * (index + 1)),
        end_time_unix_nano: timestamp(100 * (index + 1) + 40),
        attributes: {
          "gen_ai.span.kind": "TOOL",
          "agentic.tool.type": "mcp",
          "agentic.tool.raw_name": rawName,
          "agentic.tool.call.arguments": '{"query":"fixture"}',
        },
        status: { code: "OK", message: "" },
      })
    ),
  ]
  return {
    traceId,
    spans,
    semantics: {
      rootObservationId: "root",
      rootSelectionReason: "trace_root:explicit",
      missingParentIds: [],
      input: `Task for ${traceId}`,
      output: null,
      outputState: "available",
    },
  }
}

async function setup(page: Page, language = "en-US", multipleScopes = false) {
  await prepare(page, language)
  await mcpPage(page, { navigate: false, multipleScopes })
  const reads: string[] = []
  const requests: URL[] = []
  const failures = new Map<string, number>()
  await page.route("**/signoz/traces/list*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          data: Object.keys(CALLS).map((id) => ({
            trace_id: id,
            name: id,
            start_time_unix_nano: timestamp(0),
            end_time_unix_nano: timestamp(5_000),
          })),
          meta: { page: 1, limit: 20, totalItems: 4, totalPages: 1 },
        },
      },
    })
  )
  await page.route("**/signoz/trace/*/detail*", (route) => {
    const url = new URL(route.request().url())
    requests.push(url)
    const traceId = decodeURIComponent(url.pathname.split("/").at(-2)!)
    reads.push(traceId)
    const status = failures.get(traceId)
    if (status)
      return route.fulfill({
        status,
        headers: status === 429 ? { "Retry-After": "120" } : {},
        json: { code: status, message: "Fixture trace unavailable" },
      })
    return route.fulfill({ json: { code: 0, data: detail(traceId) } })
  })
  return { reads, requests, failures }
}

const capture = (page: Page, name: string) =>
  page.screenshot({
    path: test.info().outputPath(`${name}.png`),
    animations: "disabled",
  })

const insightsUrl = (baseline?: string) => {
  const params = new URLSearchParams(SCOPE)
  for (const id of ["trace-A", "trace-B", "trace-C"]) params.append("trace", id)
  params.set("source_system", "signoz")
  if (baseline) params.set("baseline", baseline)
  return `/trace/insights?${params}`
}

const cell = (page: Page, tool: string, traceId: string) =>
  page.locator(
    `tr[data-tool-key='${JSON.stringify(tool.split("."))}'] td[data-trace-id="${traceId}"]`
  )

const label = (key: string, values: Record<string, string> = {}) =>
  Object.entries(values).reduce(
    (text, [name, value]) => text.replace(`{{${name}}}`, value),
    uiText("en-US", key)
  )

async function expectBaselineC(page: Page) {
  await expect(
    page.locator(`tr[data-tool-key='["docs","search"]'] td`).first()
  ).toHaveText("4")
  await expect(
    page.locator(`tr[data-tool-key='["crm","search"]'] td`).first()
  ).toHaveText("1")
  await expect(cell(page, "docs.search", "trace-A")).toHaveAttribute(
    "data-kind",
    "count_increased"
  )
  await expect(cell(page, "docs.search", "trace-A")).toContainText(
    `${label("traceInsights.kind.countIncreased")} +1`
  )
  await expect(cell(page, "crm.search", "trace-B")).toContainText(
    `${label("traceInsights.kind.addedService")} +1`
  )
  await expect(cell(page, "docs.search", "trace-B")).toHaveAttribute(
    "data-kind",
    "matched"
  )
}

test("selecting traces, switching baselines and returning from a source span", async ({
  page,
}) => {
  const { reads, requests } = await setup(page)
  await page.goto(`/trace?${new URLSearchParams(SCOPE)}`)
  const selectTrace = (id: string) =>
    page.getByRole("checkbox", {
      name: label("diagnose.quick.selectTrace", { id }),
      exact: true,
    })
  const insights = page.getByRole("button", {
    name: label("traceInsights.open"),
    exact: true,
  })
  await selectTrace("trace-A").check()
  await selectTrace("trace-B").check()
  await expect(insights).toBeDisabled()
  await expect(
    page.getByRole("button", { name: label("traceCompare.compare") })
  ).toBeEnabled()
  await selectTrace("trace-C").check()
  await expect(insights).toBeEnabled()
  await capture(page, "selection")
  await insights.click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace/insights" &&
      url.searchParams.getAll("trace").join() === "trace-A,trace-B,trace-C" &&
      !url.searchParams.has("baseline") &&
      url.searchParams.get("agent_uuid") === "agent"
  )

  await expect(page.getByRole("alert")).toContainText(
    label("traceInsights.paused.notSpecified")
  )
  await expect(page.locator("td[data-kind]").first()).toHaveAttribute(
    "data-kind",
    "paused"
  )
  await page
    .getByRole("button", {
      name: label("traceInsights.setBaseline", { slot: "T3" }),
    })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-C(?:&|$)/)
  await expectBaselineC(page)
  await expect(page.locator("body")).not.toContainText(/retry/i)
  expect([...new Set(reads)].sort()).toEqual(["trace-A", "trace-B", "trace-C"])
  for (const request of requests) {
    expect(request.searchParams.get("agent_product")).toBe(SCOPE.agent)
    expect(request.searchParams.get("agent_uuid")).toBe(SCOPE.agent_uuid)
  }
  const readCount = reads.length

  await page
    .getByRole("button", {
      name: label("traceInsights.setBaseline", { slot: "T2" }),
    })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-B(?:&|$)/)
  for (const id of ["trace-A", "trace-C"])
    await expect(cell(page, "crm.search", id)).toContainText(
      label("traceInsights.kind.missingService")
    )
  await capture(page, "baseline-b")
  await page
    .getByRole("button", {
      name: label("traceInsights.setBaseline", { slot: "T1" }),
    })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-A(?:&|$)/)
  await expect(cell(page, "docs.search", "trace-B")).toContainText(
    label("traceInsights.kind.countDecreased")
  )
  expect(reads.length).toBe(readCount)
  await page
    .getByRole("button", {
      name: label("traceInsights.setBaseline", { slot: "T3" }),
    })
    .click()
  await expectBaselineC(page)

  for (const closeDrawer of [false, true]) {
    await page
      .getByRole("button", {
        name: label("traceInsights.showCalls", { tool: "docs.search" }),
      })
      .click()
    if (!closeDrawer) await capture(page, "baseline-c")
    await page
      .locator('li[data-span-id="a2"]')
      .getByRole("link", { name: label("traceInsights.openSpan") })
      .click()
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/trace" &&
        url.searchParams.get("traceId") === "trace-A" &&
        url.searchParams.get("focus_span") === "a2" &&
        !url.searchParams.has("trace") &&
        !url.searchParams.has("baseline")
    )
    const drawer = page.getByTestId("native-trace-detail")
    await expect(drawer).toHaveAttribute("data-guide-selected", "a2")
    if (!closeDrawer) await capture(page, "source-a2")
    if (closeDrawer) {
      await page.keyboard.press("Escape")
      await expect(drawer).toHaveCount(0)
    }
    await page.goBack()
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/trace/insights" &&
        url.searchParams.getAll("trace").join() === "trace-A,trace-B,trace-C" &&
        url.searchParams.get("baseline") === "trace-C"
    )
    await expectBaselineC(page)
    if (!closeDrawer) await capture(page, "returned")
  }

  await page.getByRole("button", { name: label("traceInsights.back") }).click()
  await selectTrace("trace-A").check()
  await selectTrace("trace-B").check()
  await page
    .getByRole("button", { name: label("traceCompare.compare"), exact: true })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace/compare" &&
      url.searchParams.get("a") === "trace-A" &&
      url.searchParams.get("b") === "trace-B"
  )
  await page
    .getByRole("checkbox", {
      name: label("traceCompare.showCallType", {
        type: label("traceCompare.group_mcp"),
        count: "4",
      }),
    })
    .check()
  await expect(
    page.getByRole("link", { name: label("traceCompare.view"), exact: true })
  ).toHaveCount(4)
})

test("failed traces lower coverage and a failed baseline pauses the comparison", async ({
  page,
}) => {
  const { failures } = await setup(page)
  failures.set("trace-B", 500)
  await page.goto(insightsUrl("trace-C"))
  await expect(page.getByRole("status")).toContainText(
    label("traceInsights.partial", { loaded: "2", total: "3" })
  )
  await expect(cell(page, "docs.search", "trace-B")).toHaveAttribute(
    "data-kind",
    "unavailable"
  )
  await expect(cell(page, "docs.search", "trace-B")).toContainText("—")
  await expect(page.locator('td[data-kind^="missing_"]')).toHaveCount(0)
  await expect(
    page.locator(`tr[data-tool-key='["crm","search"]']`)
  ).toHaveCount(0)
  await capture(page, "partial")

  failures.delete("trace-B")
  await page
    .getByRole("button", {
      name: label("traceInsights.reload", { slot: "T2" }),
    })
    .click()
  await expect(
    page.getByText(label("traceInsights.coverage", { loaded: "3", total: "3" }))
  ).toBeVisible()
  await expectBaselineC(page)

  failures.set("trace-C", 404)
  await page.reload()
  await expect(page.getByRole("alert")).toContainText(
    label("traceInsights.paused.loadFailed", { slot: "T3" })
  )
  await expect(
    page.locator(
      'td[data-kind]:not([data-kind="paused"]):not([data-kind="unavailable"])'
    )
  ).toHaveCount(0)
  await capture(page, "paused")
  await page
    .getByRole("button", {
      name: label("traceInsights.setBaseline", { slot: "T2" }),
    })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-B(?:&|$)/)
  await expect(
    page.getByText(label("traceInsights.coverage", { loaded: "2", total: "3" }))
  ).toBeVisible()
  await expect(cell(page, "crm.search", "trace-A")).toHaveAttribute(
    "data-kind",
    "missing_service"
  )
  await expect(cell(page, "docs.search", "trace-C")).toHaveAttribute(
    "data-kind",
    "unavailable"
  )
})

test("refresh respects pending reads, Retry-After and payload limits", async ({
  page,
}) => {
  const { reads, failures } = await setup(page)
  failures.set("trace-B", 429)
  failures.set("trace-C", 413)
  let release!: () => void
  const pending = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route("**/signoz/trace/trace-A/detail*", async (route) => {
    await pending
    await route.fallback()
  })
  const refresh = page.getByRole("button", {
    name: label("common.refresh"),
    exact: true,
  })
  await page.goto(insightsUrl("trace-A"))
  await expect.poll(() => reads.length).toBe(2)
  await refresh.click()
  release()
  await expect(
    page.getByText(label("traceInsights.baselineOnly"))
  ).toBeVisible()
  expect(reads).toHaveLength(3)
  await refresh.click()
  await expect.poll(() => reads.length).toBe(4)
  await expect(
    page.getByText(label("traceInsights.baselineOnly"))
  ).toBeVisible()
  expect(reads.slice(3)).toEqual(["trace-A"])
})

test("saved selections never fall back to a different project", async ({
  page,
}) => {
  const { reads } = await setup(page)
  await page.goto(
    insightsUrl("trace-C").replace("agent_uuid=agent", "agent_uuid=deleted")
  )
  await expect(page.getByRole("alert")).toContainText(
    label("error.agentNotInSpaceTitle")
  )
  await expect(page).toHaveURL(/agent_uuid=deleted/)
  await page.goto(insightsUrl("trace-C").replace("space-a", "inaccessible"))
  await expect(page.getByRole("alert")).toContainText(
    label("appState.spaceUnavailable")
  )
  expect(reads).toEqual([])
})

test("switching projects clears the selected traces and baseline", async ({
  page,
}) => {
  const { reads } = await setup(page, "en-US", true)
  await page.goto(insightsUrl("trace-C"))
  await expectBaselineC(page)
  const count = reads.length
  await page.getByRole("button", { name: /Select agent.*Codex/i }).click()
  await page.getByRole("menuitem", { name: /Claude/ }).click()
  await expect(page.getByText(label("traceInsights.invalid"))).toBeVisible()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("agent_uuid") === "claude" &&
      !url.searchParams.has("trace") &&
      !url.searchParams.has("baseline")
  )
  expect(reads).toHaveLength(count)
})

for (const language of ["en-US", "zh-CN", "ja-JP"]) {
  for (const theme of ["light", "dark"]) {
    test(`${language} ${theme}: Insights fits desktop and mobile viewports`, async ({
      page,
    }) => {
      await setup(page, language)
      await page.addInitScript(
        (theme) => localStorage.setItem("theme", theme),
        theme
      )
      for (const viewport of [
        { width: 1440, height: 1000 },
        { width: 390, height: 844 },
      ]) {
        await page.setViewportSize(viewport)
        await page.goto(insightsUrl("trace-C"))
        await expect(cell(page, "docs.search", "trace-A")).toContainText(
          uiText(language, "traceInsights.kind.countIncreased")
        )
        expect(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth
          )
        ).toBe(true)
      }
    })
  }
}
