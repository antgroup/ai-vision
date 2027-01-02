import { expect, test, type Page } from "@playwright/test"
import type {
  NativeTraceDetailResponse,
  OTelSpan,
} from "../../src/components/traces-otel/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

// Synthetic telemetry fixtures only; no external MCP service is invoked.
const ts = (ms: number) =>
  new Date(Date.UTC(2026, 9, 29, 10, 0, 0) + ms).toISOString()

function mcpSpan(
  traceId: string,
  spanId: string,
  rawName: string,
  startMs: number,
  durationMs: number,
  args = "{}"
): OTelSpan {
  return {
    trace_id: traceId,
    span_id: spanId,
    parent_span_id: `${traceId}-root`,
    name: rawName,
    start_time_unix_nano: ts(startMs),
    end_time_unix_nano: ts(startMs + durationMs),
    status: { code: "STATUS_CODE_OK", message: "" },
    attributes: {
      "gen_ai.span.kind": "TOOL",
      "agentic.tool.type": "mcp",
      "agentic.tool.raw_name": rawName,
      "agentic.tool.call.arguments": args,
      "agentic.tool.duration_ms": durationMs,
    },
  }
}

function makeDetail(
  traceId: string,
  task: string,
  spans: OTelSpan[]
): NativeTraceDetailResponse {
  return {
    traceId,
    spans: [
      {
        trace_id: traceId,
        span_id: `${traceId}-root`,
        name: task,
        start_time_unix_nano: ts(0),
        end_time_unix_nano: ts(2500),
        attributes: {},
      },
      ...spans,
    ],
    semantics: {
      rootObservationId: `${traceId}-root`,
      rootSelectionReason: "trace_root:explicit",
      missingParentIds: [],
      input: task,
      output: "Completed",
      outputState: "available",
    },
  }
}

const TRACE_DETAILS: Record<string, NativeTraceDetailResponse> = {
  "trace-a": makeDetail("trace-a", "Answer support question (A)", [
    mcpSpan(
      "trace-a",
      "a-docs-1",
      "mcp__docs__search",
      200,
      140,
      '{"query":"refund policy"}'
    ),
    mcpSpan(
      "trace-a",
      "a-docs-2",
      "mcp__docs__search",
      600,
      165,
      '{"query":"refund window"}'
    ),
  ]),
  "trace-b": makeDetail("trace-b", "Answer support question (B)", [
    mcpSpan(
      "trace-b",
      "b-docs-1",
      "mcp__docs__search",
      220,
      130,
      '{"query":"refund policy"}'
    ),
    mcpSpan(
      "trace-b",
      "b-crm-1",
      "mcp__crm__search",
      520,
      210,
      '{"account":"acct-42"}'
    ),
  ]),
  "trace-c": makeDetail("trace-c", "Answer support question (C)", [
    mcpSpan(
      "trace-c",
      "c-docs-1",
      "mcp__docs__search",
      210,
      125,
      '{"query":"refund policy"}'
    ),
  ]),
  "trace-d": makeDetail("trace-d", "Unselected background task (D)", [
    mcpSpan(
      "trace-d",
      "d-billing-1",
      "mcp__billing__charge",
      300,
      180,
      '{"invoice":"inv-9"}'
    ),
  ]),
}

async function setupInsightsFixture(
  page: Page,
  options: {
    language?: string
    failTraceIds?: string[]
  } = {}
) {
  const language = options.language ?? "en-US"
  const failed = new Set(options.failTraceIds ?? [])
  const detailRequests: string[] = []
  await prepare(page, language)
  const fixture = await mcpPage(page, { navigate: false })

  await page.route("**/signoz/traces/list*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        message: "success",
        data: {
          data: [
            {
              trace_id: "trace-a",
              name: "Answer support question (A)",
              start_time_unix_nano: ts(0),
              end_time_unix_nano: ts(3200),
              span_count: 3,
              total_tokens: 420,
            },
            {
              trace_id: "trace-b",
              name: "Answer support question (B)",
              start_time_unix_nano: ts(5000),
              end_time_unix_nano: ts(8100),
              span_count: 3,
              total_tokens: 510,
            },
            {
              trace_id: "trace-c",
              name: "Answer support question (C)",
              start_time_unix_nano: ts(10000),
              end_time_unix_nano: ts(12400),
              span_count: 2,
              total_tokens: 340,
            },
            {
              trace_id: "trace-d",
              name: "Unselected background task (D)",
              start_time_unix_nano: ts(15000),
              end_time_unix_nano: ts(17000),
              span_count: 2,
              total_tokens: 280,
            },
          ],
          meta: { page: 1, limit: 20, totalItems: 4, totalPages: 1 },
        },
      },
    })
  )

  await page.route("**/signoz/traces/io*", (route) =>
    route.fulfill({ json: { code: 0, message: "success", data: { data: [] } } })
  )

  await page.route("**/signoz/traces/metrics*", (route) =>
    route.fulfill({ json: { code: 0, message: "success", data: {} } })
  )

  await page.route("**/signoz/traces/facets*", (route) =>
    route.fulfill({ json: { code: 0, message: "success", data: {} } })
  )

  await page.route("**/signoz/trace/*/detail*", async (route) => {
    const match = /\/signoz\/trace\/([^/]+)\/detail/.exec(route.request().url())
    const traceId = match ? decodeURIComponent(match[1]) : ""
    detailRequests.push(traceId)
    if (failed.has(traceId)) {
      await route.fulfill({
        status: 500,
        json: { code: 500, message: `Trace ${traceId} unavailable` },
      })
      return
    }
    const detail = TRACE_DETAILS[traceId]
    if (!detail) {
      await route.fulfill({
        status: 404,
        json: { code: 404, message: "not found" },
      })
      return
    }
    await route.fulfill({
      json: { code: 0, message: "success", data: detail },
    })
  })

  return { fixture, detailRequests }
}

const screenshotDir = process.env.CAPTURE_INSIGHTS_SCREENSHOTS_DIR

test("selects 3 traces from NativeTracePage, compares A/B/C, switches baseline without refetch, opens span and returns intact, while keeping pairwise compare working", async ({
  page,
}) => {
  const { fixture, detailRequests } = await setupInsightsFixture(page, {
    language: "en-US",
  })

  await page.goto("/trace?spaceId=space-a&agent=Codex&agent_uuid=agent")
  const checkboxes = page.getByRole("table").getByRole("checkbox")
  await checkboxes.nth(0).check()
  await checkboxes.nth(1).check()

  const compareButton = page.getByRole("button", {
    name: uiText("en-US", "traceCompare.compare"),
    exact: true,
  })
  const insightsButton = page.getByRole("button", {
    name: uiText("en-US", "traceInsights.action"),
    exact: true,
  })

  // With 2 traces selected: pairwise Compare is enabled and Architecture Insights is disabled.
  await expect(compareButton).toBeEnabled()
  await expect(insightsButton).toBeDisabled()

  // Verify pairwise Compare still navigates and loads cleanly.
  await compareButton.click()
  await expect(page).toHaveURL(/\/trace\/compare\?/)
  await expect(page).toHaveURL(/a=trace-a/)
  await expect(page).toHaveURL(/b=trace-b/)
  await page.getByRole("button", { name: /Back to trace list/ }).click()
  await expect(page).toHaveURL(/\/trace\?/)

  // Now select 3 traces (A, B, C) leaving D unselected.
  detailRequests.length = 0
  await checkboxes.nth(0).check()
  await checkboxes.nth(1).check()
  await checkboxes.nth(2).check()
  await expect(compareButton).toBeDisabled()
  await expect(insightsButton).toBeEnabled()

  await insightsButton.click()
  await expect(page).toHaveURL(/\/trace\/insights\?/)
  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
  await expect(page.getByTestId("insights-total-crm.search")).toHaveText("1")
  await expect(page.getByText("billing.charge")).toHaveCount(0)

  const loadedCountBeforeSwitch = detailRequests.length
  expect(loadedCountBeforeSwitch).toBe(3)

  // Switch baseline to trace-c: zero network refetches!
  await page
    .getByTestId("insights-trace-card-trace-c")
    .getByRole("button", {
      name: uiText("en-US", "traceInsights.setAsBaseline"),
    })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-c(?:&|$)/)
  expect(detailRequests.length).toBe(loadedCountBeforeSwitch)

  await expect(page.getByTestId("insights-row-docs.search")).toContainText(
    "+1 extra call"
  )
  await expect(
    page.getByTestId("insights-cell-docs.search-trace-a")
  ).toContainText("+1 extra")
  await expect(page.getByTestId("insights-row-crm.search")).toContainText(
    "New service"
  )
  await expect(
    page.getByTestId("insights-cell-crm.search-trace-b")
  ).toContainText("New service")

  // Expand source spans for docs.search to verify direct span inspection.
  await page
    .getByTestId("insights-row-docs.search")
    .getByRole("button", { name: /Spans \(4\)/ })
    .click()
  await expect(page.getByTestId("insights-spans-docs.search")).toBeVisible()

  if (screenshotDir) {
    await page.screenshot({
      path: `${screenshotDir}/after-insights-baseline-c.png`,
      fullPage: false,
    })
  }

  // Switch baseline to trace-b: zero refetches, crm.search becomes Missing in A and C.
  await page
    .getByTestId("insights-trace-card-trace-b")
    .getByRole("button", {
      name: uiText("en-US", "traceInsights.setAsBaseline"),
    })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-b(?:&|$)/)
  expect(detailRequests.length).toBe(loadedCountBeforeSwitch)
  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
  await expect(page.getByTestId("insights-total-crm.search")).toHaveText("1")
  await expect(page.getByTestId("insights-row-crm.search")).toContainText(
    "Missing in 2 traces"
  )
  await expect(
    page.getByTestId("insights-cell-crm.search-trace-a")
  ).toContainText("Missing (−1)")
  await expect(
    page.getByTestId("insights-cell-crm.search-trace-c")
  ).toContainText("Missing (−1)")

  if (screenshotDir) {
    await page.screenshot({
      path: `${screenshotDir}/after-insights-baseline-b.png`,
      fullPage: false,
    })
  }

  // Open source span a-docs-1 and navigate back preserving all 3 traces and baseline=trace-b.
  await page
    .getByRole("link", { name: "Open span a-docs-1 in trace trace-a" })
    .click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace" &&
      url.searchParams.get("traceId") === "trace-a" &&
      url.searchParams.get("focus_span") === "a-docs-1"
  )
  await page.goBack()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/trace/insights" &&
      url.searchParams.getAll("trace").join(",") ===
        "trace-a,trace-b,trace-c" &&
      url.searchParams.get("baseline") === "trace-b"
  )
  await expect(page.getByTestId("insights-row-crm.search")).toContainText(
    "Missing in 2 traces"
  )
  expect(fixture.unexpected).toEqual([])
})

test("missing baseline pauses comparison at 2/3 coverage and recovers when picking a loaded trace without refetching", async ({
  page,
}) => {
  const { fixture, detailRequests } = await setupInsightsFixture(page, {
    language: "en-US",
    failTraceIds: ["trace-c"],
  })

  await page.goto(
    "/trace/insights?spaceId=space-a&agent=Codex&agent_uuid=agent&source_system=signoz&trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-c"
  )

  const pauseAlert = page.getByTestId("insights-baseline-missing")
  await expect(pauseAlert).toBeVisible()
  await expect(pauseAlert).toContainText("2/3 loaded")
  await expect(page.locator("table")).toHaveCount(0)

  if (screenshotDir) {
    await page.screenshot({
      path: `${screenshotDir}/after-insights-partial-coverage.png`,
      fullPage: false,
    })
  }

  const countBeforePick = detailRequests.length
  await pauseAlert
    .getByRole("button", { name: "Use trace-b as baseline" })
    .click()
  await expect(page).toHaveURL(/[?&]baseline=trace-b(?:&|$)/)
  expect(detailRequests.length).toBe(countBeforePick)

  await expect(page.getByTestId("insights-partial-coverage")).toBeVisible()
  await expect(page.getByTestId("insights-partial-coverage")).toContainText(
    "2/3"
  )
  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("3")
  await expect(page.getByTestId("insights-total-crm.search")).toHaveText("1")
  await expect(
    page.getByTestId("insights-cell-docs.search-trace-c")
  ).toContainText("Unavailable")
  expect(fixture.unexpected).toEqual([])
})

test("ignores late out-of-order responses after refreshing into a newer scope", async ({
  page,
}) => {
  const { fixture } = await setupInsightsFixture(page, { language: "en-US" })
  const slowFirst = Promise.withResolvers<void>()
  let traceACalls = 0

  await page.route("**/signoz/trace/trace-a/detail*", async (route) => {
    traceACalls += 1
    if (traceACalls === 1) {
      await slowFirst.promise
      await route.fulfill({
        json: {
          code: 0,
          message: "success",
          data: makeDetail("trace-a", "Stale response", [
            mcpSpan("trace-a", "stale-1", "mcp__stale__ghost", 100, 50),
          ]),
        },
      })
      return
    }
    await route.fulfill({
      json: { code: 0, message: "success", data: TRACE_DETAILS["trace-a"] },
    })
  })

  await page.goto(
    "/trace/insights?spaceId=space-a&agent=Codex&agent_uuid=agent&source_system=signoz&trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-c"
  )
  await expect.poll(() => traceACalls).toBe(1)

  // Trigger a refresh while the first trace-a request is still pending.
  await page
    .getByRole("button", {
      name: uiText("en-US", "common.refresh"),
      exact: true,
    })
    .click()

  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
  // Now resolve the older in-flight response; it must not overwrite the active model.
  slowFirst.resolve()
  await page.waitForTimeout(150)
  await expect(page.getByText("stale.ghost")).toHaveCount(0)
  await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
  expect(fixture.unexpected).toEqual([])
})

for (const language of ["zh-CN", "ja-JP"] as const) {
  test(`${language}: renders localized Architecture Insights cleanly without horizontal overflow`, async ({
    page,
  }) => {
    const { fixture } = await setupInsightsFixture(page, { language })
    await page.goto(
      "/trace/insights?spaceId=space-a&agent=Codex&agent_uuid=agent&source_system=signoz&trace=trace-a&trace=trace-b&trace=trace-c&baseline=trace-c"
    )
    await expect(page.getByTestId("insights-total-docs.search")).toHaveText("4")
    await expect(page.getByTestId("insights-total-crm.search")).toHaveText("1")
    await expect(page.getByTestId("insights-row-crm.search")).toContainText(
      uiText(language, "traceInsights.badgeAddedService")
    )
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth
      )
    ).toBe(true)
    expect(fixture.unexpected).toEqual([])
  })
}
