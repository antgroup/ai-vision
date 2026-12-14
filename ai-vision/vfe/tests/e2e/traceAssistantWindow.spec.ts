import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare } from "./traceLabs.fixtures"

const from = "2026-10-16T00:00:00Z"
const to = "2026-10-16T01:00:00Z"
const start = Date.parse(from)
const end = Date.parse(to)
const environment = { field: "environment", op: "=", value: "production" }
const model = "vendor/reasoning-long-model-identifier-2026-10-16"

function metrics(current: boolean, filtered: boolean) {
  const traceCount = current ? 120 : 80
  const errorCount = current ? 30 : 8
  const knownTokens = current ? 14400 : 9600
  return {
    traceCount,
    errorCount,
    errorRate: errorCount / traceCount,
    costsIncluded: false,
    latencyMs: { count: traceCount, p95: current ? 1600 : 800 },
    coverage: {
      billableCalls: traceCount,
      knownUsageCalls: current ? 90 : traceCount,
      knownTokens,
    },
    groups: [
      { dimension: "model", value: "small", callCount: current ? 24 : 30 },
      { dimension: "model", value: model, callCount: current ? 96 : 50 },
    ],
    meta: {
      complete: true,
      timeBoundary: "fromInclusiveToExclusive",
      from: current ? start : start - (end - start),
      to: current ? end : start,
      agent_product: "Codex",
      agent_uuid: "agent",
      filters: filtered ? [environment] : [],
    },
  }
}

async function openAssistant(
  page: Page,
  {
    filtered = false,
    language = "en-US",
    reply = (data) => ({ code: 0, data }),
  }: {
    filtered?: boolean
    language?: string
    reply?: (data: ReturnType<typeof metrics>) => unknown
  } = {}
) {
  await prepare(page, language)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  const lists: Record<string, unknown>[] = []
  const queries: URLSearchParams[] = []
  await page.route("**/spaces/space-a/signoz/traces/list", (route) => {
    lists.push(route.request().postDataJSON())
    const data = Array.from({ length: 20 }, (_, index) => ({
      trace_id: `current-${index}`,
      name: "Page trace",
      status_code: 1,
      start_time_unix_nano: new Date(start + index * 1000).toISOString(),
      end_time_unix_nano: new Date(start + index * 1000 + 100).toISOString(),
      ioPreview: {
        input: "private-page-input",
        output: null,
        inputTruncated: false,
        outputTruncated: false,
        rootObservationId: "root",
        complete: true,
        version: "native-trace-preview-v1",
      },
    }))
    const meta = { page: 1, limit: 20, totalItems: 120, totalPages: 6 }
    return route.fulfill({ json: { code: 0, data: { data, meta } } })
  })
  await page.route(
    "**/spaces/space-a/signoz/traces/metrics?*",
    async (route) => {
      const params = new URL(route.request().url()).searchParams
      queries.push(params)
      const data = metrics(Number(params.get("from")) === start, filtered)
      await route.fulfill({ json: await reply(data) })
    }
  )
  const url = `/trace?spaceId=space-a&agent=Codex&from=${from}&to=${to}`
  await page.goto(url + (filtered ? "&env=production" : ""))
  await page.getByTestId("trace-assistant-open").click()
  const panel = page.getByTestId("trace-assistant")
  const open = panel.getByTestId("ask-period")
  await expect(open).toBeVisible()
  expect(queries).toHaveLength(0)
  expect(lists).toHaveLength(1)
  const reports = () =>
    fixture.writes.filter((w) => w.path.endsWith("/project/traces"))
  function checkRequests() {
    expect(lists).toHaveLength(1)
    expect(fixture.writes).toEqual(reports())
    expect(fixture.unexpected).toEqual([])
  }
  return { panel, open, queries, lists, reports, checkRequests }
}

test("filtered full windows share two metrics reads across questions and preserve the list", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { open, panel, queries, lists, reports, checkRequests } =
    await openAssistant(page, { filtered: true, language: "zh-CN" })
  expect(lists[0].filters).toEqual([environment])
  await open.click()
  const result = panel.getByTestId("window-result")
  const chart = result.getByTestId("window-chart")
  const values = chart.locator("dd")
  await expect(chart).toBeVisible()
  await expect(result.getByTestId("window-question-errors")).toHaveAttribute(
    "aria-pressed",
    "true"
  )
  expect(queries).toHaveLength(2)
  expect(
    queries.map((q) => [Number(q.get("from")), Number(q.get("to"))])
  ).toEqual(
    expect.arrayContaining([
      [start - (end - start), start],
      [start, end],
    ])
  )
  for (const q of queries) {
    expect(Object.fromEntries(q)).toMatchObject({
      agent_product: "Codex",
      agent_uuid: "agent",
      bucket: "hour",
      groupBy: "model",
      include_cost: "false",
    })
    expect(JSON.parse(q.get("filters")!)).toEqual([environment])
    expect(q.has("page") || q.has("limit")).toBe(false)
  }
  await result.getByTestId("window-question-volume").click()
  await expect(values).toHaveText(["80", "120"])
  await result.getByTestId("window-question-errors").click()
  await expect(values).toHaveText(["10%", "25%"])
  await result.getByTestId("window-question-latency").click()
  await expect(values).toHaveText(["800", "1,600"])
  await result.getByTestId("window-question-tokens").click()
  await expect(values).toHaveText(["100%", "75%"])
  await expect(result).toContainText("14,400")
  await expect(result).toContainText("9,600")
  await result.getByTestId("window-question-models").click()
  // The model with the largest change was the second group in the response.
  await expect(chart).toContainText(`1. ${model}`)
  await expect(chart).toContainText("2. small")
  await expect(values).toHaveText(["50", "96", "30", "24"])
  const waterfall = panel.getByTestId("ava-plot-waterfall")
  await expect(waterfall.locator("canvas")).toBeVisible()
  const slider = waterfall.getByRole("slider")
  await expect(slider).toHaveAttribute("aria-valuetext", /vendor.*\+46/)
  await slider.press("ArrowRight")
  await expect(slider).toHaveAttribute("aria-valuetext", /small.*-6/)
  await expect(panel.getByTestId("window-question-trend")).toHaveCount(0)
  expect(
    await result.evaluate((node) =>
      [node, ...node.querySelectorAll("dt,dd,button")].every(
        (el) => el.scrollWidth <= el.clientWidth + 1
      )
    )
  ).toBe(true)
  await chart.scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("window-models.png"),
    animations: "disabled",
  })
  await expect
    .poll(() => reports()[0]?.body)
    .toMatchObject({
      state: "answered",
      total_rows: 120,
      sample_rows: null,
    })
  expect(JSON.stringify(reports())).not.toMatch(
    /private-page-input|Page trace|2026-10|production|vendor\/reasoning/
  )
  await panel.getByTestId("page-scope").click()
  await expect(result).toHaveCount(0)
  await expect(panel.getByTestId("ask-latency")).toBeVisible()
  expect(queries).toHaveLength(2)
  checkRequests()
})

test("a failed or mismatched window requires explicit retry and never falls back to page data", async ({
  page,
}) => {
  let fault = "unavailable"
  const { panel, open, queries, checkRequests } = await openAssistant(page, {
    reply(data) {
      if (data.meta.from !== start) {
        if (fault === "unavailable")
          return { code: 3012, message: "Unavailable" }
        if (fault === "scope") data.meta.agent_uuid = "other-agent"
      }
      return { code: 0, data }
    },
  })
  const retry = panel.getByTestId("window-retry")
  await open.click()
  await expect(retry).toBeVisible()
  await expect(panel.getByTestId("window-chart")).toHaveCount(0)
  expect(queries).toHaveLength(2)
  fault = "scope"
  await retry.click()
  await expect.poll(() => queries.length).toBe(4)
  await expect(retry).toBeVisible()
  await expect(panel.getByTestId("window-chart")).toHaveCount(0)
  fault = ""
  await retry.click()
  await expect(panel.getByTestId("window-chart")).toBeVisible()
  expect(queries).toHaveLength(6)
  checkRequests()
})

test("returning to the page stops analysis before both late metrics responses drain", async ({
  page,
}) => {
  const gate = Promise.withResolvers<void>()
  const { open, panel, queries, reports, checkRequests } = await openAssistant(
    page,
    {
      async reply(data) {
        await gate.promise
        return { code: 0, data }
      },
    }
  )
  // Native query slots remain occupied until admitted responses finish.
  let drained = 0
  page.on("requestfinished", (request) => {
    if (request.url().includes("/traces/metrics?")) drained++
  })
  try {
    await open.click()
    await expect.poll(() => queries.length).toBe(2)
    await panel.getByTestId("page-scope").click()
    await expect
      .poll(() => reports()[0]?.body)
      .toMatchObject({ state: "stopped" })
    await expect(panel.getByTestId("ask-latency")).toBeVisible()
  } finally {
    gate.resolve()
  }
  await expect.poll(() => drained).toBe(2)
  await expect(panel.getByTestId("ask-latency")).toBeVisible()
  await expect(panel.getByTestId("window-result")).toHaveCount(0)
  await expect(panel.getByTestId("window-retry")).toHaveCount(0)
  expect(reports()).toHaveLength(1)
  checkRequests()
})

test("overlapping model calls show coverage without a duplicated token total", async ({
  page,
}) => {
  const { open, panel, checkRequests } = await openAssistant(page, {
    reply(data) {
      return {
        code: 0,
        data: {
          ...data,
          usage: { total: null, unknownReason: "ambiguous_nested_generations" },
        },
      }
    },
  })
  await open.click()
  await panel.getByTestId("window-question-tokens").click()
  const result = panel.getByTestId("window-result")
  await expect(result).toContainText("90/120 reported")
  await expect(result).toContainText("Possible overlap")
  await expect(result).not.toContainText("14,400")
  await expect(result).not.toContainText("9,600")
  checkRequests()
})
