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

async function preparationPage(
  page: Page,
  language = "en-US",
  options: { query?: Record<string, string>; navigate?: boolean } = {}
) {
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
    ...options.query,
  })
  const label = (key: string) => uiText(language, key)
  const rows = page.getByRole("row").filter({ hasText: "fixture" })
  const url = `/trace?${query}`
  if (options.navigate !== false) await page.goto(url)
  return { state, requests, ioRequests, detailRequests, rows, label, url }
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

test("prepared pagination and filter changes retain scope and discard an in-flight older list", async ({
  page,
}) => {
  const { ioRequests, detailRequests, rows, label, url } =
    await preparationPage(page, "en-US", {
      navigate: false,
      query: { env: "prod", min_duration_ms: "1000" },
    })
  const requests: Record<string, unknown>[] = []
  const started = Promise.withResolvers<void>()
  const release = Promise.withResolvers<void>()
  let delayPageTwo = false
  const target = sample.data[0].trace_id
  const endpoint = "**/signoz/traces/list"
  // Reuse captured bounded summaries, with distinct names to identify which
  // fixture response the real list displays. This is an interaction test.
  await page.route(endpoint, async (route) => {
    const params = route.request().postDataJSON()
    requests.push(params)
    const filtered = params.keyword === target
    const delayed = delayPageTwo && params.page === 2 && !filtered
    const result = structuredClone(sample)
    result.meta.page = params.page
    if (filtered) {
      result.data = result.data.slice(0, 1)
      result.meta.totalItems = 1
      result.meta.totalPages = 1
    }
    const name = filtered
      ? "filtered fixture"
      : delayed
        ? "stale fixture"
        : `page ${params.page} fixture`
    for (const row of result.data) row.name = name
    if (delayed) {
      started.resolve()
      await release.promise
    }
    await route.fulfill({ json: { code: 0, data: result } })
  })
  const noDetailReads = () => {
    expect(ioRequests).toEqual([])
    expect(detailRequests).toEqual([])
  }
  try {
    await page.goto(url)
    await expect(rows).toHaveCount(20)
    await expect(rows.first()).toContainText("page 1 fixture")
    const first = requests[0]
    expect(first).toMatchObject({
      page: 1,
      limit: 20,
      agent_uuid: "agent",
      from: "2026-12-11T00:00:00.000Z",
      to: "2026-12-11T00:01:00.000Z",
      filters: expect.arrayContaining([
        { field: "environment", op: "=", value: "prod" },
        { field: "duration_ms", op: ">=", value: 1000 },
      ]),
    })
    noDetailReads()
    const pagination = page.getByRole("navigation", {
      name: label("dashboard.selectPage"),
    })
    await pagination
      .getByRole("link", { name: label("common.next"), exact: true })
      .click()
    await expect(rows.first()).toContainText("page 2 fixture")
    expect(requests[1]).toEqual({ ...first, page: 2 })
    noDetailReads()

    delayPageTwo = true
    await page
      .getByRole("button", { name: label("common.refresh"), exact: true })
      .click()
    await started.promise
    expect(requests[2]).toEqual(requests[1])
    const search = page.getByRole("textbox", {
      name: label("traceSearch.types.traceId"),
      exact: true,
    })
    await search.fill(target)
    await search.press("Enter")
    await expect(rows).toHaveCount(1)
    await expect(rows.first()).toContainText("filtered fixture")
    expect(requests[3]).toEqual({ ...first, keyword: target, page: 1 })
    await expect(
      pagination.getByRole("link", {
        name: label("common.page").replace("{{page}}", "1"),
        exact: true,
      })
    ).toHaveAttribute("aria-current", "page")
    noDetailReads()

    // Logical cancellation must discard the old result even though its HTTP
    // response still drains to release the shared native-query slot.
    const drained = page.waitForResponse(
      (response) =>
        response.url().endsWith("/signoz/traces/list") &&
        response.request().postDataJSON().page === 2
    )
    release.resolve()
    await (await drained).finished()
    await page.clock.fastForward(10_000)
    await expect(rows).toHaveCount(1)
    await expect(rows.first()).toContainText("filtered fixture")
    await expect(page.getByText("stale fixture", { exact: true })).toHaveCount(
      0
    )
    expect(requests).toHaveLength(4)
    noDetailReads()
  } finally {
    release.resolve()
  }
})
