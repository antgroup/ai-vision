import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const servers = [
  ["github", 100, 8],
  ["web-search", 2, 2],
  ["workspace", 200, 0],
  ["database", 51, 5],
  ["calendar", 15, 1],
] as const

async function openOverview(page: Page, language: string, partial = false) {
  await prepare(page, language)
  await mcpPage(page, { navigate: false, traceDetail: true })
  await page.clock.setFixedTime(new Date("2026-10-16T00:10:00Z"))
  const requests: URLSearchParams[] = []
  await page.route("**/labs/mcp/observations?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    requests.push(query)
    const from = query.get("fromTimestamp")!,
      to = query.get("toTimestamp")!
    const expanded = Date.parse(to) - Date.parse(from) > 3600000
    const rows = servers
      .slice(0, expanded ? 5 : 3)
      .map(([serverId, calls, errors]) => {
        const unknown = partial && serverId === "github" ? 3 : 0
        const stats = {
          calls,
          errors,
          errorRate: unknown ? null : errors / calls,
          reportedStatusCalls: calls - unknown,
          unknownStatusCalls: unknown,
          measuredCalls: calls,
          p50Ms: 120,
          p95Ms: 850,
        }
        const lastErrorCall = {
          toolName: "search",
          traceId: "labs-trace",
          spanId: "mcp",
          status: "error",
          durationMs: 2000,
          timestamp: "2026-10-16T00:00:00.400Z",
          agentProduct: "Codex",
          lastError: "Search timed out",
        }
        return {
          serverId,
          sourceAgents: ["Codex"],
          lastSeen: lastErrorCall.timestamp,
          stats,
          calledToolCount: 1,
          ...(query.get("detailServer") === serverId
            ? {
                tools: [
                  {
                    toolName: "search",
                    rawName: "mcp__" + serverId + "__search",
                    stats: {
                      ...stats,
                      lastError: lastErrorCall.lastError,
                      lastErrorCall: partial
                        ? { ...lastErrorCall, spanId: "" }
                        : lastErrorCall,
                    },
                  },
                ],
                recentCalls: [lastErrorCall],
              }
            : {}),
        }
      })
    const calls = rows.reduce((s, r) => s + r.stats.calls, 0)
    const errors = rows.reduce((s, r) => s + r.stats.errors, 0)
    return route.fulfill({
      json: {
        code: 0,
        data: {
          scope: { from, to },
          overview: {
            serverCount: rows.length,
            calledToolCount: rows.length,
            calls,
            errors,
            errorRate: partial ? null : errors / calls,
            measuredCalls: calls,
            reportedStatusCalls: partial ? calls - 3 : calls,
            unknownStatusCalls: partial ? 3 : 0,
            p50Ms: 120,
            p95Ms: 850,
            scanned: calls,
            availableTraces: calls,
            truncated: partial,
          },
          servers: rows,
        },
      },
    })
  })
  await page.goto(
    "/labs/mcp?agent=Codex&agent_uuid=agent&spaceId=space-a&range=1h"
  )
  await expect(
    page.getByRole("heading", { name: "github", exact: true })
  ).toBeVisible()
  return requests
}

const profiles = [
  { lang: "zh-CN", width: 1440, theme: "light" },
  { lang: "en-US", width: 1024, theme: "light" },
  { lang: "ja-JP", width: 390, theme: "dark" },
]
for (const { lang, width, theme } of profiles) {
  test("rank the selected MCP window " + lang, async ({ page }, info) => {
    await page.emulateMedia({ colorScheme: theme as "light" | "dark" })
    await page.setViewportSize({ width, height: 940 })
    const requests = await openOverview(page, lang)
    const rank = page.getByRole("region", {
      name: uiText(lang, "labs.mcp.overview.failedCalls"),
    })
    const rows = rank.getByRole("listitem")
    await expect(rows).toHaveCount(2)
    await expect(rows.nth(0)).toContainText("github")
    await expect(rows.nth(0)).toContainText("80%")
    await expect(rows.nth(1)).toContainText("20%")
    await page.screenshot({
      path: info.outputPath("failures-" + lang + ".png"),
      animations: "disabled",
    })
    await page
      .getByRole("button", {
        name: uiText(lang, "timeFilter.presets.1h"),
        exact: true,
      })
      .click()
    await page
      .getByRole("button", {
        name: uiText(lang, "timeFilter.presets.3h"),
        exact: true,
      })
      .click()
    await expect(rows).toHaveCount(4)
    await expect(rows.nth(0)).toContainText("50%")
    await expect(rows.nth(1)).toContainText("database")
    await expect(rows.nth(1)).toContainText("31.25%")
    await expect(rows.nth(2)).toContainText("web-search")
    await expect(rows.nth(2)).toContainText("12.5%")
    await expect(rows.nth(3)).toContainText(
      uiText(lang, "labs.mcp.overview.other")
    )
    await expect(rows.nth(3).getByText("1", { exact: true })).toBeVisible()
    await expect(rows.nth(3).getByText("6.25%", { exact: true })).toBeVisible()
    await expect(rows.nth(3).getByRole("button")).toHaveCount(0)
    expect(
      await rank.evaluate((el) => el.scrollWidth - el.clientWidth)
    ).toBeLessThanOrEqual(1)
    await page.screenshot({
      path: info.outputPath("expanded-" + lang + ".png"),
      animations: "disabled",
    })
    if (lang !== "zh-CN") return
    const summary = requests.at(-1)!
    expect(summary.get("view")).toBe("summary")
    const server = rank.getByRole("button", { name: "github", exact: true })
    await server.focus()
    await server.press("Enter")
    const drawer = page.getByRole("dialog")
    const tool = drawer.getByRole("row").filter({ hasText: "search" })
    await expect(tool).toBeVisible()
    const detail = requests.find((r) => r.get("detailServer") === "github")!
    for (const key of ["agent_uuid", "fromTimestamp", "toTimestamp"])
      expect(detail.get(key)).toBe(summary.get(key))
    await tool
      .locator("summary")
      .filter({ hasText: uiText(lang, "labs.mcp.tools.lastError") })
      .click()
    await expect(tool.getByText("Search timed out")).toBeVisible()
    const link = tool.getByRole("link", {
      name: uiText(lang, "labs.mcp.calls.viewTrace"),
    })
    const target = new URL(await link.getAttribute("href")!, page.url())
      .searchParams
    expect(target.get("traceId")).toBe("labs-trace")
    expect(target.get("focus_span")).toBe("mcp")
    expect(target.get("trace_from")).toBe(summary.get("fromTimestamp"))
    expect(target.get("trace_to")).toBe(summary.get("toTimestamp"))
    await page.screenshot({ path: info.outputPath("tool-zh-CN.png") })
    await link.click()
    await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      "mcp"
    )
    await page.screenshot({ path: info.outputPath("trace-zh-CN.png") })
  })
}

test("partial data retains known failures, incomplete error references have no trace link", async ({
  page,
}, info) => {
  await openOverview(page, "en-US", true)
  const rank = page.getByRole("region", {
    name: uiText("en-US", "labs.mcp.overview.failedCalls"),
  })
  await expect(rank).toContainText(uiText("en-US", "labs.mcp.overview.partial"))
  await expect(rank).toContainText("80%")
  await page.screenshot({ path: info.outputPath("partial-en-US.png") })
  await rank.getByRole("button", { name: "github" }).click()
  const row = page
    .getByRole("dialog")
    .getByRole("row")
    .filter({ hasText: "search" })
  await row
    .locator("summary")
    .filter({ hasText: uiText("en-US", "labs.mcp.tools.lastError") })
    .click()
  await expect(row.getByText("Search timed out")).toBeVisible()
  await expect(row.getByRole("link")).toHaveCount(0)
})
