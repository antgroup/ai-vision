import { expect, test } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const name = "nonexistent-skill-probe"
const path = `/tmp/fixture/.codex/skills/${name}/SKILL.md`
const stderr = `cat: ${path}: No such file or directory`
const shellSpan = trace.spans.find((span) => span.span_id === "plain")!
const failedShellRead = (file: string, error: string) => ({
  ...shellSpan,
  name: "exec_command",
  attributes: {
    "gen_ai.span.kind": "TOOL",
    "gen_ai.tool.call.name": "exec_command",
    "agentic.tool.call.arguments": JSON.stringify({ cmd: `cat ${file}` }),
    "gen_ai.tool.call.result": `Exit code: 1\nOutput:\n${error}`,
  },
})
const variants = [
  {
    label: "legacy shell output",
    masked: false,
    failedRead: failedShellRead(path, stderr),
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

test("Skill failures separate file reads from invocations and link only referenced events", async ({
  page,
}, testInfo) => {
  const stats = (calls: number, errors: number, failedReads: number) => ({
    calls,
    errors,
    failedReads,
    errorRate: calls ? errors / calls : 0,
    reportedStatusCalls: calls,
    unknownStatusCalls: 0,
    provenance: { inferred: 0, reported: calls },
    p50Ms: calls ? 100 : null,
    p95Ms: calls ? 100 : null,
  })
  const summary = {
    overview: { ...stats(5, 2, 3), skillCount: 3, scanned: 8 },
    skills: [
      { name: "skill-a", ...stats(0, 0, 2) },
      { name: "skill-b", ...stats(4, 1, 0) },
      { name: "skill-c", ...stats(1, 1, 1) },
    ].map((skill) => ({
      ...skill,
      derived: !skill.calls,
      sourceAgents: ["Codex"],
      totalMs: skill.calls * 100,
      lastSeen: skill.calls ? shellSpan.start_time_unix_nano : null,
    })),
  }
  const file = "/tmp/fixture/.codex/skills/skill-c/SKILL.md"
  const error = `cat: ${file}: Permission denied`
  const failedRead = failedShellRead(file, error)
  const read = {
    name: "skill-c",
    derived: true,
    failedRead: true,
    status: "error",
    traceId: trace.traceId,
    spanId: failedRead.span_id,
    agentProduct: "Codex",
    sourceSystem: "signoz",
    durationMs: 100,
    timestamp: shellSpan.start_time_unix_nano,
    lastError: "",
  }
  const history = {
    calls: [read, { ...read, derived: false, failedRead: false, spanId: " " }],
    page: 1,
    limit: 5,
    total: 2,
    unfilteredTotal: 2,
    totalPages: 1,
    complete: true,
    spanCount: 8,
  }
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  await page.route("**/signoz/trace/labs-trace/detail*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { ...trace, spans: [trace.spans[0], failedRead] },
      },
    })
  )
  await page.route("**/labs/skill/observations?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    const data = query.get("history_skill") === "skill-c" ? history : summary
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.goto(
    "/labs/skill?spaceId=space-a&agent=Codex&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
  )

  const screenshot = (step: string) =>
    page.screenshot({
      path: testInfo.outputPath(`skill-667-${step}.png`),
      animations: "disabled",
    })
  const breakdown = page.getByRole("group", { name: "Failure breakdown" })
  const filter = page.getByRole("combobox", { name: "Filter Skills" })
  const titles = page.locator("article").getByRole("heading")
  const cases = [
    {
      label: "File read failures",
      value: "readError",
      count: "3",
      affected: "2 affected skills",
      names: ["skill-a", "skill-c"],
    },
    {
      label: "Invocation errors",
      value: "invocationError",
      count: "2",
      affected: "2 affected skills",
      names: ["skill-b", "skill-c"],
    },
    {
      label: "All errors",
      value: "error",
      count: "5",
      affected: "3 affected skills",
      names: ["skill-a", "skill-b", "skill-c"],
    },
  ]
  for (const { label, count, affected } of cases) {
    const tile = breakdown.getByRole("button", { name: label })
    await expect(tile.getByText(count, { exact: true })).toBeVisible()
    await expect(tile).toContainText(affected)
  }
  const metric = (label: string) =>
    page
      .locator("dl > div")
      .filter({ has: page.locator("dt", { hasText: label }) })
      .first()
      .locator("dd")
      .first()
  await expect(metric("Observed records")).toHaveText("5")
  await expect(metric("Node failure rate")).toHaveText("40.0%")
  await screenshot("overview")

  await page.getByRole("combobox", { name: "Sort Skills" }).selectOption("name")
  for (const { label, names } of cases) {
    await filter.selectOption({ label })
    await expect(titles).toHaveText(names)
  }
  for (const { label, value, names } of cases) {
    await breakdown.getByRole("button", { name: label }).click()
    await expect(filter).toHaveValue(value)
    await expect(titles).toHaveText(names)
    await screenshot(value)
  }

  await titles.filter({ hasText: "skill-c" }).click()
  const drawer = page.getByRole("dialog")
  await drawer.getByRole("tab", { name: "Recent calls", exact: true }).click()
  const rows = drawer.getByRole("listitem")
  const invocation = rows.filter({ hasText: "Node failed" })
  await expect(invocation).toContainText("Details unavailable")
  await expect(invocation.getByRole("link")).toHaveCount(0)
  const source = rows
    .filter({ hasText: "Read failed" })
    .getByRole("link", { name: "View trace" })
  await expect(source).toBeVisible()
  await screenshot("drawer")
  await source.click()
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("traceId") === read.traceId &&
      url.searchParams.get("focus_span") === read.spanId
  )
  const focused = page.getByTestId("native-span-detail")
  await expect(focused).toHaveAttribute("data-span-id", read.spanId)
  await expect(focused).toContainText(error)
  await screenshot("event")
})
