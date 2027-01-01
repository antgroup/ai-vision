import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const name = "nonexistent-skill-probe"
const path = `/tmp/fixture/.codex/skills/${name}/SKILL.md`
const stderr = `cat: ${path}: No such file or directory`
const shellSpan = trace.spans.find((span) => span.span_id === "plain")!
const variants = [
  {
    label: "legacy shell output",
    masked: false,
    failedRead: {
      ...shellSpan,
      name: "exec_command",
      attributes: {
        "gen_ai.span.kind": "TOOL",
        "gen_ai.tool.call.name": "exec_command",
        "agentic.tool.call.arguments": JSON.stringify({ cmd: `cat ${path}` }),
        "gen_ai.tool.call.result": `Exit code: 1\nOutput:\n${stderr}`,
      },
    },
  },
  {
    label: "privacy-mode Codex metadata",
    masked: true,
    failedRead: {
      ...shellSpan,
      name: `skill ${name}`,
      resource: { "aivision.agent.product": "Codex" },
      status: { code: "ERROR", message: "[REDACTED]" },
      attributes: {
        "gen_ai.span.kind": "TOOL",
        "agentic.tool.type": "skill",
        "agentic.tool.name": name,
        "agentic.tool.raw_name": "Bash",
        "agentic.tool.derived": true,
        "gen_ai.tool.call.arguments": "[REDACTED]",
      },
    },
  },
  {
    label: "OpenCode shell setup with redacted output",
    masked: true,
    failedRead: {
      ...shellSpan,
      name: "bash",
      resource: { "ant.agent.product": "OpenCode" },
      status: { code: "ERROR", message: "" },
      attributes: {
        "gen_ai.span.kind": "TOOL",
        "gen_ai.tool.name": "bash",
        "gen_ai.tool.call.arguments": JSON.stringify({
          command: `set -e; cat skills/${name}/SKILL.md 2>/dev/null`,
        }),
        "gen_ai.tool.call.result": "[REDACTED]",
        "code.tool.exit_code": 1,
      },
    },
  },
]

for (const { label, masked, failedRead } of variants) {
  test(`${label}: a failed Skill read stays visible without adding a call and links to its shell span`, async ({
    page,
  }, testInfo) => {
    const agentProduct = failedRead.name === "bash" ? "OpenCode" : "Codex"
    const detail = {
      ...trace,
      spans: [
        { ...trace.spans[0], name: `${agentProduct} missing Skill read` },
        failedRead,
      ],
    }
    await prepare(page)
    await mcpPage(page, { traceDetail: true, navigate: false })
    if (agentProduct === "OpenCode") {
      await page.route("**/api/v2/spaces/space-a/agents", (route) =>
        route.fulfill({
          json: {
            code: 0,
            data: {
              agents: [
                {
                  uuid: "agent",
                  agent_product: "OpenCode",
                  agent_name: "OpenCode",
                  runtime_type: "opencode",
                  category: "agent",
                },
              ],
              agent_types: [],
            },
          },
        })
      )
    }
    await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
      route.fulfill({ json: { code: 0, data: detail } })
    )
    const call = {
      name,
      derived: true,
      failedRead: true,
      status: "error",
      traceId: detail.traceId,
      spanId: failedRead.span_id,
      agentProduct,
      sourceSystem: "signoz",
      durationMs: 100,
      timestamp: failedRead.start_time_unix_nano,
      lastError: "",
    }
    const stats = {
      calls: 0,
      errors: 0,
      failedReads: 1,
      errorRate: 0,
      reportedStatusCalls: 0,
      unknownStatusCalls: 0,
      measuredCalls: 0,
      p50Ms: null,
      p95Ms: null,
      provenance: { inferred: 0, reported: 0 },
    }
    await page.route("**/labs/skill/observations?*", (route) => {
      const query = new URL(route.request().url()).searchParams
      return route.fulfill({
        json: {
          code: 0,
          data: query.has("history_skill")
            ? {
                calls: [call],
                page: 1,
                limit: 5,
                total: 1,
                unfilteredTotal: 1,
                totalPages: 1,
                complete: true,
                spanCount: detail.spans.length,
              }
            : {
                overview: { ...stats, skillCount: 1, scanned: 1 },
                skills: [
                  {
                    ...stats,
                    name,
                    derived: true,
                    totalMs: 0,
                    lastSeen: null,
                    sourceAgents: [agentProduct],
                    recentCalls: [call],
                  },
                ],
                relations: [],
              },
        },
      })
    })

    await page.goto(
      `/labs/skill?spaceId=space-a&agent=${agentProduct}&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z`
    )
    const card = page.locator("article").filter({
      has: page.getByRole("heading", { name, exact: true }),
    })
    await expect(card).toContainText(/1 failed read/)
    const calls = card.locator("dl > div").filter({
      has: page.locator("dt", {
        hasText: uiText("en-US", "labs.skill.provenance.records"),
      }),
    })
    await expect(calls.locator("dd")).toHaveText("0")
    await card.click()
    const drawer = page.getByRole("dialog")
    await drawer.getByRole("tab", { name: "Recent calls", exact: true }).click()
    await expect(drawer.getByText("Read failed", { exact: true })).toBeVisible()
    if (masked) {
      await expect(drawer).not.toContainText(path)
      await expect(drawer).not.toContainText("No such file or directory")
    }
    const source = drawer.getByRole("link", { name: "View trace", exact: true })
    await expect(source).toHaveAttribute(
      "href",
      new RegExp(`traceId=${detail.traceId}.*focus_span=${failedRead.span_id}`)
    )
    await page.screenshot({
      path: testInfo.outputPath("skill-failed-read-history.png"),
      animations: "disabled",
    })
    await source.click()
    await expect(page).toHaveURL(
      (url) =>
        url.searchParams.get("traceId") === detail.traceId &&
        url.searchParams.get("focus_span") === failedRead.span_id
    )
    const sourceSpan = page.getByTestId("native-span-detail")
    await expect(sourceSpan).toHaveAttribute("data-span-id", failedRead.span_id)
    if (masked) {
      await expect(sourceSpan).not.toContainText(path)
      await expect(sourceSpan).not.toContainText("No such file or directory")
    } else {
      await expect(sourceSpan).toContainText(stderr)
    }
    await page
      .getByRole("button", {
        name: uiText("en-US", "labs.common.backToTrace"),
        exact: true,
      })
      .click()
    const summary = page.locator("section").filter({
      has: page.getByRole("heading", {
        name: uiText("en-US", "labs.skill.trace.title"),
        exact: true,
      }),
    })
    await expect(summary).toContainText("1 skills · 0 calls")
    // The read never became a call: it is reported as a failed read, not as
    // a failed call.
    await expect(summary).not.toContainText("1 failed")
    await expect(summary).toContainText("Read failed")
    await expect(
      summary.getByRole("row").filter({ hasText: name })
    ).toContainText("Read failed")
    if (masked) {
      await expect(summary).not.toContainText(path)
      await expect(summary).not.toContainText("No such file or directory")
    }
    await page.screenshot({
      path: testInfo.outputPath("skill-failed-read-trace.png"),
      animations: "disabled",
    })
  })
}

test("Skill error filters separate reads from invocations and link the original event", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  const invocation = {
    ...shellSpan,
    name: "skill C",
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.type": "skill",
      "agentic.tool.name": "C",
      "agentic.tool.derived": true,
    },
    status: { code: "ERROR", message: "Invalid argument" },
  }
  const call = {
    name: "C",
    derived: true,
    failedRead: false,
    status: "error",
    traceId: trace.traceId,
    spanId: invocation.span_id,
    agentProduct: "Codex",
    sourceSystem: "signoz",
    durationMs: 100,
    timestamp: invocation.start_time_unix_nano,
    lastError: invocation.status.message,
  }
  const history = [
    { ...call, failedRead: true, traceId: "", spanId: "", lastError: "" },
    call,
  ]
  const skills = [
    { name: "A", calls: 0, errors: 0, failedReads: 2, errorRate: 0 },
    { name: "B", calls: 4, errors: 1, failedReads: 0, errorRate: 0.25 },
    { name: "C", calls: 1, errors: 1, failedReads: 1, errorRate: 1 },
  ].map((stat) => ({
    ...stat,
    derived: stat.name !== "B",
    provenance:
      stat.name === "B"
        ? { inferred: 0, reported: 4 }
        : { inferred: stat.calls, reported: 0 },
    sourceAgents: ["Codex"],
    lastSeen: stat.calls ? call.timestamp : null,
    p50Ms: stat.calls ? 100 : null,
    p95Ms: stat.calls ? 100 : null,
  }))
  await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { ...trace, spans: [trace.spans[0], invocation] },
      },
    })
  )
  await page.route("**/labs/skill/observations?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    const data = query.has("history_skill")
      ? {
          calls: history,
          total: 2,
          unfilteredTotal: 2,
          page: 1,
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
            p50Ms: 100,
            p95Ms: 100,
            provenance: { inferred: 1, reported: 4 },
          },
          skills,
        }
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.goto(
    "/labs/skill?spaceId=space-a&agent=Codex&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
  )
  const cards = page.locator('article[role="button"]')
  const filter = page.getByRole("combobox", { name: "Filter Skills" })
  await page.getByRole("combobox", { name: "Sort Skills" }).selectOption("name")
  const metric = (label: string) =>
    page
      .locator("main dl")
      .first()
      .locator(":scope > div")
      .filter({
        has: page.getByText(label, { exact: true }),
      })
      .locator("dd")
  for (const [label, expected, filename] of [
    ["File read failures", ["A", "C"], "failed-reads"],
    ["Invocation errors", ["B", "C"], "invocation-errors"],
    ["All errors", ["A", "B", "C"], "all-errors"],
  ] as const) {
    await filter.selectOption({ label })
    await expect(cards.locator("h3")).toHaveText([...expected])
    await expect(metric("File read failures")).toHaveText([
      "3",
      "2 skills affected",
    ])
    await expect(metric("Invocation errors")).toHaveText([
      "2",
      "2 skills affected",
    ])
    await expect(metric("Calls").first()).toHaveText("5")
    await expect(metric("Invocation error rate")).toHaveText("40.0%")
    await page.screenshot({
      path: testInfo.outputPath(`${filename}.png`),
      animations: "disabled",
    })
  }
  await expect(cards.nth(0).locator("dd")).toHaveText(["0", "0", "—", "—"])
  await expect(cards.nth(1).locator("dd")).toHaveText([
    "4",
    "1",
    "25.0%",
    "100 ms",
  ])
  await expect(cards.nth(2).locator("dd")).toHaveText([
    "1",
    "1",
    "100.0%",
    "100 ms",
  ])
  await cards
    .filter({ has: page.getByRole("heading", { name: "C", exact: true }) })
    .click()
  const drawer = page.getByRole("dialog")
  await drawer.getByRole("tab", { name: "Recent calls" }).click()
  const rows = drawer.getByRole("listitem")
  await expect(rows).toHaveCount(2)
  await expect(drawer).toContainText("1 failed read · 1 invocation error")
  await expect(rows.locator(":scope > span")).toHaveText([
    "Read failed",
    "Invocation error",
  ])
  await expect(rows.nth(0)).toContainText("Read duration")
  await expect(rows.nth(1)).toContainText("Invocation duration")
  await expect(rows.filter({ hasText: "Inferred" })).toHaveCount(2)
  await expect(rows.first()).toContainText("Event details unavailable")
  await expect(rows.first().getByRole("link")).toHaveCount(0)
  await page.screenshot({
    path: testInfo.outputPath("mixed-history.png"),
    animations: "disabled",
  })
  await rows.nth(1).getByRole("link", { name: "View trace" }).click()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("traceId") === call.traceId &&
      url.searchParams.get("focus_span") === call.spanId
  )
  await expect(page.getByTestId("native-span-detail")).toHaveAttribute(
    "data-span-id",
    call.spanId
  )
})
