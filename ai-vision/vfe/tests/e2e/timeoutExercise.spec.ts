import { expect, test, type Page } from "@playwright/test"
import { guideStorageKey } from "../../src/components/product-guide/state"
import type { OTelSpan } from "../../src/components/traces-otel/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const traceB = "b2222222222222222222222222222222"
const traceA = "a2222222222222222222222222222222"
const agentUuid = "agent"
const userUuid = "reviewer"

function span(
  traceId: string,
  spanId: string,
  name: string,
  offsetMs: number,
  options: {
    parent?: string
    code?: "OK" | "ERROR"
    tool?: boolean
    result?: unknown
  } = {}
): OTelSpan {
  const start = Date.UTC(2026, 9, 16, 12, 0, 0) + offsetMs
  return {
    trace_id: traceId,
    span_id: spanId,
    parent_span_id: options.parent,
    name,
    start_time_unix_nano: new Date(start).toISOString(),
    end_time_unix_nano: new Date(start + 120).toISOString(),
    status: { code: options.code ?? "OK", message: "" },
    attributes: options.tool
      ? {
          "gen_ai.span.kind": "TOOL",
          "gen_ai.tool.name": name,
          "agentic.tool.raw_name": `mcp__storage_policy__${name}`,
          "gen_ai.tool.call.result":
            options.result ?? JSON.stringify({ status: "ok" }),
        }
      : { "gen_ai.span.kind": "AGENT" },
  }
}

async function openTraceWithGuide(
  page: Page,
  {
    traceId,
    spansByTrace,
    demo,
    step = "traces",
  }: {
    traceId: string
    spansByTrace: Record<string, OTelSpan[]>
    demo?: { traceId: string; comparisonTraceId: string; ruleUuid: string }
    step?: string
  }
) {
  await prepare(page, "en-US")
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
  const key = guideStorageKey(userUuid, "space-a", agentUuid)
  await page.addInitScript(
    ({ key, value }) => {
      localStorage.setItem(key, JSON.stringify(value))
    },
    { key, value: { step, status: "active", ...(demo ? { demo } : {}) } }
  )
  if (demo) {
    await page.route("**/api/v2/spaces/space-a/agents", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            agents: [
              {
                uuid: agentUuid,
                agent_product: "Codex",
                agent_name: "Codex Demo",
                runtime_type: "codex",
                category: "agent",
                metadata: { onboarding_demo: { sample_digest: "fixture" } },
              },
            ],
            agent_types: [],
          },
        },
      })
    )
  }
  await page.route("**/spaces/space-a/signoz/trace/*/detail?*", (route) => {
    const id = route.request().url().split("/signoz/trace/")[1].split("/")[0]
    const spans = spansByTrace[id] ?? spansByTrace[traceB]
    return route.fulfill({
      json: {
        code: 0,
        data: {
          traceId: id,
          durationNano: "1000000000",
          spans,
        },
      },
    })
  })
  await page.route("**/spaces/space-a/diagnose/model-connections", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [], total: 0 } } })
  )
  await page.goto(
    `/trace?spaceId=space-a&agent=Codex&agent_uuid=${agentUuid}&source_system=signoz&traceId=${traceId}&range=24h`
  )
  const requests = () =>
    fixture.writes.filter(({ path }) => path.includes("/trace-assistant/ask"))
  return {
    fixture,
    requests,
    detail: page.getByTestId("native-trace-detail"),
    card: page.locator(".product-guide-card"),
  }
}

test("timeout exercise checks B locally, opens 504 span, switches cleanly to A, and routes to project setup", async ({
  page,
}, info) => {
  const spansByTrace = {
    [traceB]: [
      span(traceB, "b000000000000001", "Policy check", 0),
      span(traceB, "b000000000000002", "retrieve_policy", 100, {
        parent: "b000000000000001",
        code: "ERROR",
        tool: true,
        result: JSON.stringify({
          status: "error",
          error: "504 Gateway Timeout",
        }),
      }),
      span(traceB, "b000000000000003", "retrieve_policy", 300, {
        parent: "b000000000000001",
        code: "OK",
        tool: true,
        result: JSON.stringify({ status: "ok", policy: "standard" }),
      }),
    ],
    [traceA]: [
      span(traceA, "a000000000000001", "Policy check", 0),
      span(traceA, "a000000000000002", "retrieve_policy", 100, {
        parent: "a000000000000001",
        code: "OK",
        tool: true,
      }),
    ],
  }
  const { detail, card, requests, fixture } = await openTraceWithGuide(page, {
    traceId: traceB,
    spansByTrace,
    demo: { traceId: traceB, comparisonTraceId: traceA, ruleUuid: "rule-1" },
  })
  await expect(card).toContainText(
    uiText("en-US", "productGuide.steps.investigateOpenB")
  )
  await detail.getByTestId("trace-assistant-open").click()
  const panel = detail.getByTestId("trace-assistant")
  await expect(card).toContainText("Which tools failed?")
  const input = panel.locator("textarea")
  await input.fill("Which tools failed?")
  await input.press("Enter")
  const evidence = panel.getByTestId("trace-evidence")
  await expect(evidence).toHaveCount(1)
  await expect(evidence.first()).toContainText("retrieve_policy")
  await expect(panel).toHaveAttribute(
    "data-guide-last-cited-ids",
    "b000000000000002"
  )
  await page.screenshot({
    path: info.outputPath("timeout-exercise-trace-b.png"),
    animations: "disabled",
  })
  await evidence.first().click()
  await expect(detail).toHaveAttribute(
    "data-guide-selected",
    "b000000000000002"
  )
  await expect(detail).toContainText("504 Gateway Timeout")
  await page.screenshot({
    path: info.outputPath("timeout-exercise-span-504.png"),
    animations: "disabled",
  })
  await card
    .getByRole("button", {
      name: uiText("en-US", "productGuide.actions.openComparisonTrace"),
      exact: true,
    })
    .click()
  await expect(detail).toHaveAttribute("data-guide-trace", traceA)
  await detail.getByTestId("trace-assistant-open").click()
  const panelA = detail.getByTestId("trace-assistant")
  await expect(panelA.getByTestId("trace-evidence")).toHaveCount(0)
  await expect(panelA).not.toContainText("b000000000000002")
  const inputA = panelA.locator("textarea")
  await inputA.fill("Which tools failed?")
  await inputA.press("Enter")
  await expect(panelA.getByTestId("trace-evidence")).toHaveCount(0)
  await expect(card).toContainText(
    uiText("en-US", "productGuide.steps.investigateDone")
  )
  await page.screenshot({
    path: info.outputPath("timeout-exercise-trace-a.png"),
    animations: "disabled",
  })
  await expect(
    card.getByRole("button", {
      name: uiText("en-US", "productGuide.actions.connectOwnProject"),
      exact: true,
    })
  ).toBeVisible()
  await card
    .getByRole("button", {
      name: uiText("en-US", "productGuide.actions.connectOwnProject"),
      exact: true,
    })
    .click()
  await expect(page).toHaveURL(/\/access\?/)
  expect(requests()).toEqual([])
  expect(fixture.unexpected).toEqual([])
})

test("changing the fixtures changes both local AVA answers independently", async ({
  page,
}) => {
  const spansByTrace = {
    [traceB]: [
      span(traceB, "b000000000000001", "Quota check", 0),
      span(traceB, "b000000000000002", "lookup_quota", 100, {
        parent: "b000000000000001",
        code: "ERROR",
        tool: true,
        result: JSON.stringify({
          status: "error",
          error: "503 Service Unavailable",
        }),
      }),
    ],
    [traceA]: [
      span(traceA, "a000000000000001", "Audit check", 0),
      span(traceA, "a000000000000002", "audit_log", 100, {
        parent: "a000000000000001",
        code: "ERROR",
        tool: true,
        result: JSON.stringify({ status: "error", error: "502 Bad Gateway" }),
      }),
    ],
  }
  const { detail, card, requests } = await openTraceWithGuide(page, {
    traceId: traceB,
    spansByTrace,
    demo: { traceId: traceB, comparisonTraceId: traceA, ruleUuid: "rule-1" },
  })
  await detail.getByTestId("trace-assistant-open").click()
  const panelB = detail.getByTestId("trace-assistant")
  await panelB.locator("textarea").fill("Which tools failed?")
  await panelB.locator("textarea").press("Enter")
  await expect(panelB.getByTestId("trace-evidence")).toContainText(
    "lookup_quota"
  )
  await panelB.getByTestId("trace-evidence").click()
  await expect(detail).toContainText("503 Service Unavailable")
  await card
    .getByRole("button", {
      name: uiText("en-US", "productGuide.actions.openComparisonTrace"),
      exact: true,
    })
    .click()
  await detail.getByTestId("trace-assistant-open").click()
  const panelA = detail.getByTestId("trace-assistant")
  await panelA.locator("textarea").fill("Which tools failed?")
  await panelA.locator("textarea").press("Enter")
  await expect(panelA.getByTestId("trace-evidence")).toContainText("audit_log")
  await expect(panelA.getByTestId("trace-evidence")).not.toContainText(
    "lookup_quota"
  )
  expect(requests()).toEqual([])
})

test("skipping returns to the original MCP guide and ordinary projects do not launch the exercise", async ({
  page,
}, info) => {
  const spansByTrace = {
    [traceB]: [
      span(traceB, "b000000000000001", "Policy check", 0),
      span(traceB, "b000000000000002", "retrieve_policy", 100, {
        parent: "b000000000000001",
        code: "ERROR",
        tool: true,
      }),
    ],
  }
  const { card } = await openTraceWithGuide(page, {
    traceId: traceB,
    spansByTrace,
    demo: { traceId: traceB, comparisonTraceId: traceA, ruleUuid: "rule-1" },
  })
  await card
    .getByRole("button", {
      name: uiText("en-US", "productGuide.actions.skipExercise"),
      exact: true,
    })
    .click()
  await expect(card).toContainText(
    uiText("en-US", "productGuide.steps.enhanced")
  )
  await page.screenshot({
    path: info.outputPath("timeout-exercise-skipped-enhanced.png"),
    animations: "disabled",
  })

  // Ordinary project (no demo object in progress) goes straight to "check", never the exercise
  const ordinary = await openTraceWithGuide(page, {
    traceId: traceB,
    spansByTrace,
  })
  await expect(ordinary.card).not.toContainText(
    uiText("en-US", "productGuide.phases.investigate")
  )
  expect(ordinary.requests()).toEqual([])
})

test.describe.configure({ mode: "serial" })
void agentUuid
