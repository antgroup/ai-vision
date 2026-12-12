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
  const state = { code: 3039, filteredReady: false, retryAfter: "2" }
  await page.route("**/signoz/traces/list", (route) => {
    const params = route.request().postDataJSON()
    requests.push(params)
    const filtered = state.filteredReady && !!params.keyword
    const code = filtered ? 0 : state.code
    if (code) {
      return route.fulfill({
        status: code === 3039 ? 503 : 409,
        headers: code === 3039 ? { "Retry-After": state.retryAfter } : {},
        json: { code, message: "Injected preparation state" },
      })
    }
    const result = structuredClone(sample)
    result.meta.page = params.page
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
    ...(!options.query?.range && {
      from: "2026-12-11T00:00:00.000Z",
      to: "2026-12-11T00:01:00.000Z",
    }),
    ...options.query,
  })
  const label = (key: string) => uiText(language, key)
  const rows = page.getByRole("row").filter({ hasText: "fixture" })
  const url = `/trace?${query}`
  if (options.navigate !== false) await page.goto(url)
  return { state, requests, ioRequests, detailRequests, rows, label, url }
}

const pollSeconds = [2, 2, 4, 6, 8, ...Array<number>(10).fill(10)]
type RetryClock = Window & { nextPollScheduled?: boolean }

// A request reaching the route does not mean the browser has consumed its
// response. Observe the next retry being scheduled on Playwright's clock
// before advancing again. The last 3039 ends in the stopped state instead.
async function advancePreparation(
  page: Page,
  seconds: number,
  nextSeconds?: number
) {
  if (nextSeconds !== undefined) {
    await page.evaluate((expectedDelay) => {
      const clock = window as RetryClock
      const schedule = clock.setTimeout
      clock.nextPollScheduled = false
      clock.setTimeout = (handler, delay, ...args) => {
        const timer = schedule.call(clock, handler, delay, ...args)
        if (delay === expectedDelay) {
          clock.nextPollScheduled = true
          clock.setTimeout = schedule
        }
        return timer
      }
    }, nextSeconds * 1_000)
  }
  const response = page.waitForResponse("**/signoz/traces/list", {
    timeout: 5_000,
  })
  await page.clock.fastForward(seconds * 1_000)
  const reply = await response
  expect(reply.status()).toBe(503)
  await reply.finished()
  if (nextSeconds !== undefined) {
    await expect
      .poll(() => page.evaluate(() => (window as RetryClock).nextPollScheduled))
      .toBe(true)
  }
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
      page.getByText(label("traceSearch.emptyRangeTitle"), { exact: true })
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

test("a content search releases the dialog and recovers on the same rolling window after a minute", async ({
  page,
}, testInfo) => {
  await page.addInitScript(() =>
    localStorage.setItem("autoRefreshInterval", "30000")
  )
  const { state, requests, rows, label, url, ioRequests, detailRequests } =
    await preparationPage(page, "zh-CN", {
      navigate: false,
      query: { range: "3h", env: "prod" },
    })
  state.code = 0
  await page.goto(url)
  await expect(rows).toHaveCount(20)
  await page
    .getByRole("button", { name: label("traceSearch.openContentAria") })
    .click()
  const dialog = page.getByRole("dialog")
  const keyword = dialog.getByRole("textbox", {
    name: label("traceSearch.contentKeywordAria"),
  })
  await keyword.fill("fixture")
  state.code = 3039
  await keyword.press("Enter")
  await expect(dialog).toBeHidden()
  await expect(page.getByText(label("traceLabels.listPreparing"))).toBeVisible()
  await expect(rows).toHaveCount(0)
  const search = requests[1]
  expect(search).toMatchObject({
    keyword: "fixture",
    searchType: "input",
    page: 1,
    filters: [{ field: "environment", op: "=", value: "prod" }],
    from: expect.any(String),
    to: expect.any(String),
  })
  for (const [index, delay] of pollSeconds.slice(0, 8).entries()) {
    await advancePreparation(page, delay, pollSeconds[index + 1])
    expect(requests).toHaveLength(index + 3)
  }
  await expect(
    page.getByRole("status").filter({
      hasText: label("traceLabels.listPreparingLong"),
    })
  ).toBeVisible()
  await expect(
    page.getByText(label("traceSearch.combinedNoResultsTitle"))
  ).toHaveCount(0)
  await page.screenshot({
    path: testInfo.outputPath("summary-long-search-zh-CN.png"),
    animations: "disabled",
  })
  state.code = 0
  // An extra refresh tick at 60s must not replace the pending 3h window.
  await page.clock.fastForward(8_000)
  expect(requests).toHaveLength(10)
  await page.clock.fastForward(2_000)
  await expect(rows).toHaveCount(20)
  expect(requests.slice(1)).toEqual(Array(10).fill(search))
  expect(ioRequests).toEqual([])
  expect(detailRequests).toEqual([])
})

test("preparation retries stop, terminal failures do not auto-retry, and manual retry succeeds", async ({
  page,
}, testInfo) => {
  const { state, requests, rows, label } = await preparationPage(page)
  await expect(
    page.getByText(label("traceLabels.listPreparing"), { exact: true })
  ).toBeVisible()
  for (let attempt = 1; attempt <= 15; attempt++) {
    await advancePreparation(
      page,
      pollSeconds[attempt - 1],
      pollSeconds[attempt]
    )
    expect(requests).toHaveLength(attempt + 1)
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
  expect(requests).toEqual(Array(18).fill(requests[0]))
})

for (const language of ["en-US", "zh-CN", "ja-JP"] as const) {
  test(`stop waiting keeps the query for retry across refresh and reconnect (${language}, narrow dark)`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.addInitScript(() => {
      localStorage.setItem("theme", "dark")
      localStorage.setItem("autoRefreshInterval", "30000")
    })
    const { state, requests, rows, label, url } = await preparationPage(
      page,
      language,
      {
        navigate: false,
        query: { range: "3h", status: "error" },
      }
    )
    state.retryAfter = "5"
    await page.goto(url)
    await expect(page.locator("html")).toHaveClass(/\bdark\b/)
    const stop = page.getByRole("button", {
      name: label("traceLabels.stopWaiting"),
    })
    await expect(stop).toBeVisible()
    await page.clock.fastForward(3_000)
    expect(requests).toHaveLength(1)
    const delays = [2, 5, 5, 6, 8]
    for (const [index, delay] of delays.slice(0, 4).entries()) {
      await advancePreparation(page, delay, delays[index + 1])
      expect(requests).toHaveLength(index + 2)
    }
    const status = page
      .getByRole("status")
      .filter({ hasText: label("traceLabels.listPreparingLong") })
    for (const element of [status, stop]) {
      await expect(element).toBeInViewport({ ratio: 1 })
      expect(
        await element.evaluate((node) => node.scrollWidth <= node.clientWidth)
      ).toBe(true)
    }
    await page.screenshot({
      path: testInfo.outputPath(`summary-waiting-dark-${language}.png`),
      animations: "disabled",
    })
    // A queued refresh from before Stop must not silently restart polling.
    await page
      .getByRole("button", { name: label("common.refresh"), exact: true })
      .click()
    await stop.press("Enter")
    const stopped = page.getByText(label("traceLabels.listPreparationDelayed"))
    await expect(stopped).toBeVisible()
    await page.context().setOffline(true)
    await page.context().setOffline(false)
    await page.clock.fastForward(60_000)
    await expect(stopped).toBeVisible()
    await expect(rows).toHaveCount(0)
    expect(requests).toHaveLength(5)
    state.code = 0
    await page
      .getByRole("button", { name: label("common.retry"), exact: true })
      .click()
    await expect(rows).toHaveCount(20)
    expect(requests).toEqual(Array(6).fill(requests[0]))
  })
}

test("paging during preparation stops retries for the previous page", async ({
  page,
}) => {
  const { state, requests, rows, label, url } = await preparationPage(
    page,
    "en-US",
    { navigate: false }
  )
  state.code = 0
  await page.goto(url)
  await expect(rows).toHaveCount(20)
  state.code = 3039
  await page
    .getByRole("button", { name: label("common.refresh"), exact: true })
    .click()
  await expect(page.getByText(label("traceLabels.listPreparing"))).toBeVisible()
  await expect(rows).toHaveCount(0)
  state.code = 0
  await page
    .getByRole("link", { name: label("common.next"), exact: true })
    .click()
  await expect(rows).toHaveCount(20)
  await page.clock.fastForward(30_000)
  expect(requests).toEqual([
    requests[0],
    requests[0],
    { ...requests[0], page: 2 },
  ])
})

test("switching to Sessions stops preparation even when the filters stay the same", async ({
  page,
}) => {
  const { requests, label } = await preparationPage(page)
  await expect(page.getByText(label("traceLabels.listPreparing"))).toBeVisible()
  const sessions = page.getByRole("button", {
    name: label("traceLabels.session"),
    exact: true,
  })
  await sessions.click()
  await expect(sessions).toHaveAttribute("aria-pressed", "true")
  await page.clock.fastForward(30_000)
  await expect(page.getByText(label("traceLabels.listPreparing"))).toHaveCount(
    0
  )
  expect(requests).toHaveLength(1)
})

test("switching to Traces prevents a late Session failure from retrying in the background", async ({
  page,
}) => {
  const { state, requests, rows, label, url } = await preparationPage(
    page,
    "en-US",
    {
      navigate: false,
      query: { view: "session", env: "prod" },
    }
  )
  state.code = 0
  const release = Promise.withResolvers<void>()
  let sessionReads = 0
  await page.route("**/signoz/sessions/list", async (route) => {
    sessionReads++
    await release.promise
    await route.fulfill({
      status: 503,
      json: { code: 3012, message: "Session list temporarily unavailable" },
    })
  })
  try {
    await page.goto(url)
    await expect.poll(() => sessionReads).toBe(1)
    await page
      .getByRole("button", { name: label("traceLabels.trace"), exact: true })
      .click()
    await expect(rows).toHaveCount(20)
    const drained = page.waitForResponse("**/signoz/sessions/list")
    release.resolve()
    await (await drained).finished()
    await page.clock.fastForward(30_000)
    await expect(rows).toHaveCount(20)
    expect(sessionReads).toBe(1)
    expect(requests).toHaveLength(1)
  } finally {
    release.resolve()
  }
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

for (const view of ["trace", "session"] as const) {
  test(`an offline ${view} read waits for the network and resumes once without showing an empty list`, async ({
    page,
  }, testInfo) => {
    const { state, rows, requests, label, url } = await preparationPage(
      page,
      "en-US",
      {
        navigate: false,
      }
    )
    const sessionRequests: Record<string, unknown>[] = []
    await page.route("**/signoz/sessions/list", (route) => {
      sessionRequests.push(route.request().postDataJSON())
      return route.fulfill({
        json: {
          code: 0,
          data: {
            data: [
              {
                session_id: "session-fixture",
                trace_count: 1,
                last_activity: "2026-12-11T00:00:30Z",
              },
            ],
            meta: { totalItems: 1, totalPages: 1, page: 1, limit: 20 },
          },
        },
      })
    })
    await page.route("**/signoz/sessions/io", (route) =>
      route.fulfill({ json: { code: 0, data: { data: [] } } })
    )
    const stop = page.getByRole("button", {
      name: label("traceLabels.stopWaiting"),
    })
    const retry = page.getByRole("button", {
      name: label("common.retry"),
      exact: true,
    })
    if (view === "session") state.code = 0
    await page.goto(url)
    if (view === "trace") {
      await stop.click()
      await expect(retry).toBeVisible()
    } else {
      await expect(rows).toHaveCount(20)
    }
    await page.context().setOffline(true)
    await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false)
    if (view === "trace") {
      await retry.click()
      await expect(retry).toHaveCount(0)
    } else {
      await page
        .getByRole("button", {
          name: label("traceLabels.session"),
          exact: true,
        })
        .click()
    }
    await expect(
      page.getByText(
        label(
          view === "trace"
            ? "traceSearch.emptyRangeTitle"
            : "sessionFilters.emptyTitle"
        )
      )
    ).toHaveCount(0)
    const offline = page
      .getByRole("status")
      .filter({ hasText: label("traceLabels.listOffline") })
    await expect(offline).toBeVisible()
    await page.screenshot({
      path: testInfo.outputPath(`${view}-offline-en-US.png`),
      animations: "disabled",
    })
    await stop.click()
    await retry.click()
    await expect(offline).toBeVisible()
    await page.clock.fastForward(30_000)
    expect(requests).toHaveLength(1)
    expect(sessionRequests).toHaveLength(0)
    state.code = 0
    await page.context().setOffline(false)
    await expect(rows).toHaveCount(view === "trace" ? 20 : 1)
    await expect(offline).toHaveCount(0)
    await page.clock.fastForward(30_000)
    if (view === "trace") {
      expect(requests).toEqual([requests[0], requests[0]])
    } else {
      expect(requests).toHaveLength(1)
      expect(sessionRequests).toHaveLength(1)
      expect(sessionRequests[0]).toMatchObject({
        from: requests[0].from,
        to: requests[0].to,
        page: 1,
      })
    }
  })
}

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
