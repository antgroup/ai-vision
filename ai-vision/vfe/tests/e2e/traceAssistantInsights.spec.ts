import { expect, test, type Page } from "@playwright/test"
import type { OTelSpan } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

function tool(ref: number, duration: number | null, code = "OK"): OTelSpan {
  const name = ref % 2 ? "github.search" : "cache.lookup"
  const start = Date.UTC(2026, 9, 16) + ref * 80
  return {
    trace_id: trace.traceId,
    span_id: `tool-${ref}`,
    parent_span_id: "root",
    name,
    start_time_unix_nano: new Date(start).toISOString(),
    end_time_unix_nano:
      duration === null ? undefined : new Date(start + duration).toISOString(),
    status: { code, message: "" },
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": name },
  }
}

async function openAssistant(
  page: Page,
  tools: OTelSpan[],
  language = "en-US"
) {
  await prepare(page, language)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
      "model_connection.read",
      "diagnosis.execute",
    ],
  })
  const root = { ...trace.spans[0], name: "Repository sync" }
  await page.route(`**/signoz/trace/${trace.traceId}/detail?*`, (route) =>
    route.fulfill({
      json: { code: 0, data: { ...trace, spans: [root, ...tools] } },
    })
  )
  // Local suggestions should stay local even when a model is available.
  const model = {
    uuid: "connection-a",
    name: "Trace review",
    model_name: "review-model",
    api_key_configured: true,
    status: "available",
  }
  await page.route("**/spaces/space-a/diagnose/model-connections", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [model], total: 1 } } })
  )
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=" + trace.traceId)
  const detail = page.getByTestId("native-trace-detail")
  await detail.getByTestId("trace-assistant-open").click()
  const panel = detail.getByTestId("trace-assistant")
  const requests = () =>
    fixture.writes.filter(({ path }) => path.includes("/trace-assistant/"))
  return { detail, panel, requests, fixture }
}

test("the suggested failure comparison groups all tool calls and opens a late original span", async ({
  page,
}, info) => {
  // The root is [1]. Tool labels repeat, so only a stable ref can open [39].
  const failures = [3, 13, 37, 39]
  const calls = Array.from({ length: 40 }, (_, i) => {
    const ref = i + 2
    return tool(
      ref,
      [37, 39].includes(ref) ? 2100 : 100,
      failures.includes(ref) ? "ERROR" : "OK"
    )
  })
  const { detail, panel, requests, fixture } = await openAssistant(page, calls)
  const suggestion = panel.getByTestId("ask-insight-tool-errors")
  await expect(suggestion).toContainText(/\b4\b/)
  expect(requests()).toEqual([])
  await page.screenshot({
    path: info.outputPath("insight-suggestions.png"),
    animations: "disabled",
  })
  await suggestion.click()
  const groups = panel.getByTestId("assistant-group-row")
  await expect(groups).toHaveCount(2)
  const search = groups.filter({ hasText: "github.search" })
  const cache = groups.filter({ hasText: "cache.lookup" })
  await expect(search).toContainText("4/20")
  await expect(search).toContainText("20%")
  await expect(cache).toContainText(/(?:^|\D)0\/20/)
  await expect(cache).toContainText(/(?:^|\D)0%/)
  const evidence = panel.getByTestId("trace-evidence")
  await expect(evidence).toHaveText(
    failures.map((ref) => new RegExp(`\\[${ref}\\].*github\\.search`))
  )
  await expect(panel.getByTestId("assistant-view-trace")).toBeVisible()
  expect(requests().map(({ path }) => path)).toEqual([
    "/api/v1/spaces/space-a/trace-assistant/project/traces",
  ])
  await page.screenshot({
    path: info.outputPath("insight-groups.png"),
    animations: "disabled",
  })
  await evidence.last().click()
  await expect(detail).toHaveAttribute("data-guide-selected", "tool-39")
  expect(fixture.unexpected).toEqual([])
})

test("a new failure question replaces the prior citation and charts known error rates", async ({
  page,
}) => {
  const { detail, panel, requests } = await openAssistant(page, [
    tool(2, 4000),
    tool(3, 2000, "ERROR"),
    tool(4, 100),
    tool(5, 100, "UNSET"),
  ])
  const ask = async (question: string) => {
    const input = panel.locator("textarea")
    await input.fill(question)
    await input.press("Enter")
  }
  const evidence = panel.getByTestId("trace-evidence")
  await ask("Status of [2]?")
  await expect(evidence).toContainText("cache.lookup")
  await ask("Which of the tools failed and what was its latency?")
  await expect(evidence.nth(1)).toContainText(/\[3\].*github\.search.*2\.00s/)
  await ask("根调用正常，哪些工具报错了？")
  await expect(evidence.nth(2)).toContainText("[3]")
  await ask("Compare exception rates by tool")
  const plot = panel.getByTestId("ava-plot-column")
  await expect(plot.locator("canvas")).toBeVisible()
  const cursor = plot.getByRole("slider")
  await expect(cursor).toHaveAttribute("aria-valuetext", "github.search · 100%")
  await cursor.press("ArrowRight")
  await expect(cursor).toHaveAttribute("aria-valuetext", "cache.lookup · 0%")
  await evidence.nth(3).click()
  await expect(detail).toHaveAttribute("data-guide-selected", "tool-3")
  expect(requests().some(({ path }) => path.endsWith("/ask"))).toBe(false)
})

test("the coverage question separates missing timings from unknown status on a narrow screen", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { panel, requests, fixture } = await openAssistant(page, [
    tool(2, 100),
    tool(3, null),
    tool(4, null, "UNSET"),
  ])
  await panel.getByTestId("ask-insight-coverage").click()
  const coverage = panel.getByTestId("assistant-coverage")
  await expect(coverage).toContainText(/Duration\s*2\/4/)
  await expect(coverage).toContainText(/Status\s*3\/4/)
  await expect(coverage).not.toContainText(/\b0\s*ms\b/)
  expect(
    await coverage.evaluate((el) => el.scrollWidth <= el.clientWidth)
  ).toBe(true)
  await page.screenshot({
    path: info.outputPath("insight-coverage.png"),
    animations: "disabled",
  })
  expect(requests().some(({ path }) => path.endsWith("/ask"))).toBe(false)
  expect(fixture.unexpected).toEqual([])
})

for (const [language, width, theme] of [
  ["zh-CN", 1440, "light"],
  ["en-US", 1100, "light"],
  ["ja-JP", 390, "dark"],
] as const) {
  test(
    "consecutive failures in a local result " + language,
    async ({ page }, info) => {
      await page.setViewportSize({ width, height: 960 })
      await page.emulateMedia({ colorScheme: theme })
      const tools = ["lookup", "lookup", "lookup", "save", "lookup"].map(
        (name, index) => ({
          ...tool(index + 2, 40, index === 2 ? "OK" : "ERROR"),
          name,
          resource: { "service.name": "catalogue" },
          attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": name },
        })
      )
      const { detail, panel, requests } = await openAssistant(
        page,
        tools,
        language
      )
      await panel.getByTestId("ask-insight-tool-errors").click()
      const lookup = panel
        .getByTestId("assistant-group-row")
        .filter({ hasText: "lookup" })
      await expect(lookup).toContainText("3/4")
      const series = panel.getByTestId("assistant-failure-run")
      await expect(series).toHaveCount(1)
      await expect(lookup.getByTestId("assistant-failure-run")).toHaveCount(1)
      const refs = series.getByRole("button")
      await expect(refs).toHaveText(["[2]", "[3]", "[4]"])
      await expect(
        series.getByText(
          uiText(language, "traceAssistant.insights.nextSuccess"),
          { exact: false }
        )
      ).toBeVisible()
      await expect(panel.getByTestId("trace-evidence")).toHaveText([
        /\[2\]/,
        /\[3\]/,
        /\[6\]/,
        /\[5\]/,
      ])
      await series.evaluate((el) => el.scrollIntoView({ block: "center" }))
      await page.screenshot({
        path: info.outputPath("consecutive-" + language + ".png"),
        animations: "disabled",
      })
      // Root is [1]. Across locales open both failures and the following success.
      const index = language === "zh-CN" ? 0 : language === "en-US" ? 1 : 2
      await refs.nth(index).press("Enter")
      await expect(detail).toHaveAttribute(
        "data-guide-selected",
        "tool-" + (index + 2)
      )
      await page.screenshot({
        path: info.outputPath("source-" + language + ".png"),
        animations: "disabled",
      })
      expect(
        requests().every((r) =>
          r.path.endsWith("/trace-assistant/project/traces")
        )
      ).toBeTruthy()
    }
  )
}

test("an intervening tool leaves totals intact without a consecutive range", async ({
  page,
}, info) => {
  const tools = ["lookup", "save", "lookup"].map((name, i) => ({
    ...tool(i + 2, 30, "ERROR"),
    name,
    resource: { "service.name": "catalogue" },
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": name },
  }))
  const { panel, requests } = await openAssistant(page, tools)
  await panel.getByTestId("ask-insight-tool-errors").click()
  const lookup = panel
    .getByTestId("assistant-group-row")
    .filter({ hasText: "lookup" })
  await expect(lookup).toContainText("2/2")
  await expect(panel.getByTestId("assistant-failure-run")).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath("interrupted.png"),
    animations: "disabled",
  })
  const input = panel.locator("textarea")
  await input.fill("Which tools failed consecutively?")
  await input.press("Enter")
  await expect(
    panel.getByText(uiText("en-US", "traceAssistant.insights.noRuns"))
  ).toBeVisible()
  expect(
    requests().every((r) => r.path.endsWith("/trace-assistant/project/traces"))
  ).toBeTruthy()
})
