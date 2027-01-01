import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const text = (key: string) => uiText("en-US", key)
const hour = 3600_000

const failedCall = {
  agentProduct: "Codex",
  traceId: trace.traceId,
  spanId: "mcp",
  toolName: "search",
  status: "error",
  durationMs: 2000,
  timestamp: "2026-10-16T00:00:00.400Z",
  lastError: "upstream timeout",
}

function stats(calls: number, errors: number) {
  return {
    calls,
    errors,
    reportedStatusCalls: calls,
    unknownStatusCalls: 0,
    errorRate: calls ? errors / calls : 0,
    measuredCalls: calls,
    p50Ms: 120,
    p95Ms: 2000,
  }
}

test("failed-call ranking follows the time window and leads to the original failed call", async ({
  page,
}) => {
  await prepare(page)
  await page.clock.setFixedTime(new Date("2026-10-16T01:00:00Z"))
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  const lastThreeHours: [string, number, number][] = [
    ["files", 200, 0],
    ["github", 100, 8],
    ["payments", 2, 2],
  ]
  await page.route("**/labs/mcp/observations?*", (route) => {
    const params = new URL(route.request().url()).searchParams
    const from = params.get("fromTimestamp")!
    const to = params.get("toTimestamp")!
    const services =
      Date.parse(to) - Date.parse(from) > 3 * hour
        ? [
            ...lastThreeHours,
            ["docs", 50, 5] as const,
            ["weather", 20, 1] as const,
          ]
        : lastThreeHours
    const sum = (index: 1 | 2) =>
      services.reduce((total, service) => total + service[index], 0)
    const servers = services.map(([serverId, calls, errors]) => ({
      serverId,
      sourceAgents: ["Codex"],
      lastSeen: failedCall.timestamp,
      calledToolCount: 1,
      stats: stats(calls, errors),
      tools: [
        {
          toolName: "search",
          rawName: `mcp__${serverId}__search`,
          stats: {
            ...stats(calls, errors),
            lastError: errors ? failedCall.lastError : "",
            // Only github keeps the reference needed to open the source call.
            lastErrorCall: errors
              ? serverId === "github"
                ? failedCall
                : { ...failedCall, spanId: "" }
              : null,
          },
        },
      ],
      recentCalls: [],
    }))
    const detail = params.get("detailServer")
    return route.fulfill({
      json: {
        code: 0,
        data: {
          scope: { from, to },
          overview: {
            serverCount: services.length,
            calledToolCount: services.length,
            ...stats(sum(1), sum(2)),
            scanned: sum(1),
            availableTraces: 40,
            truncated: false,
          },
          servers: detail
            ? servers.filter(({ serverId }) => serverId === detail)
            : servers,
        },
      },
    })
  })

  await page.goto(
    "/labs/mcp?spaceId=space-a&agent=Codex&source_system=signoz&range=24h"
  )
  const ranking = page.getByRole("table", {
    name: text("labs.mcp.failedCalls.title"),
  })
  await expect(ranking.locator("tbody tr")).toHaveText([
    "github8/1650%",
    "docs5/1631.25%",
    "payments2/1612.5%",
    `${text("labs.mcp.failedCalls.other")}1/166.25%`,
  ])

  await page
    .getByRole("button", { name: text("timeFilter.presets.24h") })
    .click()
  await page
    .getByRole("button", { name: text("timeFilter.presets.3h"), exact: true })
    .click()
  await expect(ranking.locator("tbody tr")).toHaveText([
    "github8/1080%",
    "payments2/1020%",
  ])

  const drawer = page.getByRole("dialog")
  const lastError = drawer.getByText(text("labs.mcp.tools.lastError"))
  const source = drawer.getByRole("link", {
    name: text("labs.mcp.calls.viewTrace"),
  })
  await ranking.getByRole("button", { name: "payments" }).click()
  await lastError.click()
  await expect(drawer.getByText(failedCall.lastError)).toBeVisible()
  await expect(source).toHaveCount(0)
  await page.keyboard.press("Escape")

  await ranking.getByRole("button", { name: "github" }).click()
  await lastError.click()
  await source.click()
  await expect(page).toHaveURL(/\/trace\?.*focus_span=mcp/)
  const target = new URL(page.url()).searchParams
  expect(target.get("traceId")).toBe(failedCall.traceId)
  expect(
    Date.parse(target.get("trace_to")!) - Date.parse(target.get("trace_from")!)
  ).toBe(3 * hour)
  const span = page.getByTestId("native-span-detail")
  await expect(span).toContainText("github.search")
  await expect(span).toContainText(text("labs.mcp.span.failed"))
  expect(fixture.unexpected).toEqual([])
})
