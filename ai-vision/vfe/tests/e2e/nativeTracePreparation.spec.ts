import { readFileSync } from "node:fs"
import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

// Protocol fixtures exercise UI states; this is not a live database run.
const sample = JSON.parse(
  readFileSync(
    new URL(
      "../../../../docs/testing/evidence/trace-summary-pagination-20261212/recovered-page-20.json",
      import.meta.url
    ),
    "utf8"
  )
)

async function preparationPage(page: Page, language = "en-US") {
  await page.clock.install()
  await prepare(page, language)
  await mcpPage(page, { navigate: false })
  await page.route("**/api/v2/spaces/space-a/agents", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            {
              uuid: "agent",
              agent_product: "OpenCode",
              agent_name: "OpenCode",
              runtime_type: "opencode",
              category: "agent",
            },
          ],
          agent_types: [],
        },
      },
    })
  )
  const requests: Record<string, unknown>[] = []
  const ioRequests: string[] = []
  const detailRequests: string[] = []
  const state = { code: 3039, filteredReady: false }
  await page.route("**/signoz/traces/list", (route) => {
    const params = route.request().postDataJSON()
    requests.push(params)
    const filtered = state.filteredReady && !!params.keyword
    const code = filtered ? 0 : state.code
    if (code) {
      return route.fulfill({
        status: code === 3039 ? 503 : 409,
        headers: code === 3039 ? { "Retry-After": "2" } : {},
        json: { code, message: "Injected preparation state" },
      })
    }
    const result = structuredClone(sample)
    result.meta.queryMode = "prepared_summary"
    result.meta.queryContract = "native-trace-list-prepared-v1"
    if (filtered) {
      result.data = result.data.slice(0, 1)
      result.meta.totalItems = 1
      result.meta.totalPages = 1
    }
    return route.fulfill({ json: { code: 0, data: result } })
  })
  await page.route("**/signoz/traces/io", (route) => {
    ioRequests.push(route.request().url())
    return route.fulfill({ json: { code: 0, data: { data: [] } } })
  })
  await page.route("**/signoz/trace/*/detail*", (route) => {
    detailRequests.push(route.request().url())
    const id = sample.data[0].trace_id
    return route.fulfill({
      json: {
        code: 0,
        data: {
          ...trace,
          traceId: id,
          spans: trace.spans.map((span) => ({ ...span, trace_id: id })),
        },
      },
    })
  })
  const query = new URLSearchParams({
    spaceId: "space-a",
    agent: "OpenCode",
    agent_uuid: "agent",
    from: "2026-12-11T00:00:00.000Z",
    to: "2026-12-11T00:01:00.000Z",
  })
  const label = (key: string) => uiText(language, key)
  const rows = page.getByRole("row").filter({ hasText: "fixture" })
  await page.goto(`/trace?${query}`)
  return { state, requests, ioRequests, detailRequests, rows, label }
}

for (const language of ["en-US", "zh-CN", "ja-JP"] as const) {
  test(`preparing list becomes a bounded preview page; details load on demand (${language})`, async ({
    page,
  }, testInfo) => {
    const { state, requests, ioRequests, detailRequests, rows, label } =
      await preparationPage(page, language)
    const preparing = page.getByRole("status").filter({
      hasText: label("traceLabels.listPreparing"),
    })
    await expect(preparing).toBeVisible()
    await expect(rows).toHaveCount(0)
    await expect(
      page.getByText(label("traceLabels.noTraces"), { exact: true })
    ).toHaveCount(0)
    expect(ioRequests).toEqual([])
    expect(detailRequests).toEqual([])
    await page.screenshot({
      path: testInfo.outputPath(`summary-preparing-${language}.png`),
      animations: "disabled",
    })
    state.code = 0
    await page.clock.fastForward(2_000)
    await expect(rows).toHaveCount(20)
    await expect(preparing).toHaveCount(0)
    await expect(rows.first()).toContainText("360")
    await expect(rows.first()).toContainText("done")
    expect(requests).toHaveLength(2)
    expect(requests[1]).toEqual(requests[0])
    expect(ioRequests).toEqual([])
    expect(detailRequests).toEqual([])
    await rows.first().click()
    await expect.poll(() => detailRequests.length).toBe(1)
    expect(detailRequests[0]).toContain(
      `/trace/${sample.data[0].trace_id}/detail`
    )
    await expect(
      page
        .getByRole("dialog")
        .getByText("MCP decision workflow", { exact: true })
        .first()
    ).toBeVisible()
    expect(ioRequests).toEqual([])
  })
}

test("preparation retries stop, terminal failures do not auto-retry, and manual retry succeeds", async ({
  page,
}, testInfo) => {
  const { state, requests, rows, label } = await preparationPage(page)
  await expect(
    page.getByText(label("traceLabels.listPreparing"), { exact: true })
  ).toBeVisible()
  for (let attempt = 1; attempt <= 15; attempt++) {
    await page.clock.fastForward(2_000)
    await expect.poll(() => requests.length).toBe(attempt + 1)
  }
  await expect(
    page.getByText(label("traceLabels.listPreparationDelayed"))
  ).toBeVisible()
  await page.clock.fastForward(10_000)
  expect(requests).toHaveLength(16)
  await expect(rows).toHaveCount(0)
  const retry = page.getByRole("button", {
    name: label("common.retry"),
    exact: true,
  })
  state.code = 3040
  await retry.click()
  await expect(
    page.getByText(label("traceLabels.listPreparationFailed"))
  ).toBeVisible()
  await page.clock.fastForward(10_000)
  expect(requests).toHaveLength(17)
  await page.screenshot({
    path: testInfo.outputPath("summary-terminal-en-US.png"),
    animations: "disabled",
  })
  state.code = 0
  await retry.click()
  await expect(rows).toHaveCount(20)
  expect(requests).toHaveLength(18)
})

test("changing the Trace filter cancels pending preparation retries", async ({
  page,
}) => {
  const { state, requests, rows, label } = await preparationPage(page)
  await expect(
    page.getByText(label("traceLabels.listPreparing"), { exact: true })
  ).toBeVisible()
  state.filteredReady = true
  const input = page.getByRole("textbox", {
    name: label("traceSearch.types.traceId"),
    exact: true,
  })
  await input.fill(sample.data[0].trace_id)
  await input.press("Enter")
  await expect(rows).toHaveCount(1)
  await page.clock.fastForward(10_000)
  expect(requests.filter((request) => !request.keyword)).toHaveLength(1)
  expect(requests.filter((request) => !!request.keyword)).toHaveLength(1)
  await expect(
    page.getByText(label("traceLabels.listPreparing"), { exact: true })
  ).toHaveCount(0)
})
