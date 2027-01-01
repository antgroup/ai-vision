import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

function server(serverId: string, calls: number, errors: number) {
  return {
    serverId,
    sourceAgents: ["Codex"],
    lastSeen: "2026-10-16T00:00:00.400Z",
    calledToolCount: 1,
    stats: {
      calls,
      errors,
      reportedStatusCalls: calls,
      unknownStatusCalls: 0,
      errorRate: errors / calls,
      measuredCalls: calls,
      p50Ms: 120,
      p95Ms: 2000,
    },
  }
}

test("MCP ranks the selected window and opens the original failed tool span", async ({
  page,
}, info) => {
  await prepare(page)
  await page.clock.setFixedTime(new Date("2026-10-16T01:00:00Z"))
  const fixture = await mcpPage(page, { navigate: false, traceDetail: true })
  const github = server("github", 100, 8)
  const short = [server("calendar", 2, 2), server("files", 200, 0), github]
  const day = [...short, server("docs", 50, 5), server("search", 20, 1)]
  const failure = {
    agentProduct: "Codex",
    traceId: trace.traceId,
    spanId: "mcp",
    toolName: "search",
    timestamp: github.lastSeen,
    status: "error",
    durationMs: 2000,
  }
  const detail = {
    ...github,
    tools: [
      {
        toolName: failure.toolName,
        rawName: "mcp__github__search",
        stats: { ...github.stats, lastErrorCall: failure },
      },
    ],
    recentCalls: [failure],
  }
  const queries: URLSearchParams[] = []
  await page.route("**/labs/mcp/observations?*", (route) => {
    const params = new URL(route.request().url()).searchParams
    queries.push(params)
    const from = params.get("fromTimestamp")!
    const to = params.get("toTimestamp")!
    const servers =
      Date.parse(to) - Date.parse(from) === 3 * 3600000 ? short : day
    const calls = servers.reduce((sum, item) => sum + item.stats.calls, 0)
    const errors = servers.reduce((sum, item) => sum + item.stats.errors, 0)
    const overview = {
      serverCount: servers.length,
      calledToolCount: servers.length,
      calls,
      errors,
      reportedStatusCalls: calls,
      unknownStatusCalls: 0,
      errorRate: errors / calls,
      measuredCalls: calls,
      p50Ms: 120,
      p95Ms: 2000,
      scanned: calls,
      availableTraces: calls,
      truncated: false,
    }
    return route.fulfill({
      json: {
        code: 0,
        data: {
          scope: { from, to },
          overview,
          servers: params.get("detailServer") === "github" ? [detail] : servers,
        },
      },
    })
  })

  await page.goto(
    "/labs/mcp?spaceId=space-a&agent=Codex&source_system=signoz&range=24h"
  )
  const text = (key: string) => uiText("en-US", key)
  const ranking = page.getByRole("region", {
    name: text("labs.mcp.failureRanking.title"),
  })
  async function expectRows(
    expected: [server: string, count: string, share: string][]
  ) {
    const rows = ranking.getByRole("listitem")
    await expect(rows).toHaveCount(expected.length)
    for (const [index, values] of expected.entries()) {
      for (const value of values) {
        await expect(
          rows.nth(index).getByText(value, { exact: true })
        ).toBeVisible()
      }
    }
  }
  await expectRows([
    ["github", "8/16", "50%"],
    ["docs", "5/16", "31.25%"],
    ["calendar", "2/16", "12.5%"],
    [text("labs.mcp.failureRanking.other"), "1/16", "6.25%"],
  ])
  await expect(ranking.getByRole("button")).toHaveCount(3)
  await expect(page.locator("article h3")).toHaveCount(5)
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({
    path: info.outputPath("after.png"),
    animations: "disabled",
  })

  await page
    .getByRole("button", { name: text("timeFilter.presets.24h") })
    .click()
  const picker = page.getByRole("dialog")
  await picker
    .getByRole("tab", { name: text("timeFilter.quickSelect") })
    .click()
  await picker
    .getByRole("button", { name: text("timeFilter.presets.3h") })
    .click()
  await expectRows([
    ["github", "8/10", "80%"],
    ["calendar", "2/10", "20%"],
  ])
  await expect(page).toHaveURL((url) => url.searchParams.get("range") === "3h")
  await page.screenshot({
    path: info.outputPath("three-hours.png"),
    animations: "disabled",
  })

  await ranking.getByRole("button", { name: "github" }).press("Enter")
  const tool = page
    .getByRole("dialog")
    .getByRole("row")
    .filter({ hasText: "search" })
  await tool
    .locator("summary")
    .filter({ hasText: text("labs.mcp.tools.lastError") })
    .click()
  const link = tool.getByRole("link", {
    name: text("labs.mcp.calls.viewTrace"),
  })
  await expect(link).toBeVisible()
  const summary = queries.find(
    (params) =>
      params.get("fromTimestamp") === "2026-10-15T22:00:00.000Z" &&
      params.get("view") === "summary"
  )
  expect(summary).toBeDefined()
  const selected = queries.find(
    (params) => params.get("detailServer") === "github"
  )
  for (const key of [
    "fromTimestamp",
    "toTimestamp",
    "agent_product",
    "agent_uuid",
    "source_system",
  ]) {
    expect(selected?.get(key)).toBe(summary!.get(key))
  }
  const href = new URL((await link.getAttribute("href"))!, page.url())
  expect(href.searchParams.get("trace_from")).toBe(
    summary!.get("fromTimestamp")
  )
  expect(href.searchParams.get("trace_to")).toBe(summary!.get("toTimestamp"))
  expect(href.searchParams.get("spaceId")).toBe("space-a")
  expect(href.searchParams.get("agent")).toBe(failure.agentProduct)
  expect(href.searchParams.get("agent_uuid")).toBe("agent")
  expect(href.searchParams.get("source_system")).toBe("signoz")
  expect(href.searchParams.get("traceId")).toBe(failure.traceId)
  expect(href.searchParams.get("focus_span")).toBe(failure.spanId)
  await page.screenshot({
    path: info.outputPath("tool.png"),
    animations: "disabled",
  })
  await link.click()
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    failure.spanId
  )
  await expect(
    page
      .getByTestId("native-span-detail")
      .getByText(text("labs.mcp.span.failed"), { exact: true })
  ).toBeVisible()
  await page.screenshot({
    path: info.outputPath("span.png"),
    animations: "disabled",
  })
  expect(fixture.unexpected).toEqual([])
})
