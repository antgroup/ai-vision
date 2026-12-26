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

const localChargeChunks = [
  chargeQuestions.slice(0, 9),
  [...chargeQuestions.slice(9), "20 元，是从账户余额扣的吗？"],
]

for (const pricing of [true, false]) {
  const access = pricing ? "with" : "without"
  for (const [chunkIndex, questions] of localChargeChunks.entries()) {
    test(`local charge ${access} pricing access (${chunkIndex + 1}/${localChargeChunks.length})`, async ({
      page,
    }) => {
      const { fixture, panel, asks, askWithExcerpt } = await traceCostAssistant(
        page,
        pricing
      )
      const turns = panel.getByTestId("aggregate-turn")
      const answers = panel.getByTestId("aggregate-answer")
      let count = 0
      for (const question of questions) {
        const expectedCount = ++count
        const hasFollowUp = question === "账户余额扣了多少输入输出 Token 费？"
        const expectedFollowUpCount = hasFollowUp ? ++count : expectedCount
        await test.step(question, async () => {
          await askWithExcerpt(question)
          await expect(answers, question).toHaveCount(expectedCount)
          await expect(turns.last(), question).toContainText(question)
          const latest = answers.last()
          await expect(latest).toContainText(
            uiText("en-US", "traceAssistant.costQA.unsupported")
          )
          if (hasFollowUp) {
            await expect(latest).toContainText(
              uiText("en-US", "traceAssistant.costQA.payment")
            )
            await expect(latest).not.toContainText("1.25")
            await panel
              .getByTestId("aggregate-prompts")
              .getByRole("button")
              .first()
              .click()
            await expect(answers, question).toHaveCount(expectedFollowUpCount)
            await expect(answers.last()).toContainText("USD 1.25")
          }
          await panel.getByTestId("page-scope").click()
          await expect(panel.getByTestId("trace-excerpts")).toHaveText(
            uiText("en-US", "traceAssistant.attach")
          )
          expect(asks).toEqual([])
          expect(fixture.unexpected).toEqual([])
        })
      }
    })
  }

  test(`ordinary Ask ${access} pricing access`, async ({ page }) => {
    const { fixture, composer, asks } = await traceCostAssistant(page, pricing)
    for (const [index, question] of tokenQuestions.entries()) {
      await test.step(question, async () => {
        await composer.fill(question)
        await composer.press("Enter")
        await expect.poll(() => asks.length).toBe(index + 1)
        await expect(composer).toBeEditable()
        expect(asks[index]).toMatchObject({ question })
        expect(asks[index]).not.toHaveProperty("excerpts")
        expect(fixture.unexpected).toEqual([])
      })
    }
  })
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

function multiModelMetrics(
  current: boolean,
  options?: {
    currency?: string
    previousCurrency?: string
    previousAdditive?: boolean
    previousUnknown?: number
  }
) {
  const currency = current
    ? (options?.currency ?? "USD")
    : (options?.previousCurrency ?? options?.currency ?? "USD")
  const additive = current ? true : (options?.previousAdditive ?? true)
  const unknown = current ? 0 : (options?.previousUnknown ?? 0)
  const items = current
    ? [
        { value: "model-a", amount: "6", calls: 6 },
        { value: "model-b", amount: "100", calls: 10 },
        { value: "model-c", amount: "40", calls: 4 },
        { value: "model-d", amount: "50", calls: 5 }, // zero baseline
        { value: "model-s", amount: "60", calls: 6 },
        { value: "model-e", amount: "10", calls: 1 },
      ]
    : [
        { value: "model-a", amount: "2", calls: 2 },
        { value: "model-b", amount: "80", calls: 8 },
        { value: "model-c", amount: "100", calls: 10 },
        { value: "model-s", amount: "60", calls: 6 },
        { value: "model-e", amount: "10", calls: 1 },
      ]
  const totalCalls = items.reduce((sum, item) => sum + item.calls, 0)
  const totalAmount = current ? "266" : "252"
  const makeUsage = (amount: string, calls: number, missing: number) => {
    const costCoverage: CostCoverage = {
      ...reported,
      billableCalls: calls,
      knownCostCalls: calls - missing,
      reportedCalls: calls - missing,
      unknownCalls: missing,
      unknownReasons: missing ? { price_not_configured: missing } : {},
      knownSubtotal: additive ? amount : null,
      currency,
      additive,
    }
    const total = additive && !missing ? amount : null
    return {
      costCoverage,
      usage: {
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
          currency,
          source: "aggregate_unique_calls",
          reason: total === null ? "cost_missing" : null,
        },
      },
    }
  }
  const top = makeUsage(totalAmount, totalCalls, unknown)
  return {
    traceCount: items.length,
    spanCount: totalCalls + 1,
    generationCount: totalCalls,
    toolCount: 0,
    errorCount: 0,
    errorRate: 0,
    latencyMs: { count: 1, mean: 100, p95: 100 },
    coverage: {
      billableCalls: totalCalls,
      knownUsageCalls: totalCalls,
      knownTokens: 300,
      knownCostCalls: top.costCoverage.knownCostCalls,
    },
    costCoverage: top.costCoverage,
    usage: top.usage,
    groups: items.map((item, idx) => ({
      dimension: "model",
      value: item.value,
      callCount: item.calls,
      usage: makeUsage(item.amount, item.calls, idx === 0 ? unknown : 0).usage,
    })),
    timeseries: [
      {
        timestamp: new Date(current ? start : previousStart).toISOString(),
        callCount: totalCalls,
        usage: top.usage,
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
      totalItems: items.length,
    },
  }
}

type CustomModelItem = {
  value: string
  amount: string | null
  calls: number
  unknown?: number
}

function customWindowMetrics(
  current: boolean,
  items: CustomModelItem[],
  currency = "USD"
) {
  const totalCalls = items.reduce((sum, item) => sum + item.calls, 0)
  const totalUnknown = items.reduce((sum, item) => sum + (item.unknown ?? 0), 0)
  const knownSum = items.reduce(
    (sum, item) => sum + (item.amount === null ? 0 : Number(item.amount)),
    0
  )
  const topSubtotal =
    items.length === 1 && items[0].amount !== null
      ? items[0].amount
      : String(knownSum)
  const makeUsage = (amount: string | null, calls: number, missing: number) => {
    const costCoverage: CostCoverage = {
      ...reported,
      billableCalls: calls,
      knownCostCalls: calls - missing,
      reportedCalls: calls - missing,
      unknownCalls: missing,
      unknownReasons: missing ? { price_not_configured: missing } : {},
      knownSubtotal: amount,
      currency,
      additive: true,
    }
    const total = !missing && amount !== null ? amount : null
    return {
      costCoverage,
      usage: {
        input: 200,
        output: 100,
        total: 300,
        inputIncludesCache: true,
        cacheReadInput: null,
        cacheWriteInput: null,
        unknownReason: null,
        costCoverage,
        cost: {
          total,
          currency,
          source: "aggregate_unique_calls",
          reason: total === null ? "cost_missing" : null,
        },
      },
    }
  }
  const top = makeUsage(topSubtotal, totalCalls, totalUnknown)
  return {
    traceCount: items.length,
    spanCount: totalCalls + 1,
    generationCount: totalCalls,
    toolCount: 0,
    errorCount: 0,
    errorRate: 0,
    latencyMs: { count: 1, mean: 100, p95: 100 },
    coverage: {
      billableCalls: totalCalls,
      knownUsageCalls: totalCalls,
      knownTokens: 300,
      knownCostCalls: top.costCoverage.knownCostCalls,
    },
    costCoverage: top.costCoverage,
    usage: top.usage,
    groups: items.map((item) => ({
      dimension: "model",
      value: item.value,
      callCount: item.calls,
      usage: makeUsage(item.amount, item.calls, item.unknown ?? 0).usage,
    })),
    timeseries: [
      {
        timestamp: new Date(current ? start : previousStart).toISOString(),
        callCount: totalCalls,
        usage: top.usage,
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
      totalItems: items.length,
    },
  }
}

test("rank-by dropdown, chat direction sync (>5 models), combined scenarios, historical premise checks, guardrails, and empty directional growth", async ({
  page,
}, info) => {
  const { panel, open, result, queries, fixture } = await setup(page, "manage")
  // 6 comparable models (so model-c is 6th in signed growth) + 1 zero-baseline model-d.
  const previousItems: CustomModelItem[] = [
    { value: "model-a", amount: "2", calls: 2 },
    { value: "model-b", amount: "80", calls: 8 },
    { value: "model-f", amount: "40", calls: 4 },
    { value: "model-s", amount: "60", calls: 6 },
    { value: "model-e", amount: "10", calls: 1 },
    { value: "model-c", amount: "100", calls: 10 },
  ]
  const currentItems: CustomModelItem[] = [
    { value: "model-a", amount: "6", calls: 6 },
    { value: "model-b", amount: "100", calls: 10 },
    { value: "model-f", amount: "44", calls: 4 },
    { value: "model-s", amount: "60", calls: 6 },
    { value: "model-e", amount: "10", calls: 1 },
    { value: "model-c", amount: "40", calls: 4 },
    { value: "model-d", amount: "50", calls: 5 },
  ]
  let loader: (current: boolean) => unknown = (current) =>
    customWindowMetrics(current, current ? currentItems : previousItems)
  await page.route("**/spaces/space-a/signoz/traces/metrics?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    queries.push(query)
    const current = Number(query.get("from")) === start
    return route.fulfill({
      json: {
        code: 0,
        data: loader(current),
      },
    })
  })
  const refreshWith = async (next: (current: boolean) => unknown) => {
    loader = next
    const before = queries.length
    await result
      .getByTestId("cost-guidance")
      .getByRole("button", {
        name: uiText("en-US", "assistantPricing.refresh"),
      })
      .click()
    await expect.poll(() => queries.length).toBe(before + 2)
    await expect(panel.getByTestId("aggregate-turn")).toHaveCount(0)
  }
  await open.click()
  const select = result.getByTestId("cost-rank-mode")
  await expect(select).toHaveValue("current")

  // Switch dropdown through Increase -> Decrease -> Absolute movement -> Growth rate
  await select.selectOption("increase")
  const chart = result.getByTestId("cost-comparison-chart")
  await expect(chart).toBeVisible()
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-d"
  )
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "+USD 50.00"
  )
  await expect(
    chart.getByTestId("cost-comparison-zero-baseline").first()
  ).toBeVisible()

  await select.selectOption("decrease")
  await expect(chart.getByTestId("cost-comparison-row")).toHaveCount(1)
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-c"
  )
  await expect(chart.getByTestId("cost-comparison-delta").first()).toHaveText(
    "−USD 60.00"
  )

  await select.selectOption("movement")
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-c"
  )
  await expect(chart.getByTestId("cost-comparison-delta").first()).toHaveText(
    "−USD 60.00"
  )

  await select.selectOption("growth")
  // model-a ($2 -> $6, +200%) ranks #1 above model-b ($80 -> $100, +25%);
  // model-d (zero baseline) is excluded with an explicit footnote.
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-a"
  )
  await expect(chart.getByTestId("cost-comparison-growth").first()).toHaveText(
    "(+200.00%)"
  )
  await expect(chart.getByTestId("cost-comparison-note")).toContainText(
    "model-d"
  )
  await chart.scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("cost-ranking-growth-desktop.png"),
    animations: "disabled",
  })

  // Chat switches sync back to the dropdown and render 02A charts in turns
  const input = panel.getByTestId("aggregate-input")
  const turns = panel.getByTestId("aggregate-turn")
  const ask = async (q: string) => {
    await input.fill(q)
    await input.press("Enter")
    await expect(turns.last()).toContainText(q)
  }

  // Finding 5: undirected spending/cost change selects Absolute movement; increase selects +USD 50.
  await ask("Which model had the largest spending change?")
  await expect(select).toHaveValue("movement")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-c"
  )
  await expect(turns.last().getByTestId("cost-comparison-chart")).toContainText(
    "−USD 60.00"
  )

  await ask("Which model had the largest cost change?")
  await expect(select).toHaveValue("movement")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-c"
  )

  await ask("Which model had the largest spending increase?")
  await expect(select).toHaveValue("increase")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-d"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 50.00"
  )

  // Round-2 Finding 5: "absolute cost increase" keeps direction=increase (model-d +USD 50.00).
  await ask("Which model had the largest absolute cost increase?")
  await expect(select).toHaveValue("increase")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-d"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 50.00"
  )
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-d"
  )
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "+USD 50.00"
  )

  // Audit P1 #1: change nouns like decline map to decrease, and conflicting directions ask for clarification.
  await ask("Which model had the largest cost decline?")
  await expect(select).toHaveValue("decrease")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-c"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 60.00"
  )

  await ask("Which model had the largest cost increase or decrease?")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    uiText("en-US", "traceAssistant.costQA.ambiguousRank")
  )
  await expect(
    panel.getByTestId("assistant-options").getByRole("button").first()
  ).toBeVisible()

  await ask("What about by growth rate?")
  await expect(select).toHaveValue("growth")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-a"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "+200.00%"
  )

  // Finding 6: percentage decrease aligns overview and reply on model-c (-60%) even with 6 comparable models.
  await ask("Which model had the largest percentage decrease in cost?")
  await expect(select).toHaveValue("growth")
  const replyChart = turns.last().getByTestId("cost-comparison-chart")
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-c"
  )
  await expect(chart.getByTestId("cost-comparison-growth").first()).toHaveText(
    "(−60.00%)"
  )
  await expect(
    replyChart.getByTestId("cost-comparison-row").first()
  ).toContainText("model-c")
  await expect(
    replyChart.getByTestId("cost-comparison-growth").first()
  ).toHaveText("(−60.00%)")
  const expectedDecreaseTitle = uiText(
    "en-US",
    "traceAssistant.costQA.comparisonTitle.growthDecrease"
  )
  await expect(chart.locator("figcaption")).toHaveText(expectedDecreaseTitle)
  await expect(replyChart.locator("figcaption")).toHaveText(
    expectedDecreaseTitle
  )
  // Manual dropdown switch resets growth direction back to default signed order (model-a +200%).
  await select.selectOption("increase")
  await select.selectOption("growth")
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-a"
  )
  await expect(chart.getByTestId("cost-comparison-growth").first()).toHaveText(
    "(+200.00%)"
  )

  // Round-2 Finding 5: negative percentage change aligns both charts on model-c (−60.00%).
  await ask(
    "Which model had the largest negative percentage change in spending?"
  )
  await expect(select).toHaveValue("growth")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-c"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "−60.00%"
  )
  await expect(chart.getByTestId("cost-comparison-row").first()).toContainText(
    "model-c"
  )
  await expect(chart.getByTestId("cost-comparison-growth").first()).toHaveText(
    "(−60.00%)"
  )
  const negPctReplyChart = turns.last().getByTestId("cost-comparison-chart")
  await expect(
    negPctReplyChart.getByTestId("cost-comparison-row").first()
  ).toContainText("model-c")
  await expect(
    negPctReplyChart.getByTestId("cost-comparison-growth").first()
  ).toHaveText("(−60.00%)")

  // Finding 3: combined ranking + usage scenario resolves requested ranking criterion first.
  await ask(
    "What if we increase usage by 20% for the model with the highest spend growth percentage?"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-a"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 7.20"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).not.toContainText(
    "120.00"
  )

  // Round-2 Finding 3: "total" as measure modifier stays scoped to ranked model-a (USD 7.20),
  // whereas an explicit all-models request scales total spend (USD 310 -> USD 372.00).
  await ask(
    "What if we increase usage by 20% for the model with the highest total spend growth percentage?"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-a"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 7.20"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).not.toContainText(
    "372.00"
  )

  await ask("What if we increase overall usage by 20%?")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 372.00"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).not.toContainText(
    "model-a"
  )

  // Round-2 Finding 5: +20% on largest absolute cost increase scales model-d (USD 50 -> USD 60.00).
  await ask(
    "What if we increase usage by 20% for the model with the largest absolute cost increase?"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-d"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 60.00"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).not.toContainText(
    "48.00"
  )

  await ask(
    "What if we increase usage by 20% for the model whose spend grew fastest?"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-a"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 7.20"
  )

  await ask(
    "What if we increase usage by 20% for the model with the highest current spend?"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-b"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 120.00"
  )

  await ask("Which model had the highest spend growth percentage?")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-a"
  )
  await ask("What if we increase its usage by 20%?")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "model-a"
  )
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 7.20"
  )

  // Usage scenarios on model-s (USD 60 baseline): reduce by, reduce to, increase by (>100%)
  await ask("How much did model-s cost?")
  await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
    "USD 60.00"
  )
  for (const [q, expected] of [
    ["What if we reduce its usage by 20%?", "USD 48.00"],
    ["What if we reduce its usage to 20%?", "USD 12.00"],
    ["What if we increase its usage by 20%?", "USD 72.00"],
    ["What if we increase its usage by 150%?", "USD 150.00"],
    ["What if we reduce its usage to 0%?", "USD 0.00"],
    ["What if we reduce its usage to 100%?", "USD 60.00"],
    [
      "If we reduce model-s usage by 20%, what would the actual cost be?",
      "USD 48.00",
    ],
  ]) {
    await ask(q)
    await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
      expected
    )
    await expect(
      turns.last().getByTestId("ava-plot-column").locator("canvas")
    ).toBeVisible()
  }

  // Finding 4: historical premise check reports measured change without projecting USD 48.00.
  await ask(
    "Please check if model-c usage is increased by 20%. What was the actual cost change?"
  )
  const f4 = turns.last().getByTestId("aggregate-answer")
  await expect(f4).toContainText("model-c")
  await expect(f4).toContainText("USD 100.00")
  await expect(f4).toContainText("USD 40.00")
  await expect(f4).toContainText("−USD 60.00")
  await expect(f4).toContainText("−60.00%")
  await expect(f4).toContainText(
    uiText("en-US", "traceAssistant.costQA.usagePremiseUnverified")
  )
  await expect(f4).not.toContainText("48.00")

  // Round-2 Finding 4: declarative observed premise + "actual total cost change" stays measured (NOT USD 48.00).
  await ask(
    "We saw model-c usage rise by 20%. What is the actual total cost change?"
  )
  const f4Observed = turns.last().getByTestId("aggregate-answer")
  await expect(f4Observed).toContainText("model-c")
  await expect(f4Observed).toContainText("USD 100.00")
  await expect(f4Observed).toContainText("USD 40.00")
  await expect(f4Observed).toContainText("−USD 60.00")
  await expect(f4Observed).toContainText("−60.00%")
  await expect(f4Observed).toContainText(
    uiText("en-US", "traceAssistant.costQA.usagePremiseUnverified")
  )
  await expect(f4Observed).not.toContainText("48.00")

  const askCounted = async (q: string) => {
    const count = await turns.count()
    await input.fill(q)
    await input.press("Enter")
    await expect(turns).toHaveCount(count + 1)
  }

  // Guardrail 1: previous-period overlap
  await test.step("guardrail: previous-period overlap", async () => {
    await select.selectOption("current")
    await refreshWith((current) =>
      multiModelMetrics(current, { previousAdditive: false })
    )
    await expect(result).toContainText(
      uiText("en-US", "traceAssistant.cost.overlap")
    )
    await select.selectOption("growth")
    await expect(result.getByTestId("cost-rank-guardrail")).toContainText(
      uiText("en-US", "traceAssistant.cost.overlap")
    )
    await expect(result.getByTestId("cost-comparison-chart")).toHaveCount(0)
    await askCounted("Which model had the largest cost change?")
    await expect(turns.last().getByTestId("aggregate-answer")).toContainText(
      /overlap/i
    )
  })

  // Guardrail 2: mixed currencies (USD previous vs JPY current)
  await test.step("guardrail: mixed currencies (USD vs JPY)", async () => {
    await refreshWith((current) =>
      multiModelMetrics(current, { previousCurrency: "USD", currency: "JPY" })
    )
    await select.selectOption("movement")
    await expect(result.getByTestId("cost-rank-guardrail")).toContainText(
      /JPY.*USD/
    )
    await expect(result.getByTestId("cost-comparison-chart")).toHaveCount(0)
  })

  // Guardrail 3: single native currency JPY (no USD conversion)
  await test.step("guardrail: single native currency JPY", async () => {
    await refreshWith((current) =>
      multiModelMetrics(current, { currency: "JPY" })
    )
    await select.selectOption("movement")
    await expect(result.getByTestId("cost-comparison-chart")).toContainText(
      "−JPY 60"
    )
    await expect(result.getByTestId("cost-comparison-chart")).not.toContainText(
      "USD"
    )
  })

  // Finding 1A: classic-1 absent in partial current period.
  await test.step("Finding 1A: missing model in partial current period", async () => {
    await refreshWith((current) =>
      customWindowMetrics(
        current,
        current
          ? [
              { value: "other-1", amount: "40", calls: 1 },
              { value: "private-2", amount: null, calls: 1, unknown: 1 },
            ]
          : [{ value: "classic-1", amount: "100", calls: 1 }]
      )
    )
    await askCounted("How did classic-1 spend change?")
    const ansA = await turns.last().getByTestId("aggregate-answer").innerText()
    expect(ansA).toContain("No calls for classic-1 in Current")
    expect(ansA).toContain("Current · All models")
    expect(ansA).not.toMatch(/Current\s*·\s*classic-1/i)
  })

  // Finding 1B: reversed period order (classic-1 absent in partial previous period).
  await test.step("Finding 1B: missing model in partial previous period", async () => {
    await refreshWith((current) =>
      customWindowMetrics(
        current,
        current
          ? [{ value: "classic-1", amount: "100", calls: 1 }]
          : [
              { value: "other-1", amount: "40", calls: 1 },
              { value: "private-2", amount: null, calls: 1, unknown: 1 },
            ]
      )
    )
    await askCounted("How did classic-1 spend change?")
    const ansB = await turns.last().getByTestId("aggregate-answer").innerText()
    expect(ansB).toContain("No calls for classic-1 in Previous")
    expect(ansB).toContain("Previous · All models")
    expect(ansB).not.toMatch(/Previous\s*·\s*classic-1/i)
  })

  // Finding 7A: all 5 comparable models flat/up + only model-d zero baseline.
  await test.step("Finding 7A: empty directional growth decrease vs zero baseline", async () => {
    await refreshWith((current) =>
      customWindowMetrics(
        current,
        current
          ? [
              { value: "model-a", amount: "6", calls: 6 },
              { value: "model-b", amount: "100", calls: 10 },
              { value: "model-c", amount: "40", calls: 4 },
              { value: "model-d", amount: "50", calls: 5 },
              { value: "model-s", amount: "60", calls: 6 },
              { value: "model-e", amount: "10", calls: 1 },
            ]
          : [
              { value: "model-a", amount: "2", calls: 2 },
              { value: "model-b", amount: "80", calls: 8 },
              { value: "model-c", amount: "20", calls: 2 },
              { value: "model-s", amount: "60", calls: 6 },
              { value: "model-e", amount: "10", calls: 1 },
            ]
      )
    )
    await askCounted("Which model had the largest percentage decrease in cost?")
    const decAns = turns.last().getByTestId("aggregate-answer")
    await expect(decAns).toContainText(
      uiText("en-US", "traceAssistant.costQA.noGrowthDecrease")
    )
    await expect(decAns).toContainText("model-d")
    await expect(decAns).not.toContainText(/every model had a zero/i)
    const overviewEmpty = result.getByTestId("cost-rank-empty")
    await expect(overviewEmpty).toContainText(
      uiText("en-US", "traceAssistant.cost.noChangeMatch.growthDecrease")
    )
    await expect(overviewEmpty).toContainText("model-d")
  })

  // Finding 7B (inverse): all comparable flat/down + only model-d zero baseline.
  await test.step("Finding 7B: empty directional growth increase vs zero baseline", async () => {
    await refreshWith((current) =>
      customWindowMetrics(
        current,
        current
          ? [
              { value: "model-a", amount: "6", calls: 2 },
              { value: "model-b", amount: "80", calls: 8 },
              { value: "model-c", amount: "40", calls: 4 },
              { value: "model-d", amount: "50", calls: 5 },
            ]
          : [
              { value: "model-a", amount: "10", calls: 2 },
              { value: "model-b", amount: "100", calls: 10 },
              { value: "model-c", amount: "100", calls: 10 },
            ]
      )
    )
    await askCounted("Which model had the largest percentage increase in cost?")
    const incAns = turns.last().getByTestId("aggregate-answer")
    await expect(incAns).toContainText(
      uiText("en-US", "traceAssistant.costQA.noGrowthIncrease")
    )
    await expect(incAns).toContainText("model-d")
    await expect(incAns).not.toContainText(/every model had a zero/i)
  })
  expect(fixture.unexpected).toEqual([])
})

test("usage scenarios stay strictly local even with a model selected and excerpt attached", async ({
  page,
}) => {
  const { fixture, panel, asks, askWithExcerpt } = await traceCostAssistant(
    page,
    true
  )
  const paymentNotice = uiText("en-US", "traceAssistant.costQA.payment")
  const answers = panel.getByTestId("aggregate-answer")
  let count = 0
  for (const [q, expected, extra] of [
    ["How much did we pay?", "USD 1.25", paymentNotice],
    ["How much did they charge us?", "USD 1.25", paymentNotice],
    ["How much were we charged?", "USD 1.25", paymentNotice],
    [
      "If we double usage, how much will we pay?",
      uiText("en-US", "traceAssistant.costQA.reduction"),
    ],
    ["What if we reduce usage to 20%?", "USD 0.25"],
    ["What if we increase usage by 150%?", "USD 3.13"],
    ["If usage rises by 20%, how much will we pay?", "USD 1.50"],
    ["If usage goes up by 20%, how much will we pay?", "USD 1.50"],
    ["把用量降到基线的 20%，费用是多少？", "USD 0.25"],
    ["如果用量降到 20%，费用是多少？", "USD 0.25"],
    ["如果把用量降到基线的 20% 呢？", "USD 0.25"],
  ] as const) {
    await askWithExcerpt(q)
    await expect(answers, q).toHaveCount(++count)
    await expect(answers.last(), q).toContainText(expected)
    if (extra) await expect(answers.last(), q).toContainText(extra)
    await panel.getByTestId("page-scope").click()
    await expect(panel.getByTestId("trace-excerpts")).toHaveText(
      uiText("en-US", "traceAssistant.attach")
    )
  }
  await panel.getByTestId("ask-cost").click()
  await panel
    .getByRole("button", {
      name: uiText("en-US", "traceAssistant.clear"),
      exact: true,
    })
    .click()
  await expect(answers).toHaveCount(0)
  count = 0
  const costInput = panel.getByTestId("aggregate-input")
  for (const [q, expected, extra] of [
    ["How much did they charge us?", "USD 1.25", paymentNotice],
    ["How much were we charged?", "USD 1.25", paymentNotice],
    ["If usage goes up by 20%, how much will we pay?", "USD 1.50"],
    ["如果把用量降到基线的 20% 呢？", "USD 0.25"],
  ] as const) {
    await costInput.fill(q)
    await costInput.press("Enter")
    await expect(answers, q).toHaveCount(++count)
    await expect(answers.last(), q).toContainText(expected)
    if (extra) await expect(answers.last(), q).toContainText(extra)
  }

  await test.step("Finding 2A & 2B stay strictly local in Q&A with excerpt and in Cost", async () => {
    const unsupportedNotice = uiText(
      "en-US",
      "traceAssistant.costQA.unsupported"
    )
    const finding2Cases = [
      {
        q: "How much were we charged at the end of this run?",
        mustInclude: ["USD 1.25", paymentNotice],
        mustNotInclude: [] as string[],
      },
      {
        q: "这条轨迹扣了多少费？",
        mustInclude: [paymentNotice, unsupportedNotice],
        mustNotInclude: ["1.25"],
      },
      {
        q: "这条轨迹扣了多少费?",
        mustInclude: [paymentNotice, unsupportedNotice],
        mustNotInclude: ["1.25"],
      },
    ] as const

    await panel
      .getByRole("button", {
        name: uiText("en-US", "traceAssistant.clear"),
        exact: true,
      })
      .click()
    await expect(answers).toHaveCount(0)
    await panel.getByTestId("page-scope").click()

    let stepCount = 0
    for (const item of finding2Cases) {
      await askWithExcerpt(item.q)
      await expect(answers, item.q).toHaveCount(++stepCount)
      for (const expected of item.mustInclude) {
        await expect(answers.last(), item.q).toContainText(expected)
      }
      for (const forbidden of item.mustNotInclude) {
        await expect(answers.last(), item.q).not.toContainText(forbidden)
      }
      await panel.getByTestId("page-scope").click()
      await expect(panel.getByTestId("trace-excerpts")).toHaveText(
        uiText("en-US", "traceAssistant.attach")
      )
    }

    await panel.getByTestId("ask-cost").click()
    await panel
      .getByRole("button", {
        name: uiText("en-US", "traceAssistant.clear"),
        exact: true,
      })
      .click()
    await expect(answers).toHaveCount(0)

    stepCount = 0
    for (const item of finding2Cases) {
      await costInput.fill(item.q)
      await costInput.press("Enter")
      await expect(answers, item.q).toHaveCount(++stepCount)
      for (const expected of item.mustInclude) {
        await expect(answers.last(), item.q).toContainText(expected)
      }
      for (const forbidden of item.mustNotInclude) {
        await expect(answers.last(), item.q).not.toContainText(forbidden)
      }
    }
  })

  expect(asks).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("02A cost comparison chart fits cleanly across locales, themes, and viewports", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1280, height: 844 })
  await prepare(page, "ja-JP")
  await page.addInitScript(() => {
    localStorage.setItem("theme", "light")
    document.documentElement.classList.remove("dark")
  })
  await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read", "model_pricing.read"],
  })
  await page.route("**/spaces/space-a/signoz/traces/list", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          data: [],
          meta: { page: 1, limit: 20, totalItems: 0, totalPages: 0 },
        },
      },
    })
  )
  const metricsSource = {
    load: (current: boolean): unknown => multiModelMetrics(current),
  }
  const metricFetches: number[] = []
  await page.route("**/spaces/space-a/signoz/traces/metrics?*", (route) => {
    metricFetches.push(1)
    const query = new URL(route.request().url()).searchParams
    const current = Number(query.get("from")) === start
    return route.fulfill({
      json: { code: 0, data: metricsSource.load(current) },
    })
  })
  await page.goto(
    `/trace?spaceId=space-a&agent=Codex&from=${from}&to=${to}&env=production`
  )
  await page.getByTestId("trace-assistant-open").click()
  const panel = page.getByTestId("trace-assistant")
  const select = panel.getByTestId("cost-rank-mode")
  const chart = panel.getByTestId("cost-comparison-chart")

  const switchLocaleAndTheme = async (
    fromLocale: "ja-JP" | "zh-CN",
    toLocale: "zh-CN" | "en-US",
    toLangKey: "zh" | "en",
    nextTheme: "light" | "dark"
  ) => {
    await page.setViewportSize({ width: 1280, height: 844 })
    const userButton = page.getByRole("button", {
      name: "Reviewer",
      exact: true,
    })
    await userButton.click()
    await page
      .getByRole("menuitem", {
        name: uiText(fromLocale, "user.language"),
        exact: true,
      })
      .click()
    await page
      .getByRole("menuitem", {
        name: uiText(fromLocale, `language.${toLangKey}`),
        exact: true,
      })
      .click()
    await expect
      .poll(() => page.evaluate(() => document.documentElement.lang))
      .toBe(toLocale)

    await userButton.click()
    await page
      .getByRole("menuitem", {
        name: uiText(toLocale, "user.theme"),
        exact: true,
      })
      .click()
    await page
      .getByRole("menuitem", {
        name: uiText(toLocale, `theme.${nextTheme}`),
        exact: true,
      })
      .click()
    await expect
      .poll(() =>
        page.evaluate(() => document.documentElement.classList.contains("dark"))
      )
      .toBe(nextTheme === "dark")
  }

  const assertGrowthChartFits = async (
    locale: "ja-JP" | "zh-CN" | "en-US",
    theme: "light" | "dark",
    width: number,
    screenshot: boolean
  ) => {
    await page.setViewportSize({ width, height: 844 })
    await panel.getByTestId("ask-cost").click()
    await select.selectOption("growth")
    await expect(chart).toBeVisible()
    await expect(chart).toContainText("+200.00%")
    await expect(chart.locator("figcaption")).toHaveText(
      uiText(locale, "traceAssistant.costQA.comparisonTitle.growth")
    )
    const overflow = await chart.evaluate(
      (el) => el.scrollWidth > el.clientWidth + 1
    )
    expect(overflow).toBe(false)
    if (screenshot) {
      await chart.scrollIntoViewIfNeeded()
      await page.screenshot({
        path: info.outputPath(`cost-02a-${locale}-${theme}-${width}.png`),
        animations: "disabled",
      })
    }
  }

  // 1. Desktop (1280px) in ja-JP light
  await test.step("ja-JP (light, 1280px)", async () => {
    await assertGrowthChartFits("ja-JP", "light", 1280, true)
  })

  // 2. Narrow (390px) in zh-CN dark
  await test.step("zh-CN (dark, 390px)", async () => {
    await switchLocaleAndTheme("ja-JP", "zh-CN", "zh", "dark")
    await assertGrowthChartFits("zh-CN", "dark", 390, true)
  })

  // 3. Tablet (768px) and Narrow (390px) in en-US light
  await test.step("en-US (light, 768px & 390px)", async () => {
    await switchLocaleAndTheme("zh-CN", "en-US", "en", "light")
    await assertGrowthChartFits("en-US", "light", 768, false)
    await assertGrowthChartFits("en-US", "light", 390, true)
  })

  // Finding 8: on narrow 390px en-US panel, verify Finding 3 total-266 parity (USD 7.20 vs USD 319.20)
  // and identical SVG track widths / monotonic fill pixel widths without extra page reloads.
  await test.step("en-US (390px) Finding 3 total-266 parity", async () => {
    const chatInput = panel.getByTestId("aggregate-input")
    const chatTurns = panel.getByTestId("aggregate-turn")
    await chatInput.fill(
      "What if we increase usage by 20% for the model with the highest total spend growth percentage?"
    )
    await chatInput.press("Enter")
    await expect(
      chatTurns.last().getByTestId("aggregate-answer")
    ).toContainText("model-a")
    await expect(
      chatTurns.last().getByTestId("aggregate-answer")
    ).toContainText("USD 7.20")
    await expect(
      chatTurns.last().getByTestId("aggregate-answer")
    ).not.toContainText("319.20")
    await chatInput.fill(
      "What if we increase total usage across all models by 20%?"
    )
    await chatInput.press("Enter")
    await expect(
      chatTurns.last().getByTestId("aggregate-answer")
    ).toContainText("USD 319.20")
    await expect(
      chatTurns.last().getByTestId("aggregate-answer")
    ).not.toContainText("model-a")
  })

  const narrowCases: {
    model: string
    prev: CustomModelItem[]
    curr: CustomModelItem[]
    relation: "gt" | "eq"
  }[] = [
    {
      model: "tiny-model",
      prev: [{ value: "tiny-model", amount: "0.00001", calls: 1 }],
      curr: [{ value: "tiny-model", amount: "0.0000100123", calls: 1 }],
      relation: "gt",
    },
    {
      model: "large-model",
      prev: [{ value: "large-model", amount: "1000", calls: 10 }],
      curr: [{ value: "large-model", amount: "1001.23", calls: 10 }],
      relation: "gt",
    },
    {
      model: "flat-model",
      prev: [{ value: "flat-model", amount: "42", calls: 4 }],
      curr: [{ value: "flat-model", amount: "42", calls: 4 }],
      relation: "eq",
    },
  ]
  for (const item of narrowCases) {
    await test.step(`en-US (390px) SVG track/fill width: ${item.model}`, async () => {
      metricsSource.load = (current) =>
        customWindowMetrics(current, current ? item.curr : item.prev)
      const before = metricFetches.length
      await panel
        .getByTestId("cost-guidance")
        .getByRole("button", {
          name: uiText("en-US", "assistantPricing.refresh"),
        })
        .click()
      await expect.poll(() => metricFetches.length).toBe(before + 2)
      await select.selectOption("growth")
      await expect(chart).toContainText(item.model)
      const measured = await chart.evaluate((el) => {
        const svgs = Array.from(el.querySelectorAll("svg"))
        const bars = svgs.map((svg) => {
          const rects = Array.from(svg.querySelectorAll("rect"))
          const fill = rects[rects.length - 1]
          return {
            trackWidth: svg.getBoundingClientRect().width,
            fillWidth: fill ? fill.getBoundingClientRect().width : 0,
          }
        })
        return { overflow: el.scrollWidth > el.clientWidth + 1, bars }
      })
      expect(measured.overflow).toBe(false)
      expect(measured.bars).toHaveLength(2)
      const [prevBar, currBar] = measured.bars
      expect(Math.abs(currBar.trackWidth - prevBar.trackWidth)).toBeLessThan(
        0.5
      )
      if (item.relation === "gt") {
        expect(currBar.fillWidth).toBeGreaterThan(prevBar.fillWidth)
      } else {
        expect(Math.abs(currBar.fillWidth - prevBar.fillWidth)).toBeLessThan(
          0.5
        )
      }
    })
  }
})
