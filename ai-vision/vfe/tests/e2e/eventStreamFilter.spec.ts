import { expect, test } from "@playwright/test"
import { mcpPage, prepare } from "./traceLabs.fixtures"

for (const spaceType of [1, 2] as const) {
  test(`OpenCode event stream retains its active filter in ${spaceType === 1 ? "personal" : "business"} Space`, async ({
    page,
  }, testInfo) => {
    await prepare(page)
    await mcpPage(page, { spaceType, navigate: false })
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
    await page.route("**/datasource-config", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            traceSources: ["signoz"],
            defaultSource: "signoz",
            eventSources: ["signoz"],
            defaultEventSource: "signoz",
          },
        },
      })
    )
    await page.route("**/query-config", (route) =>
      route.fulfill({ json: { code: 0, data: { queries: {} } } })
    )
    await page.route(
      "**/api/v2/spaces/space-a/agent-products/OpenCode/signoz/query?*",
      (route) => {
        const { queryKey, timeRange } = route.request().postDataJSON()
        const short = timeRange.to - timeRange.from <= 5 * 60 * 1000
        const eventRows = [
          "api_request",
          ...(short ? [] : ["tool_result"]),
        ].map((event, index) => ({
          id: String(index),
          event,
          time: new Date(
            timeRange.to - 120_000 - index * 600_000
          ).toISOString(),
          cost_ms: 20,
        }))
        const rows =
          queryKey === "common.overview.event_stream"
            ? eventRows
            : queryKey.endsWith(".dashboard.summary")
              ? [{ total_sessions: 1, request_count: 1 }]
              : []
        return route.fulfill({
          json: {
            code: 0,
            data: {
              queryKey,
              columns: [],
              rows,
              meta: { encrypted: false, query_time_ms: 1 },
            },
          },
        })
      }
    )

    const params = new URLSearchParams({
      agent: "OpenCode",
      agent_uuid: "agent",
      range: "30m",
    })
    if (spaceType === 2) params.set("spaceId", "space-a")
    await page.goto(`/dashboard?${params}`)
    const stream = page
      .getByRole("heading", { name: "Event Stream", exact: true })
      .locator("../..")
    const selector = stream.getByRole("combobox", { name: "Select event type" })
    const choose = async (value: string) => {
      await selector.click()
      await page.getByRole("option", { name: value, exact: true }).click()
    }
    const changeRange = async (from: string, to: string) => {
      await page.getByRole("button", { name: from, exact: true }).click()
      await page
        .getByRole("dialog")
        .getByRole("tab", { name: "Quick select" })
        .click()
      await page
        .getByRole("dialog")
        .getByRole("button", { name: to, exact: true })
        .click()
      await expect(page.getByRole("dialog")).toBeHidden()
    }

    await expect(stream).toContainText("Matches in loaded events: 2")
    await choose("tool_result")
    await expect(stream).toContainText("Matches in loaded events: 1")

    await changeRange("Last 30 minutes", "Last 5 minutes")
    await expect(stream.getByText("No events", { exact: true })).toBeVisible()
    await expect(stream).toContainText("Matches in loaded events: 0")
    await stream.screenshot({
      path: testInfo.outputPath("narrowed-event-stream.png"),
    })
    await expect(selector).toHaveText("tool_result")
    await selector.click()
    await expect(
      page.getByRole("option", { name: "tool_result", exact: true })
    ).toHaveAttribute("aria-selected", "true")
    await page.keyboard.press("Escape")

    await changeRange("Last 5 minutes", "Last 30 minutes")
    await expect(selector).toHaveText("tool_result")
    await expect(stream).toContainText("Matches in loaded events: 1")
    await expect(
      stream.getByRole("cell", { name: "tool_result", exact: true })
    ).toBeVisible()

    await changeRange("Last 30 minutes", "Last 5 minutes")
    await expect(stream).toContainText("Matches in loaded events: 0")
    await choose("All Events")
    await expect(selector).toHaveText("All Events")
    await expect(stream).toContainText("Matches in loaded events: 1")
    await expect(
      stream.getByRole("cell", { name: "api_request", exact: true })
    ).toBeVisible()
  })
}
