import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const startTime = new Date("2026-10-16T02:00:00.000Z")
const refreshInterval = 30_000
const threeHours = 3 * 60 * 60 * 1000
const fixedWindow = {
  from: "2026-10-16T00:00:00.000Z",
  to: "2026-10-16T01:00:00.000Z",
}
const drawerWindow = {
  from: "2026-10-15T23:50:00.000Z",
  to: "2026-10-16T00:10:00.000Z",
}

type Source = "signoz" | "langfuse"
type ListRequest = { page: number; from: string; to: string }

const text = (key: string) => uiText("en-US", key)

async function openTraceList(
  page: Page,
  source: Source,
  params: Record<string, string> = {},
  autoRefresh = false
) {
  await prepare(page)
  await page.clock.install({ time: startTime })
  await page.addInitScript(
    (interval) => {
      localStorage.setItem("autoRefreshInterval", String(interval))
    },
    autoRefresh ? refreshInterval : 0
  )
  await mcpPage(page, { navigate: false })

  const prefix = source === "signoz" ? "signoz" : "lf"
  const endpoint = `**/api/v1/spaces/space-a/${prefix}`
  const listRequests: ListRequest[] = []
  const detailRequests: URLSearchParams[] = []
  const langfuseRow = (id: string) => ({
    id,
    name: id,
    timestamp: fixedWindow.from,
    environment: "fixture",
    tags: [],
    latency: 0,
    observations: [],
    scores: [],
  })
  await page.route("**/datasource-config", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { traceSources: ["signoz", "langfuse"], defaultSource: "signoz" },
      },
    })
  )
  await page.route(`${endpoint}/traces/list`, (route) => {
    const request = route.request().postDataJSON() as ListRequest
    listRequests.push(request)
    const id = `list-result-${listRequests.length}`
    const row =
      source === "signoz"
        ? {
            trace_id: id,
            name: id,
            start_time_unix_nano: fixedWindow.from,
            end_time_unix_nano: fixedWindow.from,
            span_count: 1,
          }
        : langfuseRow(id)
    return route.fulfill({
      json: {
        code: 0,
        data: {
          data: [row],
          facets: { env: [], scene: [], username: [], tags: [] },
          meta: {
            page: request.page,
            limit: 20,
            totalItems: 40,
            totalPages: 2,
            environmentFacetsComplete: true,
            userIdentityFacetsComplete: true,
          },
        },
      },
    })
  })
  await page.route(`${endpoint}/traces/io`, (route) =>
    route.fulfill({ json: { code: 0, data: { data: [] } } })
  )
  await page.route(`${endpoint}/trace/${trace.traceId}/detail?**`, (route) => {
    detailRequests.push(new URL(route.request().url()).searchParams)
    return route.fulfill({
      json: {
        code: 0,
        data: source === "signoz" ? trace : langfuseRow(trace.traceId),
      },
    })
  })
  await page.route(
    `${endpoint}/trace/${trace.traceId}/span/mcp/detail?**`,
    (route) => route.fulfill({ json: { code: 0, data: trace.spans[3] } })
  )

  const filters = new URLSearchParams({
    spaceId: "space-a",
    agent: "Codex",
    agent_uuid: "agent",
    source_system: source,
    env: "fixture",
    ...params,
  })
  await page.goto(`/trace?${filters}`)
  return { listRequests, detailRequests }
}

function resultRow(page: Page, request: number, includeHidden = false) {
  return page
    .getByRole("row", { includeHidden })
    .filter({ hasText: `list-result-${request}` })
}

async function enableRefresh(page: Page) {
  const control = page.getByRole("combobox", {
    name: text("autoRefresh.label"),
  })
  await control.click()
  await page
    .getByRole("option", { name: text("autoRefresh.thirtySeconds") })
    .click()
  await expect(control).toHaveText(text("autoRefresh.thirtySeconds"))
  await expect(control).toBeFocused()
}

function expectListScope(source: Source, requests: ListRequest[]) {
  for (const request of requests) {
    expect(request).toMatchObject({
      agent_product: "Codex",
      agent_uuid: "agent",
      ...(source === "signoz"
        ? { filters: [{ field: "environment", op: "=", value: "fixture" }] }
        : { env: "fixture" }),
    })
  }
}

for (const source of ["signoz", "langfuse"] as const) {
  test(`${source} auto and manual refresh advance rolling trace bounds`, async ({
    page,
  }) => {
    const { listRequests } = await openTraceList(
      page,
      source,
      source === "signoz" ? {} : { range: "3h" }
    )
    await expect(resultRow(page, 1)).toBeVisible()
    await expect(
      page.getByRole("button", { name: text("timeFilter.presets.3h") })
    ).toBeVisible()

    await page.getByRole("link", { name: text("common.next") }).click()
    await expect(resultRow(page, 2)).toBeVisible()
    expect(listRequests[1].page).toBe(2)
    await enableRefresh(page)
    const search = page.getByPlaceholder(
      text("traceSearch.placeholders.traceId")
    )
    await search.focus()
    await expect(search).toBeFocused()

    await page.clock.fastForward(refreshInterval)
    await expect(resultRow(page, 3)).toBeVisible()
    const auto = listRequests[2]
    expect(auto.page).toBe(1)
    expect(
      Date.parse(auto.to) - Date.parse(listRequests[1].to)
    ).toBeGreaterThanOrEqual(refreshInterval)
    expect(Date.parse(auto.to) - Date.parse(auto.from)).toBe(threeHours)
    await expect(search).toBeFocused()

    await page.clock.fastForward(5000)
    await page
      .getByRole("button", { name: text("common.refresh"), exact: true })
      .click()
    await expect(resultRow(page, 4)).toBeVisible()
    const manual = listRequests[3]
    expect(manual.page).toBe(1)
    expect(Date.parse(manual.to) - Date.parse(auto.to)).toBeGreaterThanOrEqual(
      5000
    )
    expect(Date.parse(manual.to) - Date.parse(manual.from)).toBe(threeHours)
    expectListScope(source, listRequests)

    const { searchParams } = new URL(page.url())
    expect(searchParams.has("from")).toBe(false)
    expect(searchParams.has("to")).toBe(false)
    expect(searchParams.get("range")).toBe(source === "signoz" ? null : "3h")
  })

  test(`${source} auto and manual refresh keep fixed bounds and page`, async ({
    page,
  }) => {
    const { listRequests } = await openTraceList(page, source, fixedWindow)
    await expect(resultRow(page, 1)).toBeVisible()
    await page.getByRole("link", { name: text("common.next") }).click()
    await expect(resultRow(page, 2)).toBeVisible()
    await enableRefresh(page)

    await page.clock.fastForward(refreshInterval)
    await expect(resultRow(page, 3)).toBeVisible()
    await page
      .getByRole("button", { name: text("common.refresh"), exact: true })
      .click()
    await expect(resultRow(page, 4)).toBeVisible()
    expect(listRequests).toMatchObject([
      { ...fixedWindow, page: 1 },
      { ...fixedWindow, page: 2 },
      { ...fixedWindow, page: 2 },
      { ...fixedWindow, page: 2 },
    ])
    expectListScope(source, listRequests)
  })

  test(`${source} rolling refresh preserves an open trace and its separate window`, async ({
    page,
  }) => {
    const { listRequests, detailRequests } = await openTraceList(
      page,
      source,
      {
        range: "3h",
        traceId: trace.traceId,
        trace_from: drawerWindow.from,
        trace_to: drawerWindow.to,
        ...(source === "signoz" ? { focus_span: "mcp" } : {}),
      },
      true
    )
    const detail = page.getByRole("dialog", {
      name: text("traceLabels.traceDetail"),
    })
    const expectOpenTrace = async () => {
      if (source === "signoz") {
        await expect(detail).toHaveAttribute("data-guide-trace", trace.traceId)
        await expect(detail).toHaveAttribute("data-guide-state", "ready")
        await expect(detail).toHaveAttribute("data-guide-selected", "mcp")
      } else {
        await expect(
          detail.getByRole("heading", { name: trace.traceId })
        ).toBeVisible()
      }
    }
    await expectOpenTrace()
    await expect.poll(() => listRequests.length).toBe(1)
    await expect.poll(() => detailRequests.length).toBe(1)

    await page.clock.fastForward(refreshInterval)
    await expect.poll(() => listRequests.length).toBe(2)
    expect(Date.parse(listRequests[1].to)).toBeGreaterThan(
      Date.parse(listRequests[0].to)
    )
    await expect(resultRow(page, 2, true)).toBeAttached()
    await expectOpenTrace()

    const { searchParams } = new URL(page.url())
    expect(searchParams.get("traceId")).toBe(trace.traceId)
    expect(searchParams.get("trace_from")).toBe(drawerWindow.from)
    expect(searchParams.get("trace_to")).toBe(drawerWindow.to)
    expect(detailRequests).toHaveLength(1)
    expect(detailRequests[0].get("from")).toBe(drawerWindow.from)
    expect(detailRequests[0].get("to")).toBe(drawerWindow.to)
  })
}
