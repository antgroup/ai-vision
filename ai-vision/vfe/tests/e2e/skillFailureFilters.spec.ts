import { expect, test, type Page } from "@playwright/test"
import { prepare, mcpPage, trace, uiText } from "./traceLabs.fixtures"

const stats = (
  name: string,
  calls: number,
  failedReads: number,
  errors: number
) => ({
  name,
  calls,
  errors,
  failedReads,
  errorRate: calls ? errors / calls : 0,
  reportedStatusCalls: calls,
  unknownStatusCalls: 0,
  measuredCalls: calls,
  p50Ms: calls ? 120 : null,
  p95Ms: calls ? 420 : null,
  derived: !calls,
  totalMs: calls * 180,
  provenance: { inferred: 0, reported: calls },
  lastSeen: calls ? "2026-10-16T00:01:00Z" : null,
  sourceAgents: ["Codex"],
})
const skills = [
  stats("read-paper", 0, 2, 0),
  stats("weekly-report", 4, 0, 1),
  stats("search", 1, 1, 1),
]
const overview = { ...stats("", 5, 3, 2), skillCount: 3, scanned: 8 }

async function catalogue(page: Page, lang: string) {
  await prepare(page, lang)
  await mcpPage(page, { navigate: false, traceDetail: true })
  await page.clock.setFixedTime(new Date("2026-10-16T00:10:00Z"))
  await page.route("**/labs/skill/configs*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data:
          new URL(route.request().url()).searchParams.get("view") === "detail"
            ? null
            : [],
      },
    })
  )
  await page.route("**/labs/skill/observations?*", (route) => {
    const name = new URL(route.request().url()).searchParams.get(
      "history_skill"
    )
    const read = name === "read-paper"
    const event = {
      name,
      derived: read,
      failedRead: read,
      status: "error",
      traceId: read ? trace.traceId : "",
      spanId: read ? "plain" : "",
      agentProduct: "Codex",
      sourceSystem: "signoz",
      durationMs: 100,
      timestamp: "2026-10-16T00:00:02.500Z",
      lastError: read ? "File not found" : "Invalid arguments",
    }
    const calls =
      name !== "weekly-report"
        ? [
            event,
            {
              ...event,
              derived: true,
              failedRead: true,
              spanId: "",
              traceId: "",
              lastError: "File not found",
            },
          ]
        : [
            event,
            ...[1, 2, 3].map((index) => ({
              ...event,
              traceId: "history",
              spanId: String(index),
              status: "ok",
              lastError: "",
            })),
          ]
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
              spanCount: 8,
            }
          : { overview, skills },
      },
    })
  })
  const shell = trace.spans.find((s) => s.span_id === "plain")!
  await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          ...trace,
          spans: [
            trace.spans[0],
            {
              ...shell,
              name: "exec_command",
              status: { code: "ERROR", message: "File not found" },
              attributes: {
                "gen_ai.span.kind": "TOOL",
                "gen_ai.tool.call.name": "exec_command",
                "agentic.tool.call.arguments": JSON.stringify({
                  cmd: "cat /tmp/.codex/skills/read-paper/SKILL.md",
                }),
                "gen_ai.tool.call.result":
                  "Exit code: 1\\nOutput:\\ncat: /tmp/.codex/skills/read-paper/SKILL.md: No such file or directory",
              },
            },
          ],
        },
      },
    })
  )
  await page.goto(
    "/labs/skill?spaceId=space-a&agent=Codex&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
  )
  await expect(page.locator("article")).toHaveCount(3)
  return page.getByRole("combobox", {
    name: uiText(lang, "labs.skill.topic.filter"),
  })
}

const views = [
  { lang: "zh-CN", width: 1440, theme: "light" },
  { lang: "en-US", width: 1100, theme: "light" },
  { lang: "ja-JP", width: 390, theme: "dark" },
] as const
for (const { lang, width, theme } of views) {
  test("Skill failure categories " + lang, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 960 })
    await page.emulateMedia({ colorScheme: theme })
    const filter = await catalogue(page, lang)
    const photo = (mode: string) =>
      page.screenshot({
        path: info.outputPath(mode + "-" + lang + ".png"),
        animations: "disabled",
      })
    await photo("overview")
    await filter.selectOption("error")
    await expect(page.locator("article")).toHaveCount(3)
    await photo("combined")
    const cards = page.locator("article")
    const card = (name: string) =>
      cards.filter({ has: page.getByRole("heading", { name, exact: true }) })
    const text = (key: string) => uiText(lang, "labs.skill." + key)
    const metrics = page.locator("dl").first().locator(":scope > div")
    await expect(metrics.nth(0).locator("dd").first()).toHaveText("5")
    await expect(metrics.nth(1).locator("dd").first()).toHaveText("40.0%")
    for (const [index, key, events] of [
      [0, "readsSummary", "3"],
      [1, "callsSummary", "2"],
    ] as const) {
      await expect(metrics.nth(index)).toContainText(
        text("topic." + key)
          .replace("{{events}}", events)
          .replace("{{skills}}", "2")
      )
    }
    await metrics.nth(0).getByRole("button").focus()
    await expect(page.getByRole("tooltip")).toContainText(
      text("provenance.counts")
        .replace("{{inferred}}", "0")
        .replace("{{reported}}", "5")
    )
    await page.keyboard.press("Escape")
    await filter.selectOption({ label: text("topic.filtercallError") })
    await expect(cards).toHaveCount(2)
    await expect(card("weekly-report")).toBeVisible()
    await expect(card("search")).toBeVisible()
    await photo("calls")
    const drawer = page.getByRole("dialog")
    const history = drawer.getByRole("tab", {
      name: text("drawer.callsTab"),
      exact: true,
    })
    const open = drawer.getByRole("link", { name: text("drawer.viewTrace") })
    await card("weekly-report").press("Enter")
    await history.click()
    await expect(
      drawer.getByText(text("drawer.eventUnavailable"), { exact: true })
    ).toBeVisible()
    await expect(
      drawer
        .getByRole("listitem")
        .filter({ hasText: text("drawer.eventUnavailable") })
        .getByRole("link")
    ).toHaveCount(0)
    await expect(open).toHaveCount(3)
    await photo("missing")
    await page.keyboard.press("Escape")
    await expect(drawer).toBeHidden()
    await card("search").click()
    await history.click()
    for (const key of ["provenance.nodeError", "provenance.readError"])
      await expect(drawer.getByText(text(key), { exact: true })).toBeVisible()
    await page.keyboard.press("Escape")
    await expect(drawer).toBeHidden()
    await filter.selectOption({ label: text("topic.filterreadError") })
    await expect(cards).toHaveCount(2)
    await expect(card("read-paper")).toBeVisible()
    await expect(card("search")).toBeVisible()
    await expect(card("read-paper").locator("dd").first()).toHaveText("0")
    await expect(metrics.nth(1).locator("dd").first()).toHaveText("40.0%")
    await photo("reads")
    await card("read-paper").click()
    await history.click()
    await expect(
      drawer.getByText(text("provenance.readError"), { exact: true })
    ).toHaveCount(2)
    await expect(open).toHaveAttribute(
      "href",
      /traceId=labs-trace.*focus_span=plain/
    )
    await photo("history")
    await open.click()
    await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
      "data-span-id",
      "plain"
    )
    await photo("event")
  })
}
