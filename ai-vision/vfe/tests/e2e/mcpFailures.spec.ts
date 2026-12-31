import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

test("MCP failure shares follow the time range and link to the failed call", async ({
  page,
}, testInfo) => {
  await prepare(page)
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route("**/api/v2/spaces/space-a/agents*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            {
              uuid: "agent",
              agent_product: "Sample",
              agent_name: "Sample",
              runtime_type: "sample",
              category: "agent",
            },
          ],
          agent_types: [],
        },
      },
    })
  )
  await page.route("**/labs/mcp/observations?*", async (route) => {
    const query = new URL(route.request().url()).searchParams
    const hours =
      (Date.parse(query.get("toTimestamp")!) -
        Date.parse(query.get("fromTimestamp")!)) /
      3_600_000
    const call = {
      traceId: "labs-trace",
      spanId: "mcp",
      toolName: "search",
      status: "error",
      timestamp: "2026-10-16T00:00:02.400Z",
      durationMs: 2000,
      agentProduct: query.get("agent_product"),
    }
    function server(serverId: string, calls: number, errors: number) {
      const stats = {
        calls,
        errors,
        errorRate: errors / calls,
        reportedStatusCalls: calls,
        unknownStatusCalls: 0,
        measuredCalls: calls,
        p50Ms: 20,
        p95Ms: 300,
      }
      return {
        serverId,
        sourceAgents: [call.agentProduct],
        calledToolCount: 1,
        stats,
        ...(query.get("detailServer") === serverId
          ? {
              tools: [
                {
                  toolName: "search",
                  rawName: "mcp__" + serverId + "__search",
                  stats: {
                    ...stats,
                    lastError: "Request timed out",
                    lastErrorCall: serverId === "github" ? call : null,
                  },
                },
              ],
              recentCalls: [],
            }
          : {}),
      }
    }
    const servers = [
      server("billing", 2, 2),
      server("cache", 200, 0),
      server("github", 100, 8),
    ]
    if (hours === 6)
      servers.push(server("docs", 20, 5), server("events", 10, 1))
    const calls = servers.reduce((sum, s) => sum + s.stats.calls, 0)
    const errors = servers.reduce((sum, s) => sum + s.stats.errors, 0)
    await route.fulfill({
      json: {
        code: 0,
        data: {
          overview: {
            calls,
            errors,
            errorRate: errors / calls,
            serverCount: servers.length,
            calledToolCount: servers.length,
            scanned: calls,
            truncated: false,
            reportedStatusCalls: calls,
            unknownStatusCalls: 0,
            measuredCalls: calls,
            p50Ms: 20,
            p95Ms: 300,
          },
          servers,
        },
      },
    })
  })
  await page.goto("/labs/mcp?spaceId=space-a&agent=Sample&range=3h")
  await expect(
    page.locator("article").filter({ hasText: "billing" })
  ).toBeVisible()
  await page.screenshot({
    animations: "disabled",
    path: testInfo.outputPath("mcp.png"),
  })
  const ranking = page.getByRole("region", {
    name: uiText("en-US", "labs.mcp.failures.title"),
  })
  await expect(ranking.getByRole("listitem")).toHaveText([
    /github.*8.*80%/,
    /billing.*2.*20%/,
  ])
  await page.getByText("Last 3 hours", { exact: true }).click()
  await page.getByText("Last 6 hours", { exact: true }).click()
  await expect(ranking.getByRole("listitem")).toHaveText([
    /github.*8.*50%/,
    /docs.*5.*31.25%/,
    /billing.*2.*12.5%/,
    /Other.*1.*6.25%/,
  ])
  await page.screenshot({
    animations: "disabled",
    path: testInfo.outputPath("range.png"),
  })
  await ranking.getByRole("button", { name: /billing/ }).click()
  const drawer = page.getByRole("dialog")
  const error = drawer
    .locator("details")
    .filter({ hasText: "Request timed out" })
  await error.locator("summary").click()
  await expect(error.getByRole("link")).toHaveCount(0)
  await page.keyboard.press("Escape")
  await ranking.getByRole("button", { name: /github/ }).click()
  await expect(drawer.getByText("search", { exact: true })).toBeVisible()
  await error.locator("summary").click()
  await expect(error.getByRole("link")).toHaveAttribute(
    "href",
    /focus_span=mcp/
  )
  await error.getByRole("link").click()
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    "mcp"
  )
  expect(fixture.unexpected).toEqual([])
})
