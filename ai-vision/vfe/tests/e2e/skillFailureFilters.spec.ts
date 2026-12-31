import { expect, test, type Locator } from "@playwright/test"
import { mcpPage, prepare, trace } from "./traceLabs.fixtures"

const errorSpan = trace.spans.find((span) => span.span_id === "plain")!

function call(
  name: string,
  failedRead: boolean,
  spanId: string,
  status: "ok" | "error" = "error"
) {
  return {
    name,
    // Both failures of "C" are inferred, so only failedRead tells them apart.
    derived: true,
    failedRead,
    status,
    traceId: spanId ? trace.traceId : "",
    spanId,
    agentProduct: "Codex",
    sourceSystem: "signoz",
    durationMs: 100,
    timestamp: errorSpan.start_time_unix_nano,
    lastError: "",
  }
}

const histories: Record<string, ReturnType<typeof call>[]> = {
  A: [call("A", true, errorSpan.span_id), call("A", true, "a-2")],
  B: [
    call("B", false, ""),
    ...["b-2", "b-3", "b-4"].map((id) => call("B", false, id, "ok")),
  ],
  C: [call("C", true, "c-1"), call("C", false, "c-2")],
  D: [call("D", false, "d-1", "ok"), call("D", false, "d-2", "ok")],
}

/** Same counters as the scan endpoint: failed reads never enter calls. */
function counters(rows: ReturnType<typeof call>[]) {
  const calls = rows.filter((row) => !row.failedRead)
  const errors = calls.filter((row) => row.status === "error").length
  return {
    calls: calls.length,
    errors,
    failedReads: rows.length - calls.length,
    errorRate: calls.length ? errors / calls.length : 0,
    reportedStatusCalls: calls.length,
    unknownStatusCalls: 0,
    measuredCalls: calls.length,
    p50Ms: calls.length ? 100 : null,
    p95Ms: calls.length ? 100 : null,
    provenance: { inferred: calls.length, reported: 0 },
  }
}

const skills = Object.entries(histories).map(([name, rows]) => ({
  ...counters(rows),
  name,
  derived: true,
  totalMs: 0,
  lastSeen: errorSpan.start_time_unix_nano,
  sourceAgents: ["Codex"],
}))
const summary = {
  overview: { ...counters(Object.values(histories).flat()), scanned: 1 },
  skills,
}

async function names(cards: Locator) {
  return (await cards.getByRole("heading").allTextContents()).sort()
}

test("failed reads and invocation errors are counted, filtered and opened separately", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route("**/labs/skill/observations?*", (route) => {
    const name = new URL(route.request().url()).searchParams.get(
      "history_skill"
    )
    const calls = name ? histories[name] : []
    return route.fulfill({
      json: {
        code: 0,
        data: name
          ? {
              calls,
              page: 1,
              limit: 5,
              total: calls.length,
              unfilteredTotal: calls.length,
              totalPages: 1,
              complete: true,
              spanCount: calls.length,
            }
          : summary,
      },
    })
  })
  await page.goto(
    "/labs/skill?spaceId=space-a&agent=Codex&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
  )

  const cards = page.locator('article[role="button"]')
  await expect(cards).toHaveCount(4)
  const stat = (label: string) =>
    page
      .locator("dl > div")
      .filter({ has: page.locator("dt", { hasText: label }) })
      .first()
  const records = stat("Observed records")
  const rate = stat("Node failure rate")
  await page.screenshot({
    path: testInfo.outputPath("skill-failures-all.png"),
    animations: "disabled",
  })
  // Seven calls and two errors: the three failed reads enter neither number.
  await expect(records.locator("dd").first()).toHaveText("7")
  await expect(records).toContainText("3 failed reads in 2 Skills")
  await expect(rate.locator("dd").first()).toHaveText("28.6%")
  await expect(rate).toContainText("2 invocation errors in 2 Skills")

  const filter = page.getByRole("combobox", { name: "Filter Skills" })
  for (const [label, expected] of [
    ["File read failures", ["A", "C"]],
    ["Invocation errors", ["B", "C"]],
    ["All errors", ["A", "B", "C"]],
    ["Includes inferred reads", ["A", "B", "C", "D"]],
  ] as const) {
    await filter.selectOption({ label })
    await expect.poll(() => names(cards)).toEqual(expected)
    await expect(rate.locator("dd").first()).toHaveText("28.6%")
    await page.screenshot({
      path: testInfo.outputPath(
        `skill-failures-${label.toLowerCase().replaceAll(" ", "-")}.png`
      ),
      animations: "disabled",
    })
  }

  const drawer = page.getByRole("dialog")
  const openHistory = async (name: string) => {
    await cards.filter({ has: page.getByRole("heading", { name }) }).click()
    await drawer.getByRole("tab", { name: "Recent calls", exact: true }).click()
    await expect(drawer.getByRole("listitem")).toHaveCount(
      histories[name].length
    )
  }

  await openHistory("C")
  await expect(drawer).toContainText("1 failed read · 1 invocation error")
  const rows = drawer.getByRole("listitem")
  await expect(rows.nth(0)).toContainText("Read failed")
  await expect(rows.nth(0)).toContainText("Read duration")
  await expect(rows.nth(1)).toContainText("Node failed")
  await expect(rows.nth(1)).toContainText("Node duration")
  await expect(rows.nth(1)).toContainText("Read-inferred")
  await page.screenshot({
    path: testInfo.outputPath("skill-failures-drawer.png"),
    animations: "disabled",
  })
  await drawer.getByRole("button", { name: "Close", exact: true }).click()

  // The failed invocation of "B" carries no trace or span reference.
  await openHistory("B")
  await expect(rows.nth(0)).toContainText("Node failed")
  await expect(rows.nth(0)).toContainText("Event details unavailable")
  await expect(rows.nth(0).getByRole("link")).toHaveCount(0)
  await expect(rows.nth(1).getByRole("link")).toHaveCount(1)
  await page.screenshot({
    path: testInfo.outputPath("skill-failures-unavailable.png"),
    animations: "disabled",
  })
  await drawer.getByRole("button", { name: "Close", exact: true }).click()

  await openHistory("A")
  await rows.nth(0).getByRole("link", { name: "View trace" }).click()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("traceId") === trace.traceId &&
      url.searchParams.get("focus_span") === errorSpan.span_id
  )
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    errorSpan.span_id
  )
})
