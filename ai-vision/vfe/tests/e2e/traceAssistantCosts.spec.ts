import { expect, test, type Page } from "@playwright/test"
import type { CostCoverage } from "../../src/features/model-pricing/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const from = "2026-10-16T00:00:00.000Z"
const to = "2026-10-16T01:00:00.000Z"
const start = Date.parse(from)
const end = Date.parse(to)
const previousStart = start - (end - start)
const filters = [{ field: "environment", op: "=", value: "production" }]
const model = "fixture/generation"

// One model per window. Django omits costsIncluded when returning full evidence.
const reported: CostCoverage = {
  billableCalls: 10,
  knownCostCalls: 10,
  reportedCalls: 10,
  manualCalls: 0,
  aliasCalls: 0,
  catalogCalls: 0,
  referenceCalls: 0,
  subscriptionCalls: 0,
  listPriceEquivalentCalls: 0,
  unknownCalls: 0,
  knownSubtotal: "1.25",
  referenceSubtotal: null,
  listPriceEquivalentSubtotal: null,
  currency: "USD",
  unknownReasons: {},
  additive: true,
}
const partial: CostCoverage = {
  ...reported,
  knownCostCalls: 2,
  reportedCalls: 2,
  unknownCalls: 8,
  knownSubtotal: "0.25",
  unknownReasons: { price_not_configured: 8 },
}

function metrics(current: boolean, costCoverage: CostCoverage) {
  const { additive, knownCostCalls, unknownCalls, knownSubtotal } = costCoverage
  const total = additive && !unknownCalls ? knownSubtotal : null
  const usage = {
    input: additive ? 200 : null,
    output: additive ? 100 : null,
    total: additive ? 300 : null,
    inputIncludesCache: additive || null,
    cacheReadInput: null,
    cacheWriteInput: null,
    unknownReason: additive ? null : "ambiguous_nested_generations",
    costCoverage,
    cost: {
      total,
      currency: "USD",
      source: "aggregate_unique_calls",
      reason: total === null ? "cost_missing" : null,
    },
  }
  return {
    traceCount: 1,
    spanCount: 11,
    generationCount: 10,
    toolCount: 0,
    errorCount: 0,
    errorRate: 0,
    latencyMs: { count: 1, mean: 100, p95: 100 },
    coverage: {
      billableCalls: 10,
      knownUsageCalls: 10,
      knownTokens: 300,
      knownCostCalls,
    },
    costCoverage,
    usage,
    groups: [{ dimension: "model", value: model, callCount: 10, usage }],
    timeseries: [
      {
        timestamp: new Date(current ? start : previousStart).toISOString(),
        callCount: 10,
        usage,
      },
    ],
    meta: {
      complete: true,
      timeBoundary: "fromInclusiveToExclusive",
      from: current ? start : previousStart,
      to: current ? end : start,
      agent_product: "Codex",
      agent_uuid: "agent",
      filters: JSON.stringify(filters),
      totalItems: 1,
    },
  }
}

async function setup(page: Page, access: "read" | "manage" | "none" = "read") {
  await prepare(page, "en-US")
  const spacePermissions = ["telemetry.trace.read"]
  if (access !== "none") spacePermissions.push("model_pricing.read")
  if (access === "manage") spacePermissions.push("model_pricing.manage")
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions,
  })
  const queries: URLSearchParams[] = []
  const windows = { previous: reported, current: partial, failPrevious: false }
  await page.route("**/spaces/space-a/signoz/traces/list", (route) => {
    expect(route.request().postDataJSON().filters).toEqual(filters)
    const data = [
      {
        trace_id: "private-page-trace",
        name: "Page trace",
        status_code: 1,
        start_time_unix_nano: from,
        end_time_unix_nano: new Date(start + 100).toISOString(),
        ioPreview: {
          input: null,
          output: null,
          inputTruncated: false,
          outputTruncated: false,
          rootObservationId: "root",
          complete: true,
          version: "native-trace-preview-v1",
        },
      },
    ]
    const meta = { page: 1, limit: 20, totalItems: 1, totalPages: 1 }
    return route.fulfill({ json: { code: 0, data: { data, meta } } })
  })
  await page.route("**/spaces/space-a/signoz/traces/metrics?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    queries.push(query)
    const current = Number(query.get("from")) === start
    if (!current && windows.failPrevious)
      return route.fulfill({ json: { code: 3012, message: "Unavailable" } })
    const data = metrics(current, current ? windows.current : windows.previous)
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.goto(
    `/trace?spaceId=space-a&agent=Codex&from=${from}&to=${to}&env=production`
  )
  await page.getByTestId("trace-assistant-open").click()
  const panel = page.getByTestId("trace-assistant")
  await expect(panel.getByTestId("ask-period")).toBeVisible()
  expect(queries).toHaveLength(0)
  return {
    panel,
    open: panel.getByTestId("ask-cost"),
    result: panel.getByTestId("cost-result"),
    queries,
    fixture,
    windows,
  }
}

test("costs use two filtered windows on demand and explain missing prices to a reader", async ({
  page,
}, info) => {
  const { open, result, queries, panel, fixture } = await setup(page)
  await open.click()
  await expect(result.getByTestId("window-chart").locator("dd")).toHaveText([
    "100%",
    "20%",
  ])
  expect(queries).toHaveLength(2)
  expect(
    queries.map((q) => [Number(q.get("from")), Number(q.get("to"))])
  ).toEqual(
    expect.arrayContaining([
      [previousStart, start],
      [start, end],
    ])
  )
  for (const query of queries) {
    expect(Object.fromEntries(query)).toMatchObject({
      agent_product: "Codex",
      agent_uuid: "agent",
      include_cost: "true",
      groupBy: "model",
    })
    expect(JSON.parse(query.get("filters")!)).toEqual(filters)
    expect(query.has("page") || query.has("limit")).toBe(false)
  }
  await expect(
    result.locator("[data-cost-summary]").filter({ hasText: "0.25" }).first()
  ).toContainText(/2\s*\/\s*10/)
  await expect(result.getByTestId("cost-models")).toContainText(model)
  const guidance = result.getByTestId("cost-guidance")
  await expect(guidance).toContainText(
    uiText("en-US", "modelPricing.cost.popup.reasons.price")
  )
  await expect(guidance).toContainText(
    uiText("en-US", "assistantPricing.askAdmin")
  )
  const link = new URL(
    (await guidance.getByRole("link").getAttribute("href"))!,
    page.url()
  )
  expect(link.pathname).toBe("/model-pricing")
  expect(Object.fromEntries(link.searchParams)).toEqual({
    spaceId: "space-a",
    from: new Date(previousStart).toISOString(),
    to,
  })
  await page.screenshot({
    path: info.outputPath("assistant-costs.png"),
    animations: "disabled",
  })
  await panel.getByTestId("page-scope").click()
  await expect(result).toHaveCount(0)
  await expect(panel.getByTestId("page-scope")).toHaveAttribute(
    "aria-pressed",
    "true"
  )
  expect(queries).toHaveLength(2)
  await expect
    .poll(() => fixture.writes.map((w) => w.body))
    .toMatchObject([
      {
        topic: "period",
        mode: "period",
        total_rows: 1,
        sample_rows: null,
        steps: [{ name: "period.fetch" }, { name: "ava.analyze" }],
      },
    ])
  expect(fixture.writes[0].path).toMatch(/\/project\/traces$/)
  expect(JSON.stringify(fixture.writes)).not.toMatch(
    /production|private-page-trace|fixture\/generation|0\.25/
  )
  expect(fixture.unexpected).toEqual([])
})

test("a pricing manager can recheck coverage after configuring prices", async ({
  page,
}) => {
  const { open, result, queries, windows } = await setup(page, "manage")
  await open.click()
  const guidance = result.getByTestId("cost-guidance")
  await expect(guidance).toContainText(
    uiText("en-US", "assistantPricing.overview")
  )
  windows.current = {
    ...reported,
    reportedCalls: 2,
    manualCalls: 8,
    knownSubtotal: "2.50",
  }
  await guidance
    .getByRole("button", { name: uiText("en-US", "assistantPricing.refresh") })
    .click()
  await expect(result.getByTestId("window-chart").locator("dd")).toHaveText([
    "USD 1.25",
    "USD 2.50",
  ])
  await expect(result).toContainText("USD +1.25")
  await expect(guidance).not.toContainText(
    uiText("en-US", "modelPricing.cost.popup.reasons.price")
  )
  await expect(result).toContainText("2.50")
  expect(queries).toHaveLength(4)
})

test("failed cost comparison requires retry and keeps subscription estimates separate from overlapping charges", async ({
  page,
}) => {
  const { open, result, panel, queries, windows } = await setup(page)
  windows.failPrevious = true
  await open.click()
  const retry = panel.getByTestId("cost-retry")
  await expect(retry).toBeVisible()
  await expect(result).toHaveCount(0)
  expect(queries).toHaveLength(2)
  windows.failPrevious = false
  windows.previous = {
    ...reported,
    reportedCalls: 0,
    knownCostCalls: 0,
    unknownCalls: 10,
    subscriptionCalls: 10,
    listPriceEquivalentCalls: 10,
    knownSubtotal: null,
    listPriceEquivalentSubtotal: "3.75",
    listPriceEquivalentSources: { official_catalog: 10 },
    unknownReasons: { subscription_billing: 10 },
  }
  windows.current = { ...reported, additive: false, knownSubtotal: null }
  await retry.click()
  await expect(result).toContainText(
    uiText("en-US", "modelPricing.cost.subscriptionActualUnknown")
  )
  await expect(result).toContainText("3.75")
  await expect(result).toContainText(
    uiText("en-US", "modelPricing.cost.overlapCompact")
  )
  await expect(result).not.toContainText("USD 0.00")
  expect(queries).toHaveLength(4)
})

test("trace read permission alone does not expose a cost query", async ({
  page,
}) => {
  const { open, queries } = await setup(page, "none")
  await expect(open).toHaveCount(0)
  expect(queries).toHaveLength(0)
})
