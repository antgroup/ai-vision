import { expect, test, type Page } from "@playwright/test"
import type { AgentQueryPayload } from "../../src/agents/types"
import {
  guideAgent,
  guideFixture,
  guideSpace,
  type FixtureState,
} from "./productGuide.fixtures"

test.use({ timezoneId: "UTC" })

const now = "2026-10-28T12:00:00.000Z"
const monthStart = "2026-10-01T00:00:00.000Z"
const monthEnd = "2026-10-31T23:59:59.000Z"
const presetStart = "2026-10-28T09:00:00.000Z"
const monthLabel = "2026-10-01 00:00 ~ 2026-10-31 23:59"
const presetLabel = "Last 3 hours"

async function openReceipt(
  page: Page,
  timeParams: Record<string, string> = {}
) {
  const state: FixtureState = { runs: 0, unexpected: [] }
  const ranges: AgentQueryPayload["timeRange"][] = []
  await page.clock.setFixedTime(new Date(now))
  await page.addInitScript(() => localStorage.setItem("language", "en-US"))
  await page.route("**/api/**", async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const body = request.postData() ? request.postDataJSON() : null
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (url.pathname === `/api/v2/spaces/${guideSpace}/agents`) {
      return ok({
        agents: [
          {
            uuid: guideAgent,
            agent_product: "Codex",
            agent_name: "Codex",
            runtime_type: "codex",
            category: "agent",
          },
        ],
        agent_types: [],
      })
    }
    if (body?.queryKey === "codex.dashboard.summary") {
      ranges.push(body.timeRange)
      return ok({
        queryKey: body.queryKey,
        columns: [],
        rows: [{ input_token_count: 100, output_token_count: 20 }],
        meta: { encrypted: false, query_time_ms: 1 },
      })
    }
    const result = guideFixture(
      url.pathname,
      request.method(),
      body,
      state,
      url.searchParams
    )
    await route.fulfill({ status: result.status, json: result.body })
  })

  await page.goto(
    `/receipt?${new URLSearchParams({ spaceId: guideSpace, ...timeParams })}`
  )

  const header = page.locator("header")
  return {
    header,
    async expectRange(
      label: string,
      params: Record<string, string>,
      from: string,
      to: string
    ) {
      await expect(page).toHaveURL(
        (url) =>
          url.pathname === "/receipt" &&
          url.searchParams.get("agents") === "Codex" &&
          ["range", "from", "to"].every(
            (key) => url.searchParams.get(key) === (params[key] ?? null)
          )
      )
      await expect(header.getByRole("button", { name: label })).toBeVisible()
      await expect
        .poll(() => ranges.at(-1))
        .toEqual({
          type: "absolute",
          from: Date.parse(from),
          to: Date.parse(to),
        })
      await expect(
        page.getByText(`${from.slice(0, 10)} ~ ${to.slice(0, 10)}`, {
          exact: true,
        })
      ).toBeVisible()
      expect(state.unexpected).toEqual([])
    },
  }
}

test("a receipt without URL time defaults to the month and keeps a selected preset", async ({
  page,
}) => {
  const receipt = await openReceipt(page)
  await receipt.expectRange(
    monthLabel,
    { from: monthStart, to: monthEnd },
    monthStart,
    monthEnd
  )

  await receipt.header.getByRole("button", { name: monthLabel }).click()
  const picker = page.getByRole("dialog")
  await picker.getByRole("tab", { name: "Quick select" }).click()
  await picker.getByRole("button", { name: presetLabel }).click()
  await receipt.expectRange(presetLabel, { range: "3h" }, presetStart, now)
})

test("a receipt keeps a custom range applied from the picker", async ({
  page,
}) => {
  const receipt = await openReceipt(page)
  await receipt.header.getByRole("button", { name: monthLabel }).click()
  const picker = page.getByRole("dialog")
  await picker.getByRole("button", { name: /October 19th, 2026/ }).click()
  await picker.getByRole("button", { name: "Apply", exact: true }).click()

  const from = "2026-10-01T00:00:00.000+00:00"
  const to = "2026-10-19T23:59:00.000+00:00"
  await receipt.expectRange(
    "2026-10-01 00:00 ~ 2026-10-19 23:59",
    { from, to },
    from,
    to
  )
})

test("an explicit preset survives opening a receipt and returning via browser history", async ({
  page,
}) => {
  const params = { range: "3h" }
  const receipt = await openReceipt(page, params)
  await receipt.expectRange(presetLabel, params, presetStart, now)

  await page.getByRole("link", { name: "Settings", exact: true }).click()
  await expect(page).toHaveURL((url) => url.pathname === "/settings")
  await page.goBack()
  await receipt.expectRange(presetLabel, params, presetStart, now)

  await page.getByRole("link", { name: "Settings", exact: true }).click()
  await page.getByRole("button", { name: "Help", exact: true }).click()
  await page.getByRole("menuitem", { name: "Monthly AI Review" }).click()
  await receipt.expectRange(
    monthLabel,
    { from: monthStart, to: monthEnd },
    monthStart,
    monthEnd
  )
})

test("a custom deep link keeps both epoch bounds", async ({ page }) => {
  const from = "2026-10-02T10:00:00.000Z"
  const to = "2026-10-03T11:00:00.000Z"
  const params = { from: String(Date.parse(from)), to: String(Date.parse(to)) }
  const receipt = await openReceipt(page, params)
  await receipt.expectRange(
    "2026-10-02 10:00 ~ 2026-10-03 11:00",
    params,
    from,
    to
  )
})
