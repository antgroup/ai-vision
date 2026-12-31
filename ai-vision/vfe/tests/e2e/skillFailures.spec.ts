import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

test("Skill failure filters count reads and invocations separately and follow available evidence", async ({
  page,
}, testInfo) => {
  await prepare(page)
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  const agentProduct = "Sample"
  await page.route("**/api/v2/spaces/space-a/agents*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            {
              uuid: "agent",
              agent_product: agentProduct,
              agent_name: agentProduct,
              runtime_type: "sample",
              category: "agent",
            },
          ],
          agent_types: [],
        },
      },
    })
  )
  const failedRead = {
    ...trace.spans.find((span) => span.span_id === "plain")!,
    name: "read",
    status: { code: "ERROR", message: "Permission denied" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "gen_ai.tool.name": "read",
      "gen_ai.tool.call.arguments": JSON.stringify({
        file_path: "/tmp/fixture/skills/atlas/SKILL.md",
      }),
      "gen_ai.tool.call.result": "Permission denied",
    },
  }
  await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { ...trace, spans: [trace.spans[0], failedRead] },
      },
    })
  )
  function counts(calls: number, failedReads: number, errors: number) {
    return {
      calls,
      failedReads,
      errors,
      errorRate: calls ? errors / calls : 0,
      reportedStatusCalls: calls,
      unknownStatusCalls: 0,
      measuredCalls: calls,
      p50Ms: calls ? 100 : null,
      p95Ms: calls ? 100 : null,
      provenance: { inferred: 0, reported: calls },
    }
  }
  const skills = [
    { name: "atlas", ...counts(0, 2, 0) },
    { name: "build", ...counts(4, 0, 1) },
    { name: "check", ...counts(1, 1, 1) },
  ].map((stat) => ({
    ...stat,
    derived: !stat.calls,
    sourceAgents: [agentProduct],
    totalMs: stat.calls * 100,
    lastSeen: null,
  }))
  await page.route("**/labs/skill/observations?*", (route) => {
    const name = new URL(route.request().url()).searchParams.get(
      "history_skill"
    )
    const read = name === "atlas"
    const call = {
      name,
      derived: read,
      failedRead: read,
      status: "error",
      traceId: trace.traceId,
      spanId: read ? failedRead.span_id : "",
      agentProduct,
      sourceSystem: "signoz",
      durationMs: 100,
      timestamp: failedRead.start_time_unix_nano,
      lastError: "",
    }
    const calls =
      name === "check"
        ? [
            { ...call, derived: true, failedRead: true, spanId: "read" },
            { ...call, derived: true, failedRead: false, spanId: "invocation" },
          ]
        : [call]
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
              spanCount: 2,
            }
          : {
              overview: {
                ...counts(5, 3, 2),
                skillCount: skills.length,
                scanned: 8,
              },
              skills,
              relations: [],
            },
      },
    })
  })
  await page.goto(
    "/labs/skill?spaceId=space-a&agent=Sample&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
  )
  const cards = page.locator("article")
  await expect(cards).toHaveCount(3)
  await page.screenshot({
    path: testInfo.outputPath("skill.png"),
    animations: "disabled",
  })
  const filter = page.getByRole("combobox", {
    name: uiText("en-US", "labs.skill.topic.filter"),
    exact: true,
  })
  const names = cards.getByRole("heading")
  const summary = page.getByRole("group", {
    name: uiText("en-US", "labs.skill.failures.title"),
  })
  const reads = summary.getByRole("button", { name: /Failed reads/ })
  const invocations = summary.getByRole("button", { name: /Invocation errors/ })
  await expect(reads).toContainText(/3.*2 Skills/)
  await expect(invocations).toContainText(/2.*2 Skills/)
  await reads.click()
  await expect(names).toHaveText(["check", "atlas"])
  await expect(filter).toHaveValue("read")
  await expect(cards.last().locator("dd").first()).toHaveText("0")
  await page.screenshot({
    path: testInfo.outputPath("reads.png"),
    animations: "disabled",
  })
  await filter.selectOption("invocation")
  await expect(invocations).toHaveAttribute("aria-pressed", "true")
  await expect(names).toHaveText(["build", "check"])
  await expect(cards.first()).toContainText("25.0%")
  await filter.selectOption("error")
  await expect(names).toHaveText(["build", "check", "atlas"])
  const drawer = page.getByRole("dialog")
  const history = drawer.getByRole("tab", {
    name: uiText("en-US", "labs.skill.drawer.callsTab"),
  })
  // 同一个 Skill 在两种过滤器中都出现，推断来源不能决定错误类型。
  await names.nth(1).click()
  await history.click()
  const events = drawer
    .getByRole("listitem")
    .filter({ hasText: "Read-inferred" })
  await expect(events).toHaveCount(2)
  await expect(events.first()).toContainText("Read failed")
  await expect(events.first()).toContainText("Read duration")
  await expect(events.last()).toContainText("Node failed")
  await expect(events.last()).toContainText("Node duration")
  await expect(events.last()).not.toContainText("Read failed")
  await page.keyboard.press("Escape")
  await names.first().click()
  await history.click()
  await expect(
    drawer.getByText(uiText("en-US", "labs.skill.failures.unavailable"))
  ).toBeVisible()
  await expect(drawer.getByRole("link")).toHaveCount(0)
  await page.keyboard.press("Escape")
  await names.last().click()
  await history.click()
  await drawer
    .getByRole("link", { name: uiText("en-US", "labs.skill.drawer.viewTrace") })
    .click()
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    failedRead.span_id
  )
  expect(fixture.unexpected).toEqual([])
})
