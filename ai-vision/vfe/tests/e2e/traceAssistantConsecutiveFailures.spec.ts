import { expect, test, type Page } from "@playwright/test"
import type { OTelSpan } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, trace } from "./traceLabs.fixtures"

const BASE_NS = 1_790_000_000_000_000_000n
const MS = 1_000_000n

function toolSpan(
  id: string,
  toolName: string,
  startMs: number,
  endMs: number,
  code: "OK" | "ERROR",
  options: { parent?: string; service?: string } = {}
): OTelSpan {
  return {
    trace_id: trace.traceId,
    span_id: id,
    parent_span_id: options.parent ?? "root",
    name: toolName,
    start_time_unix_nano: (BASE_NS + BigInt(startMs) * MS).toString(),
    end_time_unix_nano: (BASE_NS + BigInt(endMs) * MS).toString(),
    status: { code, message: "" },
    resource: { "service.name": options.service ?? "agent-worker" },
    attributes: { "gen_ai.span.kind": "TOOL", "gen_ai.tool.name": toolName },
  }
}

async function openAssistant(page: Page, calls: OTelSpan[]) {
  await prepare(page)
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
  const root: OTelSpan = {
    ...trace.spans[0],
    name: "Repository sync",
    start_time_unix_nano: BASE_NS.toString(),
    end_time_unix_nano: (BASE_NS + 100n * MS).toString(),
    resource: { "service.name": "agent-worker" },
  }
  await page.route(`**/signoz/trace/${trace.traceId}/detail?*`, (route) =>
    route.fulfill({
      json: { code: 0, data: { ...trace, spans: [root, ...calls] } },
    })
  )
  // Configure a space model to prove consecutive failure analysis makes zero model requests.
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

test("flags adjacent tool failure runs, shows immediate success separately, opens each cited span and makes zero model requests", async ({
  page,
}) => {
  // Root is [1]. Calls [2..6] follow: A fail, A fail, A ok, B fail, A fail.
  const calls: OTelSpan[] = [
    toolSpan("call-1", "github.search", 10, 20, "ERROR"),
    toolSpan("call-2", "github.search", 20, 30, "ERROR"),
    toolSpan("call-3", "github.search", 30, 40, "OK"),
    toolSpan("call-4", "cache.lookup", 40, 50, "ERROR"),
    toolSpan("call-5", "github.search", 50, 60, "ERROR"),
  ]
  const { detail, panel, requests, fixture } = await openAssistant(page, calls)

  const suggestion = panel.getByTestId("ask-insight-tool-consecutive")
  await expect(suggestion).toBeVisible()
  await expect(suggestion).toContainText("github.search")
  await expect(suggestion).toContainText("3/4")
  await suggestion.click()

  // Total 3/4 failures for github.search is retained; only positions [2]-[3] are flagged as a run.
  const groups = panel.getByTestId("assistant-group-row")
  await expect(groups).toHaveCount(1)
  await expect(groups.first()).toContainText("github.search")
  await expect(groups.first()).toContainText("3/4")
  await expect(groups.first()).toContainText("75%")

  const runs = panel.getByTestId("consecutive-failure-run")
  await expect(runs).toHaveCount(1)
  await expect(runs.first()).toContainText("[2]–[3]")

  // Every cited failure span link opens its original call.
  const failureLinks = runs.first().getByTestId("consecutive-failure-span")
  await expect(failureLinks).toHaveCount(2)
  await expect(failureLinks.nth(0)).toContainText("[2]")
  await expect(failureLinks.nth(1)).toContainText("[3]")

  await failureLinks.nth(0).click()
  await expect(detail).toHaveAttribute("data-guide-selected", "call-1")

  await detail.getByTestId("trace-assistant-open").click()
  await failureLinks.nth(1).click()
  await expect(detail).toHaveAttribute("data-guide-selected", "call-2")

  // Immediate subsequent same-tool success is rendered separately with recovery disclaimer and opens call-3.
  await detail.getByTestId("trace-assistant-open").click()
  const immediateSuccess = runs
    .first()
    .getByTestId("consecutive-failure-immediate-success")
  await expect(immediateSuccess).toBeVisible()
  const successLink = immediateSuccess.getByTestId("consecutive-success-span")
  await expect(successLink).toContainText("[4]")
  await expect(panel.getByTestId("consecutive-recovery-note")).toBeVisible()
  await successLink.click()
  await expect(detail).toHaveAttribute("data-guide-selected", "call-3")

  // Asking for Compare failures by tool also retains totals and shows consecutive runs.
  await detail.getByTestId("trace-assistant-open").click()
  const input = panel.locator("textarea")
  await input.fill("Compare failures by tool")
  await input.press("Enter")
  await expect(panel.getByTestId("assistant-groups").last()).toContainText(
    "github.search"
  )
  await expect(panel.getByTestId("assistant-groups").last()).toContainText(
    "cache.lookup"
  )
  await expect(panel.getByTestId("assistant-groups").last()).toContainText(
    "[2]–[3]"
  )

  // Zero model requests were made.
  expect(requests().some(({ path }) => path.endsWith("/ask"))).toBe(false)
  expect(fixture.unexpected).toEqual([])
})

test("does not join interrupted A fail, B fail, A fail sequence while preserving total failure counts", async ({
  page,
}) => {
  const calls: OTelSpan[] = [
    toolSpan("call-1", "github.search", 10, 20, "ERROR"),
    toolSpan("call-2", "cache.lookup", 20, 30, "ERROR"),
    toolSpan("call-3", "github.search", 30, 40, "ERROR"),
  ]
  const { panel, requests, fixture } = await openAssistant(page, calls)

  // No consecutive-failure lead is shown; standard repeated-failure lead appears instead.
  await expect(panel.getByTestId("ask-insight-tool-consecutive")).toHaveCount(0)
  await expect(panel.getByTestId("ask-insight-tool-errors")).toBeVisible()

  const input = panel.locator("textarea")
  await input.fill("Check consecutive tool failures")
  await input.press("Enter")

  await expect(panel.getByTestId("consecutive-failure-run")).toHaveCount(0)
  const groups = panel.getByTestId("assistant-group-row")
  await expect(groups).toHaveCount(2)
  await expect(groups.filter({ hasText: "github.search" })).toContainText("2/2")
  await expect(groups.filter({ hasText: "cache.lookup" })).toContainText("1/1")
  expect(requests().some(({ path }) => path.endsWith("/ask"))).toBe(false)
  expect(fixture.unexpected).toEqual([])
})
