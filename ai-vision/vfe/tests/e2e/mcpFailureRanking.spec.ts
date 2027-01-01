import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const now = new Date("2026-10-16T00:30:00Z")
const failed = trace.spans.find((span) => span.span_id === "mcp")!

function stats(calls: number, errors: number) {
  return {
    calls,
    errors,
    errorRate: errors / calls,
    measuredCalls: calls,
    p50Ms: 24,
    p95Ms: 36,
  }
}

function server(serverId: string, calls: number, errors: number) {
  return {
    serverId,
    sourceAgents: ["Codex"],
    calledToolCount: serverId === "github" ? 3 : 1,
    lastSeen:
      serverId === "github"
        ? failed.start_time_unix_nano
        : "2026-10-15T22:00:00Z",
    stats: stats(calls, errors),
  }
}

const scan = { scanned: 4, availableTraces: 4, truncated: false }
const calls = ["search", "unlinked", "read", "read"].map((toolName, i) => ({
  toolName,
  agentProduct: "Codex",
  status: toolName === "read" ? "ok" : "error",
  traceId: i === 0 ? trace.traceId : `trace-${i}`,
  spanId: i === 0 ? failed.span_id : toolName === "unlinked" ? "" : `span-${i}`,
  timestamp:
    i === 0 ? failed.start_time_unix_nano : `2026-10-15T23:59:0${4 - i}Z`,
  durationMs: i === 0 ? 2000 : 24,
}))
const tools = [
  { toolName: "read", rawName: "mcp__github__read", stats: stats(2, 0) },
  ...calls.slice(0, 2).map((call) => ({
    toolName: call.toolName,
    rawName: `mcp__github__${call.toolName}`,
    stats: {
      ...stats(1, 1),
      lastError: call.toolName === "unlinked" ? "Request timed out" : "",
      lastErrorCall: call,
    },
  })),
]

function observations(params: URLSearchParams) {
  const from = Date.parse(params.get("fromTimestamp")!)
  expect(params.get("toTimestamp")).toBe(now.toISOString())
  if (now.getTime() - from === 3 * 60 * 60 * 1000) {
    return {
      overview: {
        ...stats(362, 16),
        serverCount: 5,
        calledToolCount: 7,
        scanned: 362,
        truncated: false,
      },
      servers: [
        server("github", 100, 8),
        server("B", 2, 2),
        server("C", 200, 0),
        server("D", 50, 5),
        server("E", 10, 1),
      ],
    }
  }
  expect(now.getTime() - from).toBe(60 * 60 * 1000)
  if (params.get("historyServer") === "github") {
    return {
      calls,
      page: 1,
      pageSize: 5,
      total: 4,
      totalCalls: 4,
      complete: true,
      scan,
    }
  }
  return {
    overview: { ...stats(4, 2), ...scan, serverCount: 1, calledToolCount: 3 },
    servers: [
      {
        ...server("github", 4, 2),
        tools: params.get("detailServer") === "github" ? tools : undefined,
      },
    ],
  }
}

for (const { width, theme } of [
  { width: 1440, theme: "light" },
  { width: 390, theme: "dark" },
]) {
  test(`${width} ${theme}: MCP failures follow the time window and link to the failed call`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 })
    await page.clock.setFixedTime(now)
    await prepare(page, "en-US")
    await page.addInitScript(
      (theme) => localStorage.setItem("theme", theme),
      theme
    )
    await mcpPage(page, { navigate: false, traceDetail: true })
    await page.route("**/labs/mcp/observations?*", (route) => {
      const data = observations(new URL(route.request().url()).searchParams)
      return route.fulfill({ json: { code: 0, data } })
    })
    const screenshot = (name: string) =>
      page.screenshot({
        path: testInfo.outputPath(`mcp-failure-${name}-${width}.png`),
        fullPage: true,
        animations: "disabled",
      })

    const path = "/labs/mcp?spaceId=space-a&agent=Codex&range=3h"
    const rows = page.locator("[data-mcp-failure-row]")
    const baseline = process.env.AIVISION_E2E_BASELINE_URL
    if (baseline) {
      await page.goto(new URL(path, baseline).href)
      await expect(page.locator("article h3")).toHaveCount(5)
      await expect(rows).toHaveCount(0)
      await screenshot("before")
    }
    await page.goto(path)
    await expect(rows).toHaveCount(4)
    await expect(rows).toContainText([
      "8/16 · 50%",
      "5/16 · 31.3%",
      "2/16 · 12.5%",
      "1/16 · 6.3%",
    ])
    await expect(rows.first()).toHaveAttribute("data-mcp-failure-row", "github")
    await expect(rows.last()).toHaveAttribute(
      "data-mcp-failure-row",
      "__other__"
    )
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth + 1
      )
    ).toBe(true)
    await screenshot("after")

    for (const range of ["3h", "1h"]) {
      await page
        .getByRole("button", {
          name: uiText("en-US", `timeFilter.presets.${range}`),
          exact: true,
        })
        .click()
    }
    await expect(rows).toHaveCount(1)
    await expect(rows).toContainText("2/2 · 100%")
    await screenshot("window")
    await rows.getByRole("button").click()
    const dialog = page.getByRole("dialog")
    const tool = dialog.locator("tbody tr").first()
    await expect(tool).toContainText("search")

    await dialog
      .getByRole("tab", { name: uiText("en-US", "labs.mcp.drawer.tabCalls") })
      .click()
    const unlinked = dialog.locator("li").filter({ hasText: "unlinked" })
    await expect(unlinked).toBeVisible()
    await expect(unlinked.locator("a")).toHaveCount(0)
    await expect(dialog.locator('li a[href*="focus_span=mcp"]')).toBeVisible()
    await dialog
      .getByRole("tab", {
        name: uiText("en-US", "labs.mcp.tools.calledTitle"),
      })
      .click()
    await expect(tool).toContainText("search")
    await tool.locator("summary").first().click()
    const link = tool.getByRole("link", {
      name: uiText("en-US", "labs.mcp.calls.viewTrace"),
    })
    await expect(link).toBeVisible()
    await screenshot("tool")
    await link.click()
    await expect(page).toHaveURL(
      (url) => url.searchParams.get("traceId") === trace.traceId
    )
    await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      failed.span_id
    )
    await screenshot("span")
  })
}
