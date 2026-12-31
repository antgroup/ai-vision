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

function repoCall(position: number, code = "ERROR", name = "repo.search") {
  const call = tool(position, 40, code)
  return {
    ...call,
    name,
    resource: { "service.name": "repo-service" },
    attributes: { ...call.attributes, "gen_ai.tool.name": name },
  }
}

test("consecutive tool failures link each original call and the next success separately", async ({
  page,
}, info) => {
  const { detail, panel, requests, fixture } = await openAssistant(page, [
    repoCall(1),
    repoCall(2),
    repoCall(3, "OK"),
    repoCall(4, "ERROR", "cache.lookup"),
    repoCall(5),
  ])
  await panel.getByTestId("ask-insight-tool-errors").click()
  const search = panel.getByTestId("assistant-group-row").filter({
    hasText: "repo.search",
  })
  await expect(search).toContainText("3/4")
  const run = panel.getByTestId("tool-failure-run")
  await expect(run).toHaveCount(1)
  await expect(run).toContainText("repo-service")
  await expect(run).toContainText("Tool calls 1–2 failed")
  await expect(run).toContainText("The next call (3) succeeded")
  await expect(run).toContainText(
    "does not confirm that the whole task recovered"
  )
  // The root owns [1]. The two failures and the next success keep their
  // original span references even though all three have the same name.
  const links = run.getByRole("button")
  await expect(links).toHaveText(["Span [2]", "Span [3]", "Span [4]"])
  await expect(panel.getByTestId("assistant-view-trace")).toBeVisible()
  await expect(
    panel.getByTestId("ava-plot-column").locator("canvas")
  ).toBeVisible()
  await page.screenshot({
    path: info.outputPath("tool-failure-runs.png"),
    animations: "disabled",
  })
  const original = detail.getByTestId("native-span-detail")
  for (const position of [1, 2, 3]) {
    const link = links.nth(position - 1)
    if (position === 2) await link.press("Enter")
    else await link.click()
    await expect(original).toHaveAttribute("data-span-id", "tool-" + position)
    if (position < 3) await detail.getByTestId("trace-assistant-open").click()
  }
  const infoSection = original.getByTestId("trace-detail-section").filter({
    hasText: uiText("en-US", "traceLabels.callInfo"),
  })
  await infoSection
    .getByRole("button", { name: uiText("en-US", "traceLabels.expandContent") })
    .click()
  await expect(infoSection).toContainText("tool-3")
  await page.screenshot({
    path: info.outputPath("tool-next-success.png"),
    animations: "disabled",
  })
  expect(requests().map(({ path }) => path)).toEqual([
    "/api/v1/spaces/space-a/trace-assistant/project/traces",
  ])
  expect(requests()[0].body).toMatchObject({ mode: "local", sample_rows: null })
  expect(JSON.stringify(requests()[0].body)).not.toMatch(
    /repo-service|repo\.search|tool-1/
  )
  expect(fixture.unexpected).toEqual([])
})

test("the same failure totals with an intervening tool do not imply a run", async ({
  page,
}, info) => {
  const { panel, requests } = await openAssistant(page, [
    repoCall(1),
    repoCall(2, "ERROR", "cache.lookup"),
    repoCall(3),
    repoCall(4, "OK"),
    repoCall(5),
  ])
  await panel.getByTestId("ask-insight-tool-errors").click()
  await expect(panel.getByTestId("assistant-groups")).toContainText(
    "Failed 3/4"
  )
  await expect(panel.getByTestId("tool-failure-run")).toHaveCount(0)
  await expect(panel).toContainText(
    "No consecutive failures could be confirmed"
  )
  await expect(panel.getByTestId("assistant-view-trace")).toBeVisible()
  await expect(
    panel.getByTestId("ava-plot-column").locator("canvas")
  ).toBeVisible()
  await page.screenshot({
    path: info.outputPath("tool-interrupted.png"),
    animations: "disabled",
  })
  expect(requests().some(({ path }) => path.endsWith("/ask"))).toBe(false)
})

for (const language of ["zh-CN", "ja-JP"]) {
  test(`a long run opens a late original span on a narrow screen (${language})`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.addInitScript(() => localStorage.setItem("theme", "dark"))
    const calls = Array.from({ length: 6 }, (_, i) => repoCall(i + 1))
    const { detail, panel, requests } = await openAssistant(
      page,
      calls,
      language
    )
    const input = panel.locator("textarea")
    await input.fill(uiText(language, "traceAssistant.insights.runs.title"))
    await input.press("Enter")
    const run = panel.getByTestId("tool-failure-run")
    await expect(run).toContainText(
      language === "zh-CN" ? "第 1–6 次" : "1～6回目"
    )
    await expect(run).not.toContainText("[7]")
    await run
      .getByRole("button", { name: uiText(language, "traceRecords.all") })
      .click()
    const last = run.getByRole("button", { name: /\[7\]/ })
    await run.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(last).toBeInViewport({ ratio: 1 })
    expect(await run.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
      true
    )
    await page.screenshot({
      path: info.outputPath("tool-long-run-" + language + ".png"),
      animations: "disabled",
    })
    await last.click()
    await expect(detail.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      "tool-6"
    )
    expect(requests().some(({ path }) => path.endsWith("/ask"))).toBe(false)
  })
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
