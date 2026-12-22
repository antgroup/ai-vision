import { expect, test, type Page } from "@playwright/test"
import type { CostCoverage } from "../../src/features/model-pricing/types"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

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
          version: "native-trace-preview-v2",
          inputSource: null,
          outputSource: null,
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

test("trace readers can query range costs without loading the pricing workspace or exchange rates", async ({
  page,
}) => {
  const pricingRequests: string[] = []
  page.on("request", (request) => {
    if (request.url().includes("/model-pricing/"))
      pricingRequests.push(request.url())
  })
  const { open, panel, queries, result } = await setup(page, "none")
  await open.click()
  await expect(result.getByTestId("cost-models")).toContainText(model)
  await expect(result.getByTestId("cost-guidance")).toHaveCount(0)
  const input = panel.getByTestId("aggregate-input")
  await input.fill("What is the cost coverage?")
  await input.press("Enter")
  await expect(panel.getByTestId("aggregate-answer")).toContainText("20%")
  expect(queries.map((q) => q.get("include_cost"))).toEqual(["true", "true"])
  expect(pricingRequests).toEqual([])
})

test("a routed cost question survives retry and fresh prices replace the entire conversation", async ({
  page,
}, info) => {
  const { panel, result, windows, fixture, queries } = await setup(
    page,
    "manage"
  )
  windows.failPrevious = true
  const direct = "Which models are missing prices?"
  await panel.locator("textarea").fill(direct)
  await panel.locator("textarea").press("Enter")
  await expect(panel.getByTestId("cost-retry")).toBeVisible()
  windows.failPrevious = false
  await panel.getByTestId("cost-retry").click()
  const turns = panel.getByTestId("aggregate-turn")
  const latest = turns.last()
  const answer = latest.getByTestId("aggregate-answer")
  const input = panel.getByTestId("aggregate-input")
  await expect(latest).toContainText(direct)
  await expect(answer).toContainText(model)
  await expect(answer).toContainText("8")
  const ask = async (q: string) => {
    await input.fill(q)
    await input.press("Enter")
    await expect(latest).toContainText(q)
  }
  await ask("What is the total cost?")
  await expect(answer).toContainText("0.25")
  await expect(answer).toContainText(/unknown|incomplete/i)
  windows.current = { ...reported, knownSubtotal: "2.50" }
  await result
    .getByTestId("cost-guidance")
    .getByRole("button", { name: uiText("en-US", "assistantPricing.refresh") })
    .click()
  await expect(result).toContainText("USD +1.25")
  await expect(turns).toHaveCount(0)
  await ask("Which call cost the most?")
  await expect(answer).toContainText(
    uiText("en-US", "traceAssistant.costQA.unsupported")
  )
  await expect(latest.locator("canvas")).toHaveCount(0)
  await ask("Why did total cost drop by 10%?")
  await expect(answer).toContainText("+100.00%")
  await expect(answer).toContainText(
    uiText("en-US", "traceAssistant.rangeQA.noCause")
  )
  await expect(latest.locator("canvas")).toBeVisible()
  await ask("Which model contributed the most to the cost increase?")
  await expect(answer).toContainText(model)
  await expect(answer).toContainText("1.25")
  await ask("How much did it cost in the previous period?")
  await expect(answer).toContainText(model)
  await expect(answer).toContainText("1.25")
  await ask("If we reduce its current usage by 20%, how much could we save?")
  await expect(answer).toContainText("0.50")
  await ask("How much could we save with 20% less usage?")
  await expect(answer).toContainText("0.50")
  await expect(
    latest.getByTestId("ava-plot-column").locator("canvas")
  ).toBeVisible()
  await page.screenshot({
    path: info.outputPath("cost-follow-up.png"),
    animations: "disabled",
  })
  expect(queries).toHaveLength(6)
  expect(fixture.writes.every((w) => w.path.endsWith("/project/traces"))).toBe(
    true
  )
  expect(JSON.stringify(fixture.writes)).not.toMatch(
    /0\.25|1\.25|fixture\/generation|prices|current usage/
  )
  expect(fixture.unexpected).toEqual([])
})

test("switching scopes preserves drafts and answers, and reset affects only the active thread", async ({
  page,
}) => {
  const { panel, queries, windows, fixture, open: cost } = await setup(page)
  windows.current = { ...reported, knownSubtotal: "2.50" }
  const current = panel.getByTestId("page-scope")
  const period = panel.getByTestId("ask-period")
  const input = panel.getByRole("textbox")
  const turns = panel.getByTestId("aggregate-turn")
  const clear = panel.getByRole("button", {
    name: uiText("en-US", "traceAssistant.clear"),
    exact: true,
  })
  const reports = () =>
    fixture.writes.filter((w) => w.path.endsWith("/project/traces"))
  await panel.getByTestId("ask-latency").click()
  await expect(panel.getByTestId("trace-evidence")).toBeVisible()
  await input.fill("Which traces failed?")

  await period.click()
  await input.fill("Which model has the most calls?")
  await input.press("Enter")
  await expect(turns).toContainText(model)
  await input.fill("How many tokens did it use?")
  await cost.click()
  await input.fill("How much did we spend in total?")
  await input.press("Enter")
  await expect(turns).toContainText("USD 2.50")
  await input.fill("Which model drove the increase?")
  await expect.poll(() => reports().length).toBe(5)

  await period.click()
  await expect(input).toHaveValue("How many tokens did it use?")
  await expect(turns).toContainText(model)
  await input.fill("How much did it cost?")
  await input.press("Enter")
  await expect(cost).toHaveAttribute("aria-pressed", "true")
  await expect(turns).toHaveCount(2)
  await expect(turns.last()).toContainText(model)
  await expect(input).toHaveValue("Which model drove the increase?")
  await expect.poll(() => reports().length).toBe(6)

  await clear.click()
  await expect(turns).toHaveCount(0)
  await expect(input).toHaveValue("")
  await current.click()
  await expect(input).toHaveValue("Which traces failed?")
  await expect(panel.getByTestId("trace-evidence")).toBeVisible()
  await clear.click()
  await period.click()
  await expect(turns).toContainText(model)
  await expect(input).toHaveValue("")
  await cost.click()
  await expect(turns).toHaveCount(0)
  expect(queries).toHaveLength(4)
  const [pageRun, rangeRun, rangeTurn, costRun, costTurn, followUp] =
    reports().map((r) => r.body as { session_id: string; turn: number })
  expect(
    new Set([pageRun.session_id, rangeRun.session_id, costRun.session_id]).size
  ).toBe(3)
  expect(rangeTurn.session_id).toBe(rangeRun.session_id)
  expect(costTurn.session_id).toBe(costRun.session_id)
  expect(followUp).toMatchObject({ session_id: costRun.session_id, turn: 3 })
  expect(reports()).toHaveLength(6)
})

test("a follow-up about the busiest model switches to scoped pricing without losing the model", async ({
  page,
}) => {
  const { panel, queries, windows } = await setup(page)
  windows.current = { ...reported, knownSubtotal: "2.50" }
  await panel.getByTestId("ask-period").click()
  const field = panel.getByTestId("aggregate-input")
  await field.fill("Which model has the most calls?")
  await field.press("Enter")
  await expect(panel.getByTestId("aggregate-answer")).toContainText(model)
  await field.fill("How much did it cost?")
  await field.press("Enter")
  await expect(panel.getByTestId("ask-cost")).toHaveAttribute(
    "aria-pressed",
    "true"
  )
  const answer = panel.getByTestId("aggregate-answer")
  await expect(answer).toContainText(model)
  await expect(answer).toContainText("USD 2.50")
  expect(queries.map((q) => q.get("include_cost"))).toEqual([
    "false",
    "false",
    "true",
    "true",
  ])
  await panel
    .getByTestId("aggregate-prompts")
    .getByRole("button")
    .first()
    .click()
  await expect(answer.last()).toContainText("USD 1.25")
  expect(queries).toHaveLength(4)
})

async function traceCostAssistant(page: Page, pricing: boolean) {
  await prepare(page)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
      ...(pricing ? ["model_pricing.read"] : []),
      "model_connection.read",
      "diagnosis.execute",
    ],
  })
  const usage = metrics(true, reported).usage
  await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          ...trace,
          semantics: { ...trace.semantics, usage },
        },
      },
    })
  )
  await page.route("**/diagnose/model-connections", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          items: [
            {
              uuid: "bill-check",
              name: "Review",
              model_name: "review-model",
              api_key_configured: true,
              status: "available",
            },
          ],
          total: 1,
        },
      },
    })
  )
  const asks: unknown[] = []
  await page.route("**/trace-assistant/ask", (route) => {
    asks.push(route.request().postDataJSON())
    return route.fulfill({
      json: { code: 0, data: { supported: true, answer: "Verified [4]." } },
    })
  })
  await page.goto(
    `/trace?spaceId=space-a&agent=Codex&from=${from}&to=${to}&traceId=${trace.traceId}`
  )
  const detail = page.getByTestId("native-trace-detail")
  await detail.getByTestId("trace-assistant-open").click()
  const panel = detail.getByTestId("trace-assistant")
  await panel.getByTestId("trace-assistant-model").selectOption("bill-check")
  const composer = panel.locator("textarea")
  async function askWithExcerpt(question: string) {
    await panel.getByTestId("trace-excerpts").click()
    await page
      .getByRole("checkbox", {
        name: uiText("en-US", "traceSearch.types.input"),
        exact: true,
      })
      .check()
    await composer.click()
    await expect(panel.getByTestId("trace-excerpts")).not.toHaveText(
      uiText("en-US", "traceAssistant.attach")
    )
    await composer.fill(question)
    await composer.press("Enter")
  }
  return { fixture, panel, composer, asks, askWithExcerpt }
}

const chargeQuestions = [
  "这次调用花了几个小时，账户余额扣了 20 元吗？",
  "这次调用花了几个小时？账户余额扣了 20 元吗？",
  "这次调用花了几个小时？账户余额扣了 20（元）吗？",
  "这次调用花了几个小时，账户余额扣了两块五吗？",
  "这次调用花了几个小时，总共两块五吗？",
  "这次调用花了几个小时，账户余额扣了一元后还剩多少？",
  "这次调用花了几个小时，这 20 块是从账户余额扣的吗？",
  "这次调用花了几个小时？账户余额扣了多少\n请给出明细",
  "这次调用花了几个小时？账户余额扣了多少 请给出明细",
  "这次调用花了几个小时？账户余额扣了多少元？",
  "这次调用花了几个小时？账户余额扣了多少（元）？",
  "这次调用花了多少个 Token？总共花了多少 请给出明细",
  "这次调用花费了多少输入输出 Token？实际付款是 20 元吗？",
  "账户余额扣了多少输入输出 Token 费？",
  "账户余额扣了多少输入输出 Token 费用？",
  "账户余额扣了多少输入输出 Token 的服务费？",
  "账户余额扣了多少输入输出 Token 的调用费？",
]
const tokenFollowUp = "这次调用花了几个小时？账户余额扣了多少 Token 请给出明细"
const inputTokens = "这次调用花了几小时？余额扣了多少 input tokens？"
const combinedTokenQuestions = [
  "账户余额扣了多少输入输出 Token？",
  "这次调用花了几个小时？账户余额扣了多少输入输出 Token？",
  "这次调用花了几个小时？账户余额扣了多少输入和输出 Token？",
]
const tokenQuestions = [
  "这次调用花了几小时？余额扣了多少 Token？",
  "这次调用花了几小时？余额扣了多少Token？",
  "这次调用花了几小时？余额扣了多少个 Token？",
  "这次调用花了几小时？余额扣了多少\nToken？",
  tokenFollowUp,
  inputTokens,
  ...combinedTokenQuestions,
]

for (const pricing of [true, false]) {
  const access = pricing ? "with" : "without"
  for (const question of [...chargeQuestions, "20 元，是从账户余额扣的吗？"]) {
    test(`local charge ${access} pricing access: ${question}`, async ({
      page,
    }) => {
      const { fixture, panel, asks, askWithExcerpt } = await traceCostAssistant(
        page,
        pricing
      )
      await askWithExcerpt(question)
      const answer = panel.getByTestId("aggregate-answer")
      await expect(answer).toContainText(
        uiText("en-US", "traceAssistant.costQA.unsupported")
      )
      if (question === "账户余额扣了多少输入输出 Token 费？") {
        await expect(answer).toContainText(
          uiText("en-US", "traceAssistant.costQA.payment")
        )
        await expect(answer).not.toContainText("1.25")
        await panel
          .getByTestId("aggregate-prompts")
          .getByRole("button")
          .first()
          .click()
        await expect(answer.last()).toContainText("USD 1.25")
      }
      await panel.getByTestId("page-scope").click()
      await expect(panel.getByTestId("trace-excerpts")).toHaveText(
        uiText("en-US", "traceAssistant.attach")
      )
      expect(asks).toEqual([])
      expect(fixture.unexpected).toEqual([])
    })
  }

  for (const question of tokenQuestions) {
    test(`ordinary Ask ${access} pricing access: ${question}`, async ({
      page,
    }) => {
      const { fixture, composer, asks } = await traceCostAssistant(
        page,
        pricing
      )
      await composer.fill(question)
      await composer.press("Enter")
      await expect.poll(() => asks.length).toBe(1)
      await expect(composer).toBeEditable()
      expect(asks).toMatchObject([{ question }])
      expect(asks[0]).not.toHaveProperty("excerpts")
      expect(fixture.unexpected).toEqual([])
    })
  }
}

async function mockCalendarMetrics(page: Page, queries: URLSearchParams[]) {
  await page.route("**/spaces/space-a/signoz/traces/metrics?*", (route) => {
    const params = new URL(route.request().url()).searchParams
    queries.push(params)
    const data = metrics(true, reported)
    data.meta.from = Number(params.get("from"))
    data.meta.to = Number(params.get("to"))
    data.timeseries[0].timestamp = new Date(data.meta.from).toISOString()
    return route.fulfill({ json: { code: 0, data } })
  })
}

for (const [question, includeCost] of [
  ...chargeQuestions.map((q) => [q, true] as const),
  [tokenQuestions[0], false] as const,
  [tokenFollowUp, false] as const,
  [inputTokens, false] as const,
  ...combinedTokenQuestions.map((q) => [q, false] as const),
]) {
  test(`confirmed November range uses include_cost=${includeCost}: ${question}`, async ({
    page,
  }) => {
    await page.clock.setFixedTime(new Date("2026-12-18T12:00:00Z"))
    const { panel, queries, fixture } = await setup(page)
    const asks: string[] = []
    await page.route("**/trace-assistant/ask", (route) => {
      asks.push(route.request().url())
      return route.abort()
    })
    await mockCalendarMetrics(page, queries)

    const field = panel.locator("textarea")
    await field.fill("11月" + question)
    await field.press("Enter")
    const preview = panel.getByTestId("assistant-range")
    await expect(preview).toContainText("11月" + question)
    expect(queries).toHaveLength(0)
    await preview.getByRole("button", { name: "Apply and query" }).click()
    await expect.poll(() => queries.length).toBe(2)
    const november = await page.evaluate(() => new Date(2026, 10, 1).getTime())
    expect(queries.map((query) => Number(query.get("from")))).toContain(
      november
    )
    for (const query of queries) {
      expect(query.get("include_cost")).toBe(String(includeCost))
      expect(query.get("agent_product")).toBe("Codex")
      expect(JSON.parse(query.get("filters")!)).toEqual(filters)
    }
    await expect(
      panel.getByTestId(includeCost ? "ask-cost" : "ask-period")
    ).toHaveAttribute("aria-pressed", "true")
    const answer = panel.getByTestId("aggregate-answer")
    await expect(answer).toBeVisible()
    if (includeCost)
      await expect(answer).toContainText(
        uiText("en-US", "traceAssistant.costQA.unsupported")
      )
    expect(queries).toHaveLength(2)
    expect(asks).toEqual([])
    expect(fixture.unexpected).toEqual([])
  })
}

test("local bill questions with excerpt consent use trace pricing and restart the cost session", async ({
  page,
}) => {
  const { fixture, panel, asks, askWithExcerpt } = await traceCostAssistant(
    page,
    true
  )
  // A trace total cannot answer a single-call payment question.
  const guidance = uiText("en-US", "traceAssistant.costQA.unsupported")
  const answers = panel.getByTestId("aggregate-answer")
  let count = 0
  for (const [q, expected] of [
    ["What was the total bill for this trace?", "USD 1.25"],
    ["这条 Trace 总共花了多少？", "USD 1.25"],
    ["How much could we save with 20% less usage?", "USD 0.25"],
    ["这条 Trace 花费了 2 个小时，总共花了多少？", "USD 1.25"],
    ["这次调用花了几个小时？实际付款是多少？", guidance],
    ["这次调用花了几个小时？账户余额扣了多少？", guidance],
  ]) {
    await askWithExcerpt(q)
    await expect(answers, q).toHaveCount(++count)
    await expect(answers.last(), q).toContainText(expected)
    await panel.getByTestId("page-scope").click()
    await expect(panel.getByTestId("trace-excerpts")).toHaveText(
      uiText("en-US", "traceAssistant.attach")
    )
  }
  await panel.locator("textarea").fill("What was the total cost in November?")
  await panel.locator("textarea").press("Enter")
  await expect(answers).toHaveCount(7)
  await expect(answers.last()).toContainText(
    uiText("en-US", "traceAssistant.costQA.unsupported")
  )
  await panel
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.clear"),
      exact: true,
    })
    .click()
  const field = panel.getByTestId("aggregate-input")
  await field.fill("What was the total bill?")
  await field.press("Enter")
  await expect(panel.getByTestId("aggregate-answer")).toContainText("USD 1.25")
  const reports = () =>
    fixture.writes
      .filter((w) => w.path.endsWith("/project/traces"))
      .map((w) => w.body as { session_id: string })
  await expect.poll(() => reports().length).toBe(8)
  expect(asks).toEqual([])
  const [first, second, savings, bill, payment, deduction, unsupported, fresh] =
    reports()
  expect(first).toMatchObject({
    turn: 1,
    mode: "local",
    state: "answered",
    attached: false,
  })
  expect(second).toMatchObject({
    turn: 2,
    mode: "local",
    state: "answered",
    attached: false,
    session_id: first.session_id,
  })
  expect(savings).toMatchObject({ turn: 3, state: "answered", attached: false })
  expect(bill).toMatchObject({
    turn: 4,
    mode: "local",
    state: "answered",
    attached: false,
  })
  expect([payment, deduction, unsupported]).toMatchObject([
    { turn: 5, mode: "local", state: "insufficient", attached: false },
    { turn: 6, mode: "local", state: "insufficient", attached: false },
    { turn: 7, state: "insufficient" },
  ])
  expect(fresh).toMatchObject({ turn: 1, state: "answered" })
  expect(fresh.session_id).not.toBe(first.session_id)
  expect(JSON.stringify(reports())).not.toMatch(
    /1\.25|Find the issue|total bill|花了多少/
  )
  expect(fixture.unexpected).toEqual([])
})

for (const action of ["Use current range", "Apply and query"]) {
  test(`${action} leaves a newer range draft out of the cost conversation`, async ({
    page,
  }) => {
    const { panel, open: cost, queries } = await setup(page)
    const period = panel.getByTestId("ask-period")
    const input = panel.getByTestId("aggregate-input")
    await period.click()
    await input.fill("How much did we spend in November 2026?")
    await input.press("Enter")
    const preview = panel.getByTestId("assistant-range")
    await expect(preview).toBeVisible()
    const draft = "Which model used the most tokens?"
    await input.fill(draft)
    await mockCalendarMetrics(page, queries)
    await preview.getByRole("button", { name: action }).click()
    await expect(cost).toHaveAttribute("aria-pressed", "true")
    await expect(panel.getByTestId("aggregate-answer")).toContainText(
      "USD 1.25"
    )
    await expect(input).toHaveValue("")
    await period.click()
    await expect(input).toHaveValue(draft)
  })
}

test("a pending month accepts a model follow-up before looking up the new groups", async ({
  page,
}) => {
  const { panel, queries } = await setup(page)
  const field = panel.locator("textarea")
  const ask = async (text: string) => {
    await field.fill(text)
    await field.press("Enter")
  }
  await ask("How much did we spend in November 2026?")
  const proposal = panel.getByTestId("assistant-range")
  await expect(proposal).toBeVisible()
  await ask("那 o3 呢？")
  await expect(proposal).toContainText("o3")
  expect(queries).toHaveLength(0)
  await page.route("**/spaces/space-a/signoz/traces/metrics?*", (route) => {
    const params = new URL(route.request().url()).searchParams
    queries.push(params)
    const data = metrics(true, reported)
    data.meta.from = Number(params.get("from"))
    data.meta.to = Number(params.get("to"))
    data.groups = ["a/o3", "b/o3"].map((value) => ({
      ...data.groups[0],
      value,
      callCount: 5,
      usage: {
        ...data.usage,
        costCoverage: {
          ...reported,
          billableCalls: 5,
          knownCostCalls: 5,
          reportedCalls: 5,
        },
      },
    }))
    return route.fulfill({ json: { code: 0, data } })
  })
  await proposal.getByRole("button", { name: "Apply and query" }).click()
  const choices = panel.getByTestId("assistant-options")
  await expect(choices.getByRole("button")).toHaveCount(2)
  await choices.getByText("b/o3").click()
  await expect(panel.getByTestId("aggregate-answer").last()).toContainText(
    "b/o3"
  )
  expect(queries).toHaveLength(2)
})

test("confirmed model cost survives empty periods and stays separate from window analysis", async ({
  page,
}) => {
  await page.clock.setFixedTime(new Date("2026-12-18T12:00:00Z"))
  const { panel, queries, open } = await setup(page)
  const [sep, nov] = await page.evaluate(() =>
    [8, 10].map((m) => new Date(2026, m, 1).getTime())
  )
  await page.route("**/spaces/space-a/signoz/traces/metrics?*", (route) => {
    const params = new URL(route.request().url()).searchParams
    queries.push(params)
    const from = Number(params.get("from")),
      to = Number(params.get("to"))
    const empty = from === sep || to === sep
    const data = metrics(
      true,
      empty
        ? {
            ...reported,
            billableCalls: 0,
            knownCostCalls: 0,
            reportedCalls: 0,
            knownSubtotal: "0",
          }
        : reported
    )
    Object.assign(data.meta, { from, to, totalItems: empty ? 0 : 1 })
    if (empty) {
      Object.assign(data, {
        traceCount: 0,
        generationCount: 0,
        spanCount: 0,
        errorRate: null,
        latencyMs: { count: 0, p95: null },
        coverage: {
          billableCalls: 0,
          knownUsageCalls: 0,
          knownTokens: 0,
          knownCostCalls: 0,
        },
        groups: [],
        timeseries: [],
      })
      Object.assign(data.usage, { input: 0, output: 0, total: 0 })
    } else {
      data.groups[0].value = "vendorA/o3"
      if (from === nov) {
        data.groups = ["0.50", "0.75"].map((total, index) => ({
          dimension: "model",
          value: index ? "vendorB/o3" : "vendorA/o3",
          callCount: 5,
          usage: {
            ...data.usage,
            cost: { ...data.usage.cost, total },
            costCoverage: {
              ...reported,
              billableCalls: 5,
              knownCostCalls: 5,
              reportedCalls: 5,
              knownSubtotal: total,
            },
          },
        }))
      }
    }
    return route.fulfill({ json: { code: 0, data } })
  })
  const input = panel.locator("textarea"),
    answer = panel.getByTestId("aggregate-answer"),
    preview = panel.getByTestId("assistant-range")
  async function ask(text: string) {
    await input.fill(text)
    await input.press("Enter")
  }
  async function confirm(text: string) {
    const before = queries.length
    await ask(text)
    await expect(preview).toContainText(text)
    expect(queries).toHaveLength(before)
    await preview.getByRole("button", { name: "Apply and query" }).click()
    await expect(panel.getByTestId("aggregate-turn")).toContainText(text)
    expect(queries).toHaveLength(before + 2)
    for (const q of queries.slice(before)) {
      expect(q.get("include_cost")).toBe("true")
      expect(JSON.parse(q.get("filters")!)).toEqual(filters)
    }
  }
  await ask("How much did o3 cost?")
  await expect(answer).toContainText("vendorA/o3")
  await page.route("**/spaces/space-a/signoz/traces/list", (route) => {
    if (Number(route.request().postDataJSON().from) !== sep)
      return route.fallback()
    return route.fulfill({
      json: {
        code: 0,
        data: {
          data: [],
          meta: {
            page: 1,
            limit: 20,
            totalItems: 0,
            totalPages: 0,
            complete: true,
          },
        },
      },
    })
  })
  await confirm("What about September?")
  await expect(answer).toContainText("No matching traces")
  await panel.getByTestId("ask-period").click()
  await expect(panel.getByTestId("aggregate-input")).toBeDisabled()
  await expect(answer).toHaveCount(0)
  await open.click()
  await expect(answer).toContainText("No matching traces")
  await confirm("And November?")
  await expect(answer).toContainText("vendorA/o3")
  await expect(answer).toContainText("0.50")
  const chart = panel.getByTestId("aggregate-turn").locator("figure")
  await expect(chart).toContainText("vendorA/o3")
  const result = [await answer.innerText(), await chart.innerText()]
  await confirm("What about September?")
  await confirm("How much did vendorA/o3 cost in November?")
  expect([await answer.innerText(), await chart.innerText()]).toEqual(result)
})
