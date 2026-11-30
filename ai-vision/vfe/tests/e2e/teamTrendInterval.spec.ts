import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

test("team trend selectors and queries reset to five minutes for a short window", async ({
  page,
}) => {
  await prepare(page)
  await mcpPage(page, { navigate: false })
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
  const shortWindowSteps: Record<string, string> = {}
  await page.route("**/agent-products/Codex/signoz/query?e=0", (route) => {
    const { queryKey, params, timeRange } = route.request().postDataJSON()
    if (
      timeRange.to - timeRange.from === 300_000 &&
      queryKey.startsWith("codex.team.member_trend.")
    ) {
      shortWindowSteps[queryKey] = params.time_step
    }
    return route.fulfill({
      json: {
        code: 0,
        data: {
          queryKey,
          rows: [],
          columns: [],
          meta: { encrypted: false, query_time_ms: 1 },
        },
      },
    })
  })
  await page.goto(
    "/dashboard?spaceId=space-a&agent=Codex&agent_uuid=agent&range=3h"
  )
  const label = (key: string) => uiText("en-US", key)
  await page
    .getByRole("link", { name: label("dashboard.teamAnalysis") })
    .click()
  const intervals = page
    .getByRole("region", { name: label("dashboard.teamAnalysis") })
    .getByRole("combobox")
    .filter({ hasText: label("dashboard.granularity") })
  await expect(intervals).toHaveCount(2)
  await intervals.first().click()
  await page
    .getByRole("option", { name: label("dashboard.steps.PT1H"), exact: true })
    .click()
  await expect(intervals.first()).toContainText(label("dashboard.steps.PT1H"))
  await expect(intervals.last()).toContainText(label("dashboard.steps.PT10M"))

  await page
    .getByRole("button", { name: label("timeFilter.presets.3h"), exact: true })
    .click()
  await page
    .getByRole("button", { name: label("timeFilter.presets.5m"), exact: true })
    .click()
  await expect
    .poll(() => shortWindowSteps)
    .toEqual({
      "codex.team.member_trend.users": "PT5M",
      "codex.team.member_trend.tokens": "PT5M",
    })
  for (const interval of [intervals.first(), intervals.last()]) {
    await expect(interval).toContainText(label("dashboard.steps.PT5M"))
    await interval.click()
    const fiveMinutes = page.getByRole("option", {
      name: label("dashboard.steps.PT5M"),
      exact: true,
    })
    await expect(fiveMinutes).toBeEnabled()
    await expect(fiveMinutes).toHaveAttribute("aria-selected", "true")
    for (const step of ["PT10M", "PT1H", "P1D"]) {
      await expect(
        page.getByRole("option", {
          name: label(`dashboard.steps.${step}`),
          exact: true,
        })
      ).toBeDisabled()
    }
    await fiveMinutes.click()
    await expect(page.getByRole("listbox")).toBeHidden()
  }
})
