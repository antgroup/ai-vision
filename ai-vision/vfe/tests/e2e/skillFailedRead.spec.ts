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

test("Skill errors separate failed reads from invocation errors in the selected period", async ({
  page,
}, testInfo) => {
  await prepare(page)
  await mcpPage(page, { traceDetail: true, navigate: false })
  const skills = [
    { name: "load-config", calls: 0, failedReads: 2, errors: 0 },
    { name: "run-checks", calls: 4, failedReads: 0, errors: 1 },
    { name: "publish-report", calls: 1, failedReads: 1, errors: 1 },
  ].map((stat) => ({
    ...stat,
    derived: !stat.calls,
    sourceAgents: ["Codex"],
    provenance: { inferred: 0, reported: stat.calls },
    errorRate: stat.calls ? stat.errors / stat.calls : null,
    reportedStatusCalls: stat.calls,
    unknownStatusCalls: 0,
    lastSeen: null,
    totalMs: null,
    p50Ms: null,
    p95Ms: null,
  }))
  await page.route("**/labs/skill/observations?*", (route) => {
    const query = new URL(route.request().url()).searchParams
    const history = query.get("history_skill")
    return route.fulfill({
      json: {
        code: 0,
        data: history
          ? {
              calls: [
                {
                  name: history,
                  derived: false,
                  status: "error",
                  agentProduct: "Codex",
                  traceId: "",
                  spanId: "",
                  durationMs: null,
                  timestamp: null,
                },
              ],
              page: 1,
              limit: 5,
              total: 1,
              unfilteredTotal: 1,
              totalPages: 1,
              complete: true,
              spanCount: 1,
            }
          : {
              skills,
              overview: {
                calls: 5,
                errors: 2,
                failedReads: 3,
                errorRate: 0.4,
                skillCount: 3,
                scanned: 3,
                reportedStatusCalls: 5,
                unknownStatusCalls: 0,
                p50Ms: null,
                p95Ms: null,
                provenance: { inferred: 0, reported: 5 },
              },
            },
      },
    })
  })
  await page.goto(
    "/labs/skill?spaceId=space-a&agent=Codex&from=2026-10-16T00%3A00%3A00Z&to=2026-10-17T00%3A00%3A00Z"
  )
  const cards = page.locator("article")
  await expect(cards).toHaveCount(3)
  await page.screenshot({
    path: testInfo.outputPath("skill-errors.png"),
    animations: "disabled",
  })
  const filter = page.getByRole("combobox", { name: "Filter Skills" })
  await expect(
    page.getByText("File read failures 3 · 2 skills affected")
  ).toBeVisible()
  await expect(
    page.getByText("Invocation errors 2 · 2 skills affected")
  ).toBeVisible()
  await filter.selectOption({ label: "All errors" })
  await expect(cards).toHaveCount(3)
  await filter.selectOption({ label: "File read failures" })
  await expect(cards).toHaveCount(2)
  await expect(cards.filter({ hasText: "load-config" })).toBeVisible()
  await expect(cards.filter({ hasText: "publish-report" })).toBeVisible()
  await page.screenshot({
    path: testInfo.outputPath("read-filter.png"),
    animations: "disabled",
  })
  await filter.selectOption({ label: "Invocation errors" })
  await expect(cards).toHaveCount(2)
  const run = cards.filter({ hasText: "run-checks" })
  await expect(run).toContainText("25.0%")
  await expect(cards.filter({ hasText: "publish-report" })).toBeVisible()
  await page.screenshot({
    path: testInfo.outputPath("invocation-filter.png"),
    animations: "disabled",
  })
  await run.click()
  const drawer = page.getByRole("dialog")
  await drawer.getByRole("tab", { name: "Recent calls" }).click()
  await expect(drawer.getByText("Event details unavailable")).toBeVisible()
  await expect(drawer.getByRole("link", { name: "View trace" })).toHaveCount(0)
})
