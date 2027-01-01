import { expect, test, type Locator, type Page } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const timestamp = "2026-10-16T00:00:02.500Z"
const catalogue =
  "/labs/skill?spaceId=space-a&agent=Codex&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
const invocation = {
  ...trace.spans.find((span) => span.span_id === "plain")!,
  name: "skill C",
  span_id: "invoke-c",
  status: { code: "ERROR", message: "Invalid section" },
  attributes: {
    "gen_ai.span.kind": "TOOL",
    "agentic.tool.type": "skill",
    "agentic.tool.name": "C",
    "agentic.tool.derived": true,
    "agentic.tool.call.arguments": '{"section":"usage"}',
    "gen_ai.tool.call.result": "Invalid section",
  },
}

// The summary endpoint omits recentCalls. Both history rows are inferred,
// but only one represents an unsuccessful attempt to read SKILL.md.
const call = {
  name: "C",
  derived: true,
  status: "error",
  agentProduct: "Codex",
  sourceSystem: "signoz",
  traceId: trace.traceId,
  spanId: invocation.span_id,
  failedRead: false,
  timestamp,
  durationMs: 100,
  lastError: invocation.status.message,
}
const history = [
  call,
  { ...call, spanId: " ", failedRead: true, lastError: "" },
]
const skills = [
  { name: "A", calls: 0, errors: 0, failedReads: 2, derived: true },
  { name: "B", calls: 4, errors: 1, failedReads: 0, derived: false },
  { name: "C", calls: 1, errors: 1, failedReads: 1, derived: true },
].map((row) => ({
  ...row,
  sourceAgents: ["Codex"],
  provenance: {
    inferred: row.derived ? row.calls : 0,
    reported: row.derived ? 0 : row.calls,
  },
  errorRate: row.calls ? row.errors / row.calls : 0,
  measuredCalls: row.calls,
  p50Ms: row.calls ? 100 : null,
  p95Ms: row.calls ? 100 : null,
  totalMs: row.calls * 100,
  lastSeen: row.calls ? timestamp : null,
}))

function metric(scope: Locator, label: string) {
  return scope
    .locator("div:has(> dt)")
    .filter({
      has: scope.page().locator("dt").getByText(label, { exact: true }),
    })
    .locator("dd")
    .first()
}

function filterControl(page: Page) {
  return page.getByRole("combobox", {
    name: uiText("en-US", "labs.skill.topic.filter"),
  })
}

test("Skill filters distinguish failed reads from invocation errors and open the original event", async ({
  page,
}, testInfo) => {
  await prepare(page)
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  const requests: URLSearchParams[] = []
  await page.route("**/labs/skill/observations?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    requests.push(query)
    const data = query.has("history_skill")
      ? {
          calls: history,
          page: 1,
          total: 2,
          unfilteredTotal: 2,
          totalPages: 1,
          complete: true,
          spanCount: 8,
        }
      : {
          overview: {
            skillCount: 3,
            calls: 5,
            errors: 2,
            failedReads: 3,
            errorRate: 0.4,
            provenance: { inferred: 1, reported: 4 },
            p50Ms: 100,
            p95Ms: 100,
            scanned: 8,
          },
          skills,
        }
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          ...trace,
          spans: [{ ...trace.spans[0], name: "Skill invocation" }, invocation],
        },
      },
    })
  )
  await page.goto(catalogue)
  const filter = filterControl(page)
  const names = page.locator("article h3")
  await expect(names).toHaveText(["B", "C", "A"])
  await filter.selectOption("error")
  await expect(names).toHaveText(["B", "C", "A"])
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({
    path: testInfo.outputPath("skill-all-errors.png"),
    animations: "disabled",
  })
  await expect(filter.locator("option:checked")).toHaveText("All errors")
  const overview = page.locator("main dl").first()
  await expect(metric(overview, "File read failures")).toHaveText("3")
  await expect(metric(overview, "Invocation errors")).toHaveText("2")
  await expect(metric(overview, "Calls")).toHaveText("5")
  await expect(metric(overview, "Call error rate")).toHaveText("40.0%")
  const readFilter = overview.getByRole("button", {
    name: "File read failures · 2 skills affected",
  })
  const invocationFilter = overview.getByRole("button", {
    name: "Invocation errors · 2 skills affected",
  })
  await filter.selectOption({ label: "File read failures" })
  await expect(names).toHaveText(["C", "A"])
  await expect(readFilter).toHaveAttribute("aria-pressed", "true")
  const readOnly = page
    .locator("article")
    .filter({ has: page.getByRole("heading", { name: "A", exact: true }) })
  await expect(metric(readOnly, "Calls")).toHaveText("0")
  await expect(metric(readOnly, "Call error rate")).toHaveText("—")
  await expect(readOnly).toContainText("Read attempts by Codex")
  await page.screenshot({
    path: testInfo.outputPath("skill-read-filter.png"),
    animations: "disabled",
  })
  await filter.selectOption({ label: "Invocation errors" })
  await expect(names).toHaveText(["B", "C"])
  await expect(invocationFilter).toHaveAttribute("aria-pressed", "true")
  await expect(
    metric(page.locator("article").first(), "Call error rate")
  ).toHaveText("25.0%")
  await expect(metric(overview, "Call error rate")).toHaveText("40.0%")
  await page.screenshot({
    path: testInfo.outputPath("skill-invocation-filter.png"),
    animations: "disabled",
  })
  await readFilter.press("Enter")
  await expect(names).toHaveText(["C", "A"])
  await expect(filter).toHaveValue("read")
  await invocationFilter.click()
  await expect(names).toHaveText(["B", "C"])
  await expect(filter).toHaveValue("invocation")
  await invocationFilter.press("Space")
  await expect(filter).toHaveValue("all")
  await filter.selectOption("inferred")
  await expect(names).toHaveText(["C", "A"])
  await filter.selectOption("reported")
  await expect(names).toHaveText(["B"])
  await filter.selectOption("error")
  await expect(names).toHaveText(["B", "C", "A"])
  await expect(page.getByText("Showing 3 / 3")).toBeVisible()
  expect(requests).toHaveLength(1)
  expect(requests[0].get("view")).toBe("summary")

  await page.getByRole("heading", { name: "C", exact: true }).click()
  const drawer = page.getByRole("dialog")
  await drawer.getByRole("tab", { name: "Recent calls" }).click()
  await expect(metric(drawer, "File read failures")).toHaveText("1")
  await expect(metric(drawer, "Invocation errors")).toHaveText("1")
  const read = drawer.getByRole("listitem").filter({ hasText: "Read failed" })
  await expect(read).toContainText("Read-inferred")
  await expect(read).toContainText("Read duration")
  await expect(read).toContainText("Original event details unavailable")
  await expect(read.getByRole("link")).toHaveCount(0)
  const failedCall = drawer
    .getByRole("listitem")
    .filter({ hasText: "Invocation failed" })
  await expect(failedCall).toContainText("Read-inferred")
  await expect(failedCall).toContainText("Node duration")
  expect(requests.at(-1)?.get("history_skill")).toBe("C")
  for (const key of [
    "fromTimestamp",
    "toTimestamp",
    "agent_product",
    "agent_uuid",
  ]) {
    expect(requests[0].get(key)).toBeTruthy()
    expect(requests.at(-1)?.get(key)).toBe(requests[0].get(key))
  }
  await page.screenshot({
    path: testInfo.outputPath("skill-failure-history.png"),
    animations: "disabled",
  })
  await failedCall.getByRole("link", { name: "View trace" }).click()
  const detail = page.getByTestId("native-span-detail")
  await expect(detail).toHaveAttribute("data-span-id", invocation.span_id)
  await expect(detail).toContainText('{"section":"usage"}')
  await expect(detail).toContainText(invocation.status.message)
  const target = new URL(page.url()).searchParams
  expect(target.get("traceId")).toBe(trace.traceId)
  expect(target.get("focus_span")).toBe(invocation.span_id)
  expect(target.get("spaceId")).toBe("space-a")
  expect(target.get("source_system")).toBe("signoz")
  expect(target.get("trace_from")).toBe(requests[0].get("fromTimestamp"))
  expect(target.get("trace_to")).toBe(requests[0].get("toTimestamp"))
  expect(fixture.unexpected).toEqual([])
  await page.screenshot({
    path: testInfo.outputPath("skill-original-event.png"),
    animations: "disabled",
  })
})

test("incomplete counters stay unknown and an empty history cannot disprove a recorded failure", async ({
  page,
}) => {
  await prepare(page)
  const fixture = await mcpPage(page, { navigate: false })
  await page.route("**/labs/skill/observations?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    const rows =
      query.get("history_skill") === "C"
        ? [{ ...call, traceId: undefined, failedRead: undefined }]
        : []
    const data = query.has("history_skill")
      ? {
          calls: rows,
          total: rows.length,
          unfilteredTotal: rows.length,
          page: 1,
          totalPages: 1,
          complete: true,
          spanCount: 3,
        }
      : {
          overview: { skillCount: 2, calls: 1, errorRate: null },
          skills: [
            skills[0],
            {
              ...skills[2],
              failedReads: undefined,
              errors: undefined,
              errorRate: null,
            },
          ],
        }
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.goto(catalogue)
  const overview = page.locator("main dl").first()
  await expect(metric(overview, "File read failures")).toHaveText("—")
  await expect(metric(overview, "Invocation errors")).toHaveText("—")
  await expect(overview.getByText("Affected skill count unknown")).toHaveCount(
    2
  )
  const legacy = page.locator("article").first()
  await expect(metric(legacy, "Call errors")).toHaveText("—")
  await expect(legacy).toContainText("File read failures —")
  await legacy.click()
  const drawer = page.getByRole("dialog")
  await drawer.getByRole("tab", { name: "Recent calls" }).click()
  await expect(drawer.getByText("Failed", { exact: true })).toBeVisible()
  await expect(
    drawer.getByText("Original event details unavailable")
  ).toBeVisible()
  await expect(drawer.getByRole("link")).toHaveCount(0)
  await page.keyboard.press("Escape")
  await expect(drawer).toHaveCount(0)
  await filterControl(page).selectOption("error")
  await expect(page.locator("article h3")).toHaveText(["A"])
  await page.locator("article").press("Enter")
  await drawer.getByRole("tab", { name: "Recent calls" }).click()
  await expect(
    drawer.getByText("Original event details unavailable")
  ).toBeVisible()
  await expect(drawer.getByRole("link")).toHaveCount(0)
  expect(fixture.unexpected).toEqual([])
})
