import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare } from "./traceLabs.fixtures"

interface ModelCall {
  model: string
  cost_ms?: number | string | null
  time: string
}

async function openModelApiDetail(page: Page, rows: ModelCall[]) {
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
  await page.route(
    "**/api/v2/spaces/space-a/agent-products/Codex/signoz/query?*",
    (route) => {
      const { queryKey } = route.request().postDataJSON()
      return route.fulfill({
        json: {
          code: 0,
          data: {
            queryKey,
            columns: [],
            rows: queryKey === "codex.models.api_detail" ? rows : [],
            meta: { encrypted: false, query_time_ms: 1 },
          },
        },
      })
    }
  )

  await page.goto(
    "/dashboard?spaceId=space-a&agent=Codex&agent_uuid=agent&from=2026-10-16T00:00:00.000Z&to=2026-10-16T01:00:00.000Z"
  )
  await page.getByRole("button", { name: "Model API", exact: true }).click()
  const detail = page
    .getByRole("heading", { name: "Model API Detail", exact: true })
    .locator("../..")
  const table = detail.getByRole("table")
  const models = table.locator("tbody td:nth-child(3)")
  await expect(models).toHaveText(rows.map(({ model }) => model))
  return { table, models }
}

const fractionalCalls = [
  { model: "call-1.9", cost_ms: 1.9, time: "2026-10-16T00:00:01.000Z" },
  { model: "call-2", cost_ms: 2, time: "2026-10-16T00:00:02.000Z" },
  { model: "call-1.11", cost_ms: 1.11, time: "2026-10-16T00:00:03.000Z" },
]

for (const direction of ["ascending", "descending"] as const) {
  test(`Model API Detail sorts fractional durations in ${direction} order`, async ({
    page,
  }) => {
    const { table, models } = await openModelApiDetail(page, fractionalCalls)
    const sort = table.getByRole("button", { name: "Sort by Duration" })
    await sort.click()
    if (direction === "ascending") await sort.click()
    await expect(
      table.getByRole("columnheader", { name: "Sort by Duration" })
    ).toHaveAttribute("aria-sort", direction)

    const ascending = ["call-1.11", "call-1.9", "call-2"]
    await expect(models).toHaveText(
      direction === "ascending" ? ascending : ascending.toReversed()
    )
  })
}

test("Model API Detail preserves time and large integer order and places unknown durations last", async ({
  page,
}) => {
  const chronological = [
    { model: "missing" },
    { model: "invalid", cost_ms: "unknown" },
    { model: "large-high", cost_ms: "9007199254740993.0" },
    { model: "zero", cost_ms: 0 },
    { model: "large-low", cost_ms: "9007199254740992" },
    { model: "blank", cost_ms: " " },
    { model: "numeric-string", cost_ms: " 1.11e0 " },
    { model: "null", cost_ms: null },
    { model: "infinite", cost_ms: "Infinity" },
  ].map((call, index) => ({
    ...call,
    time: `2026-10-16T00:00:0${index + 1}.000Z`,
  }))
  const { table, models } = await openModelApiDetail(page, chronological)
  const timeSort = table.getByRole("button", { name: "Sort by Time" })
  const modelOrder = chronological.map(({ model }) => model)
  await timeSort.click()
  await expect(models).toHaveText(modelOrder.toReversed())
  await timeSort.click()
  await expect(models).toHaveText(modelOrder)

  const durationSort = table.getByRole("button", { name: "Sort by Duration" })
  const unknown = ["missing", "invalid", "blank", "null", "infinite"]
  await durationSort.click()
  await expect(models).toHaveText([
    "large-high",
    "large-low",
    "numeric-string",
    "zero",
    ...unknown,
  ])
  await durationSort.click()
  await expect(models).toHaveText([
    "zero",
    "numeric-string",
    "large-low",
    "large-high",
    ...unknown,
  ])
})
