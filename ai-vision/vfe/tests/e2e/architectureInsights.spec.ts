import { expect, test, type Page } from "@playwright/test"
import { guideFixture, guideAgent, guideTrace } from "./productGuide.fixtures"
import { uiText } from "./traceLabs.fixtures"

const ids = ["a", "b", "c", "d", "e", "f"].map((id) => id + "1".repeat(31))
const tools = [
  ["docs", "docs"],
  ["docs", "crm"],
  ["docs"],
  ["excluded"],
  ["docs"],
  ["crm"],
]
const spanId = (index: number, call: number) =>
  ids[index][0] + "0".repeat(14) + call

async function select(page: Page, language = "en-US", count = 3) {
  const reads: string[] = []
  const failed = new Set<string>()
  const label = (key: string) => uiText(language, key)
  await page.addInitScript((language) => {
    try {
      localStorage.setItem("language", language)
      localStorage.setItem(
        "vite-ui-theme",
        language === "ja-JP" ? "dark" : "light"
      )
    } catch {
      /* sandbox frame */
    }
  }, language)
  await page.route("**/api/**", async (route) => {
    const req = route.request()
    const url = new URL(req.url())
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (url.pathname.endsWith("/signoz/traces/list")) {
      const data = ids.map((trace_id, index) => ({
        trace_id,
        name: "Search · " + String.fromCharCode(65 + index),
        start_time_unix_nano: guideTrace.spans[0].start_time_unix_nano,
        end_time_unix_nano: guideTrace.spans[0].end_time_unix_nano,
        span_count: tools[index].length + 1,
        status_code: 1,
        ioPreview: {
          version: "native-trace-preview-v2",
          complete: true,
          rootObservationId: "1111111111111111",
          inputTruncated: false,
          outputTruncated: false,
          input: "Search docs",
          output: "Done",
          inputSource: null,
          outputSource: null,
        },
      }))
      return ok({
        data,
        meta: {
          page: 1,
          totalItems: data.length,
          totalPages: 1,
          limit: 20,
          complete: true,
        },
      })
    }
    const traceId = url.pathname.match(/\/signoz\/trace\/([^/]+)\/detail$/)?.[1]
    if (traceId) {
      reads.push(traceId)
      const index = ids.indexOf(traceId)
      if (failed.has(traceId) || index < 0)
        return route.fulfill({
          status: 503,
          json: { code: 503, message: "Unavailable" },
        })
      const spans = [
        { ...guideTrace.spans[0], trace_id: traceId, name: "Search" },
        ...tools[index].map((server, n) => ({
          ...guideTrace.spans[n + 1],
          trace_id: traceId,
          span_id: spanId(index, n + 1),
          name: server + ".search",
          status: { code: "STATUS_CODE_OK", message: "" },
          resource: { "ant.agent.scene": "support" },
          attributes: {
            "gen_ai.span.kind": "TOOL",
            "agentic.tool.type": "mcp",
            "agentic.tool.raw_name": "mcp__" + server + "__search",
            "gen_ai.tool.call.arguments": JSON.stringify({
              source: server,
              attempt: n + 1,
            }),
          },
        })),
      ]
      return ok({
        traceId,
        spans,
        meta: { complete: true, expectedSpanCount: spans.length },
      })
    }
    const response = guideFixture(
      url.pathname,
      req.method(),
      req.postData() ? req.postDataJSON() : null,
      { runs: 0, unexpected: [] },
      url.searchParams
    )
    await route.fulfill({ status: response.status, json: response.body })
  })
  await page.goto(
    "/trace?spaceId=space-a&agent=langfuse&agent_uuid=" +
      guideAgent +
      "&source_system=signoz&range=1h"
  )
  const checkbox = (id: string) =>
    page.getByLabel(label("diagnose.quick.selectTrace").replace("{{id}}", id), {
      exact: true,
    })
  for (const id of ids.slice(0, count)) await checkbox(id).check()
  return { reads, failed, checkbox, label }
}

for (const [language, width] of [
  ["zh-CN", 1440],
  ["en-US", 1090],
  ["ja-JP", 390],
] as const) {
  test("architecture selection " + language, async ({ page }, info) => {
    test.setTimeout(70000)
    await page.setViewportSize({ width, height: width === 390 ? 844 : 960 })
    const { reads, label, checkbox } = await select(page, language)
    if (language === "ja-JP")
      await page.evaluate(() => document.documentElement.classList.add("dark"))
    const shot = (name: string) =>
      page.screenshot({
        path: info.outputPath(name + "-" + language + ".png"),
        animations: "disabled",
      })
    await shot("selection")
    const get = (key: string) => label("architectureInsights." + key)
    const button = page.getByRole("button", { name: get("title"), exact: true })
    await button.focus()
    await page.keyboard.press("Enter")
    const dialog = page.getByRole("dialog", { name: get("title") })
    const row = (name: string) =>
      dialog.getByRole("row").filter({ hasText: name })
    const docs = row("docs.search")
    const crm = row("crm.search")
    const selectBaseline = dialog.getByRole("combobox", {
      name: get("baseline"),
    })
    await expect(selectBaseline).toContainText(ids[2])
    await expect(dialog.getByRole("status")).toContainText("3/3")
    await expect(
      docs.getByRole("cell").first().getByText("4", { exact: true })
    ).toBeVisible()
    await expect(
      crm.getByRole("cell").first().getByText("1", { exact: true })
    ).toBeVisible()
    await expect(docs.getByRole("cell").nth(1)).toContainText("+1")
    await expect(crm.getByRole("cell").nth(2)).toContainText(get("newService"))
    await expect(dialog).not.toContainText("excluded")
    expect(reads).toEqual(ids.slice(0, 3))
    expect(
      await dialog.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)
    ).toBe(true)
    if (width < 768) {
      const table = dialog.locator('[data-slot="table-container"]')
      expect(
        await table.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)
      ).toBe(true)
      await expect(crm.getByRole("cell").nth(3)).toBeInViewport()
    }
    await shot("baseline-c")
    await selectBaseline.click()
    await page.getByRole("option", { name: new RegExp(ids[1]) }).click()
    await expect(crm.getByRole("cell").nth(3)).toContainText(
      get("missingService")
    )
    await expect(crm).not.toContainText(get("newService"))
    expect(reads).toHaveLength(3)
    await shot("baseline-b")
    await docs.getByRole("cell").nth(1).getByRole("button").click()
    const second = page.getByRole("menuitem", { name: spanId(0, 2) })
    await expect(second).toBeVisible()
    await shot("sources")
    await second.focus()
    await page.keyboard.press("Enter")
    const detail = page.getByTestId("native-trace-detail")
    await expect(detail).toHaveAttribute("data-guide-trace", ids[0])
    await expect(detail).toHaveAttribute("data-guide-selected", spanId(0, 2))
    await expect(detail.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      spanId(0, 2)
    )
    await shot("source")
    await detail
      .getByRole("button", { name: label("common.close"), exact: true })
      .click()
    await expect(selectBaseline).toContainText(ids[1])
    await expect(crm.getByRole("cell").nth(3)).toContainText(
      get("missingService")
    )
    await shot("return")
    await page.keyboard.press("Escape")
    for (const id of ids.slice(0, 3)) await expect(checkbox(id)).toBeChecked()
    await checkbox(ids[2]).uncheck()
    await page
      .getByRole("button", { name: label("traceCompare.compare"), exact: true })
      .click()
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/trace/compare" &&
        url.searchParams.get("a") === ids[0] &&
        url.searchParams.get("b") === ids[1]
    )
  })
}

test("a missing baseline pauses comparison until explicitly replaced", async ({
  page,
}, info) => {
  const { failed, label } = await select(page)
  failed.add(ids[2])
  const get = (key: string) => label("architectureInsights." + key)
  await page.getByRole("button", { name: get("title") }).click()
  const dialog = page.getByRole("dialog", { name: get("title") })
  await expect(dialog.getByRole("status")).toContainText("2/3")
  await expect(dialog.getByRole("alert")).toHaveText(get("chooseBaseline"))
  await expect(dialog.getByRole("table")).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath("paused.png"),
    animations: "disabled",
  })
  await dialog.getByRole("combobox").click()
  await page.getByRole("option", { name: new RegExp(ids[0]) }).click()
  const row = dialog.getByRole("row").filter({ hasText: "docs.search" })
  await expect(
    row.getByRole("cell").first().getByText("3", { exact: true })
  ).toBeVisible()
  await expect(row.getByRole("cell").nth(3)).toContainText("—")
  await expect(row.getByRole("cell").nth(2)).toContainText("-1")
  await expect(dialog.getByRole("status")).toContainText("2/3")
  await page.screenshot({
    path: info.outputPath("partial.png"),
    animations: "disabled",
  })
  failed.clear()
  await dialog.getByRole("button", { name: label("common.retry") }).click()
  await expect(
    row.getByRole("cell").first().getByText("4", { exact: true })
  ).toBeVisible()
  await expect(dialog.getByRole("status")).toContainText("3/3")
  await expect(dialog.getByRole("combobox")).toContainText(ids[0])
})

test("six items keep diagnosis available, five admit a direct source link", async ({
  page,
}) => {
  const { label, checkbox, reads } = await select(page, "en-US", 6)
  const open = page.getByRole("button", {
    name: label("architectureInsights.title"),
  })
  await expect(open).toBeDisabled()
  await expect(
    page.getByRole("button", {
      name: label("diagnose.quick.open"),
      exact: true,
    })
  ).toBeEnabled()
  await checkbox(ids[5]).uncheck()
  await open.click()
  const dialog = page.getByRole("dialog")
  await expect(dialog.getByRole("status")).toContainText("5/5")
  expect(reads).toEqual(ids.slice(0, 5))
  const row = dialog.getByRole("row").filter({ hasText: "crm.search" })
  await row.getByRole("button").click()
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-selected",
    spanId(1, 2)
  )
})
