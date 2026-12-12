import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const from = "2026-10-16T00:00:00Z"
const to = "2026-10-16T01:00:00Z"
const traceUrl = `/trace?spaceId=space-a&agent=Codex&from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`

const matchCounts = {
  "later-matches": 25,
  "empty-next": 20,
  "failed-next": 20,
  capped: 21,
}

async function mockLangfusePages(
  page: Page,
  scenario: keyof typeof matchCounts
) {
  await mcpPage(page, { navigate: false })
  await page.route("**/datasource-config", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { traceSources: ["langfuse"], defaultSource: "langfuse" },
      },
    })
  )
  await page.route(/\/lf\/traces\/(io|usage)$/, (route) =>
    route.fulfill({ json: { code: 0, data: { data: [] } } })
  )
  await page.route("**/lf/traces/list", (route) => {
    const request = route.request().postDataJSON()
    const limit = request.limit
    const start = (request.page - 1) * limit
    if (scenario === "failed-next" && request.page === 2) {
      return route.fulfill({
        status: 400,
        json: { code: 3012, message: "Failed to query traces" },
      })
    }
    const capped = scenario === "capped"
    const count =
      request.input_keyword === "Question" ? matchCounts[scenario] : 0
    const unknownNext = count > 0 && !capped && request.page === 1
    const observedCount = unknownNext ? limit : count
    const rows = Array.from({ length: count }, (_, i) => ({
      id: `trace-${i + 1}`,
      name: `Result ${i + 1}`,
      timestamp: new Date(Date.parse(to) - (i + 1) * 1000).toISOString(),
      environment: "test",
      input: "Question",
      output: "Answer",
      latency: 1,
      tags: ["alpha"],
      metadata: {},
      inputTokens: 10,
      outputTokens: 5,
      totalTokens: 15,
      observations: [],
      scores: [],
    }))
    return route.fulfill({
      json: {
        code: 0,
        data: {
          data: rows.slice(start, start + limit),
          meta: {
            page: request.page,
            limit,
            totalItems: observedCount,
            totalPages: Math.max(1, Math.ceil(observedCount / limit)),
            ...(request.input_keyword && {
              complete: !capped && !unknownNext,
              hasNext: unknownNext ? null : start + limit < count,
            }),
          },
        },
      },
    })
  })
}

test("Langfuse Next reaches five later matches in their original order", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mockLangfusePages(page, "later-matches")
  await page.goto(traceUrl)
  const search = page.getByRole("textbox", {
    name: uiText("en-US", "traceSearch.langfuseInputAria"),
  })
  await search.fill("Question")
  await search.press("Enter")

  const next = page.getByRole("link", { name: "Next", exact: true })
  const matches = page.getByRole("cell", { name: /^Result \d+$/ })
  await expect(matches).toHaveText(
    Array.from({ length: 20 }, (_, i) => `Result ${i + 1}`)
  )
  await expect(page.getByText("20 found so far").first()).toBeVisible()
  await expect(
    page.getByText("Select Next to check for more matches.")
  ).toBeVisible()
  await expect(next).toHaveAttribute("aria-disabled", "false")
  await expect(
    page.getByRole("link", { name: "Page 2", exact: true })
  ).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("unknown-next.png") })
  await next.scrollIntoViewIfNeeded()
  await page.screenshot({ path: testInfo.outputPath("unknown-next-pager.png") })

  await next.click()
  await expect(matches).toHaveText([
    "Result 21",
    "Result 22",
    "Result 23",
    "Result 24",
    "Result 25",
  ])
  await expect(page.getByText("25 total").first()).toBeVisible()
  await expect(next).toHaveAttribute("aria-disabled", "true")
  await page.screenshot({ path: testInfo.outputPath("last-five.png") })
})

test("Langfuse Previous returns from an exploratory empty page", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mockLangfusePages(page, "empty-next")
  await page.goto(
    `${traceUrl}&query_search_type=input&query_search_keyword=Question`
  )

  await expect(page.getByText("Result 20", { exact: true })).toBeVisible()
  await page.getByRole("link", { name: "Next", exact: true }).click()
  await expect(page.getByText("No matches on this page")).toBeVisible()
  await expect(page.getByText("20 total")).toBeVisible()
  const previous = page.getByRole("button", { name: "Previous", exact: true })
  await expect(previous).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath("empty-next.png") })
  await previous.click()
  await expect(page.getByText("Result 20", { exact: true })).toBeVisible()
})

test("Langfuse Previous returns from a failed exploratory page", async ({
  page,
}) => {
  await prepare(page)
  await mockLangfusePages(page, "failed-next")
  await page.goto(
    `${traceUrl}&query_search_type=input&query_search_keyword=Question`
  )

  await expect(page.getByText("Result 20", { exact: true })).toBeVisible()
  await page.getByRole("link", { name: "Next", exact: true }).click()
  await expect(
    page.getByRole("button", { name: "Retry", exact: true })
  ).toBeVisible({ timeout: 12_000 })
  await page.getByRole("button", { name: "Previous", exact: true }).click()
  await expect(page.getByText("Result 20", { exact: true })).toBeVisible()
})

test("Langfuse capped totals qualify the count and keep known pages reachable", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mockLangfusePages(page, "capped")
  await page.goto(
    `${traceUrl}&query_search_type=input&query_search_keyword=Question`
  )

  const next = page.getByRole("link", { name: "Next", exact: true })
  await expect(page.getByText("Result 20", { exact: true })).toBeVisible()
  await expect(next).toHaveAttribute("aria-disabled", "false")
  await next.click()
  await expect(page.getByText("Result 21", { exact: true })).toBeVisible()
  await expect(next).toHaveAttribute("aria-disabled", "true")
  await page.screenshot({ path: testInfo.outputPath("capped-last-page.png") })
  await expect(page.getByText("21 found so far")).toHaveCount(2)
  await expect(
    page.getByText("Narrow the time range to check for more matches.")
  ).toBeVisible()

  const search = page.getByRole("textbox", {
    name: uiText("en-US", "traceSearch.langfuseInputAria"),
  })
  await search.fill("absent")
  await search.press("Enter")
  await expect(page.getByText("0 found so far")).toBeVisible()
  await expect(page.getByText("No matches on this page")).toBeVisible()
  await expect(
    page.getByText(uiText("en-US", "traceSearch.emptyRangeTitle"))
  ).toHaveCount(0)
})

test("Langfuse shows a capacity error after one content request", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mockLangfusePages(page, "later-matches")
  let contentRequests = 0
  await page.route("**/lf/traces/list", (route) => {
    if (route.request().postDataJSON().content_types !== "mcp")
      return route.fallback()
    contentRequests += 1
    return route.fulfill({
      status: 413,
      json: { code: 3036, message: "Trace content scan limit is 500" },
    })
  })
  await page.goto(`${traceUrl}&content_types=mcp`)

  await expect(
    page.getByText(uiText("en-US", "traceFilters.queryCapacity"))
  ).toBeVisible()
  expect(contentRequests).toBe(1)
  await expect(
    page.getByRole("button", {
      name: uiText("en-US", "common.retry"),
      exact: true,
    })
  ).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("content-capacity.png") })
})
