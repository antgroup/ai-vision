import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const from = "2026-10-16T00:00:00Z"
const to = "2026-10-16T01:00:00Z"
const url = `/trace?spaceId=space-a&agent=Codex&from=${from}&to=${to}&env=production&tags=review`
const previous = { from: "2026-10-15T23:00:00.000Z", to: from }

test("dashboard epoch bounds show both windows and request the adjacent hour", async ({
  page,
}) => {
  await prepare(page)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  const requests: Record<string, unknown>[] = []
  await page.route("**/spaces/space-a/signoz/traces/list", (route) => {
    requests.push(route.request().postDataJSON())
    const meta = { page: 1, limit: 20, totalItems: 1, totalPages: 1 }
    const trace = {
      trace_id: "run",
      name: "Dashboard trace",
      status_code: 1,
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
    }
    return route.fulfill({ json: { code: 0, data: { data: [trace], meta } } })
  })
  await page.goto(
    url.replace(from, "1792108800000").replace(to, "1792112400000")
  )
  await page.getByTestId("trace-assistant-open").click()
  const panel = page.getByTestId("trace-assistant")
  await panel.getByTestId("ask-period").click()
  await expect(panel.getByTestId("period-result")).toBeVisible()
  const boundary = "2026-10-16T00:00:00.000Z"
  await expect(panel.getByTitle(`${previous.from} – ${boundary}`)).toBeVisible()
  await expect(
    panel.getByTitle(`${boundary} – 2026-10-16T01:00:00.000Z`)
  ).toBeVisible()
  expect(requests).toHaveLength(2)
  expect(requests[1]).toEqual({
    ...requests[0],
    from: previous.from,
    to: boundary,
  })
  expect(fixture.unexpected).toEqual([])
})

test("SigNoz compares just one filtered page on demand and keeps the list intact", async ({
  page,
}, info) => {
  await prepare(page, "zh-CN")
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  const requests: Record<string, unknown>[] = []
  await page.route("**/spaces/space-a/signoz/traces/list", (route) => {
    const body = route.request().postDataJSON()
    requests.push(body)
    const prior = body.from === previous.from
    const totalItems = prior ? 28 : 36
    const offset = (body.page - 1) * body.limit
    const length = Math.min(body.limit, totalItems - offset)
    const data = Array.from({ length }, (_, i) => {
      const start = Date.parse(body.from) + (40 - offset - i) * 60_000
      const duration = (i + 1) * (prior ? 100 : 200)
      const failed = i < (prior ? 2 : 5)
      return {
        trace_id: (prior ? "older-" : "current-") + (offset + i),
        name: prior ? "Previous review" : "Review changes",
        status_code: failed ? 2 : 1,
        usage: { total: (i + 1) * (prior ? 200 : 100) },
        start_time_unix_nano: new Date(start).toISOString(),
        end_time_unix_nano: new Date(start + duration).toISOString(),
        ioPreview: {
          input: prior
            ? "private-previous-input"
            : `检查变更 #${40 - offset - i}`,
          output: failed ? "运行超时" : "检查通过",
          inputTruncated: false,
          outputTruncated: false,
          rootObservationId: "root",
          complete: true,
          version: "native-trace-preview-v2",
          inputSource: null,
          outputSource: null,
        },
      }
    })
    const meta = {
      page: body.page,
      limit: body.limit,
      totalItems,
      totalPages: 2,
    }
    return route.fulfill({ json: { code: 0, data: { data, meta } } })
  })
  await page.goto(url + "&min_duration_ms=100&content_types=mcp")
  await page.getByTestId("trace-assistant-open").click()
  const assistant = page.getByTestId("trace-assistant")
  const button = assistant.getByTestId("ask-period")
  await expect(button).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(requests[0]).toMatchObject({
    page: 1,
    limit: 20,
    from,
    to,
    tags: ["review"],
    content_types: "mcp",
    filters: expect.arrayContaining([
      { field: "environment", op: "=", value: "production" },
      { field: "duration_ms", op: ">=", value: 100 },
    ]),
  })
  await button.click()
  const result = assistant.getByTestId("period-result")
  await expect(result).toContainText("20 / 28")
  await expect(result).toContainText("20 / 36")
  await expect(result.getByTestId("period-latency").locator("td")).toHaveText([
    /1\.05s/,
    /2\.10s/,
    "+1.05s",
  ])
  await expect(result.getByTestId("period-p95").locator("td")).toHaveText([
    /1\.90s/,
    /3\.80s/,
    "+1.90s",
  ])
  await expect(result.getByTestId("period-errors").locator("td")).toHaveText([
    /10%/,
    /25%/,
    /\+15/,
  ])
  await expect(result.getByTestId("period-tokens").locator("td")).toHaveText([
    /2,100/,
    /1,050/,
    "−1,050",
  ])
  await expect(page.locator("body")).not.toContainText("private-previous-input")
  expect(requests).toHaveLength(2)
  expect(requests[1]).toEqual({ ...requests[0], ...previous })
  await expect(assistant.getByTestId("assistant-view-trace")).toBeVisible()
  const observation = fixture.writes.find((w) =>
    w.path.endsWith("/project/traces")
  )
  expect(observation?.body).toMatchObject({
    mode: "period",
    state: "answered",
    total_rows: 20,
    steps: [
      { name: "period.fetch", state: "ok" },
      { name: "ava.analyze", state: "ok" },
    ],
  })
  expect(JSON.stringify(observation?.body)).not.toMatch(
    /private-previous-input|previous review|review changes|2026-10|production/i
  )
  await page.screenshot({
    path: info.outputPath("period-comparison.png"),
    animations: "disabled",
  })
  await page.getByRole("link", { name: uiText("zh-CN", "common.next") }).click()
  await expect(button).toHaveAttribute("aria-expanded", "false")
  await expect(result).toHaveCount(0)
  expect(requests).toHaveLength(3)
  await button.click()
  await expect(result).toContainText("8 / 28")
  await expect(result).toContainText("16 / 36")
  expect(requests[3]).toEqual({ ...requests[1], page: 2 })
  await button.click()
  await expect(result).toHaveCount(0)
  await assistant.getByTestId("ask-latency").click()
  await expect(assistant.getByTestId("trace-evidence").first()).toContainText(
    "Review changes"
  )
  expect(requests).toHaveLength(4)
  expect(fixture.unexpected).toEqual([])
})

test("Langfuse retries explicitly and distinguishes lower bounds, zero and unavailable data", async ({
  page,
}) => {
  await prepare(page)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  await page.route("**/datasource-config", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { traceSources: ["langfuse"], defaultSource: "langfuse" },
      },
    })
  )
  const requests: Record<string, unknown>[] = []
  await page.route("**/spaces/space-a/lf/traces/list", (route) => {
    const body = route.request().postDataJSON()
    requests.push(body)
    const prior = body.from === previous.from
    if (prior && requests.length === 2) {
      return route.fulfill({
        json: { code: 3012, message: "Upstream unavailable" },
      })
    }
    const data = [
      {
        id: prior ? "older" : "current",
        timestamp: body.from,
        name: "Catalog",
        tags: ["review"],
        metadata: {},
        latency: prior ? 0 : 2,
        totalTokens: prior ? undefined : 60,
      },
    ]
    const meta = {
      page: 1,
      limit: 20,
      totalItems: 1,
      totalPages: 1,
      complete: !prior,
    }
    return route.fulfill({ json: { code: 0, data: { data, meta } } })
  })
  await page.goto(url + "&content_types=html&content_direction=output")
  await page.getByTestId("trace-assistant-open").click()
  const assistant = page.getByTestId("trace-assistant")
  await assistant.getByTestId("ask-period").click()
  await expect(assistant.getByRole("alert")).toContainText(
    uiText("en-US", "traceAssistant.period.failed")
  )
  await expect(assistant.getByTestId("assistant-view-trace")).toBeVisible()
  expect(
    fixture.writes.find((w) => w.path.endsWith("/project/traces"))?.body
  ).toMatchObject({
    mode: "period",
    source: "langfuse",
    state: "failed",
    steps: [{ name: "period.fetch", state: "failed" }],
  })
  expect(requests).toHaveLength(2)
  await assistant
    .getByRole("button", { name: uiText("en-US", "common.retry") })
    .click()
  const result = assistant.getByTestId("period-result")
  await expect(result).toContainText("1 / ≥1")
  await expect(result.getByTestId("period-latency").locator("td")).toHaveText([
    /0ms/,
    /2\.00s/,
    "+2.00s",
  ])
  await expect(result.getByTestId("period-errors").locator("td")).toHaveText([
    "—",
    "—",
    "—",
  ])
  await expect(result.getByTestId("period-tokens").locator("td")).toHaveText([
    "—",
    /60/,
    "—",
  ])
  expect(requests).toHaveLength(3)
  expect(requests[0]).toMatchObject({
    from,
    to,
    env: "production",
    tags: ["review"],
    content_types: "html",
    content_direction: "output",
  })
  expect(requests[1]).toEqual({ ...requests[0], ...previous })
  expect(requests[2]).toEqual(requests[1])

  // Exact-ID lookups in the Langfuse provider bypass the requested range.
  await page.goto(url + "&query_traceid=current")
  await page.getByTestId("trace-assistant-open").click()
  await expect(assistant.getByTestId("ask-latency")).toBeVisible()
  await expect(assistant.getByTestId("ask-period")).toHaveCount(0)
  expect(fixture.unexpected).toEqual([])
})
