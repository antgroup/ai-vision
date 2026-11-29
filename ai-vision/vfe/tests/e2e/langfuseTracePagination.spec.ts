import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const from = "2026-10-16T00:00:00Z"
const to = "2026-10-16T01:00:00Z"
const traceUrl = `/trace?spaceId=space-a&agent=Codex&from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`

async function mockLangfusePages(page: Page, complete: boolean) {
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
    const count = request.input_keyword === "Question" ? 21 : 0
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
            totalItems: count,
            totalPages: Math.max(1, Math.ceil(count / limit)),
            ...(request.input_keyword && { complete }),
          },
        },
      },
    })
  })
}

test("Langfuse input matches stay reachable with consistent exact totals", async ({
  page,
}) => {
  await prepare(page)
  await mockLangfusePages(page, true)
  await page.goto(traceUrl)
  const search = page.getByRole("textbox", {
    name: uiText("en-US", "traceSearch.langfuseInputAria"),
  })
  await search.fill("Question")
  await search.press("Enter")

  const next = page.getByRole("link", { name: "Next", exact: true })
  await expect(page.getByText("21 total").first()).toBeVisible()
  await expect(next).toHaveAttribute("aria-disabled", "false")
  await next.click()
  await expect(page.getByText("Result 21", { exact: true })).toBeVisible()
  await expect(page.getByText("21 total").first()).toBeVisible()
  await expect(next).toHaveAttribute("aria-disabled", "true")
})

test("Langfuse capped totals qualify the count and keep known pages reachable", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mockLangfusePages(page, false)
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
  await expect(page.getByText("21 found within the scan limit")).toHaveCount(2)
  await expect(
    page.getByText("Narrow the time range to check for more matches.")
  ).toBeVisible()

  const search = page.getByRole("textbox", {
    name: uiText("en-US", "traceSearch.langfuseInputAria"),
  })
  await search.fill("absent")
  await search.press("Enter")
  await expect(page.getByText("0 found within the scan limit")).toBeVisible()
  await expect(page.getByText("No matches on this page")).toBeVisible()
  await expect(
    page.getByText(uiText("en-US", "traceSearch.emptyRangeTitle"))
  ).toHaveCount(0)
})
