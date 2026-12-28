import { readFileSync } from "node:fs"
import { join } from "node:path"
import { expect, test, type Page } from "@playwright/test"
import {
  mcpPage,
  prepare,
  projectCurrentTraceListPreview,
  uiText,
} from "./traceLabs.fixtures"
import { localVersionObservation } from "./version.fixtures"

// Controlled API fixtures exercising the real rendered React/VFE error states
// across Trace List and Model Pricing without external SigNoz/OceanBase services.
const recovered = projectCurrentTraceListPreview(
  JSON.parse(
    readFileSync(
      new URL(
        "../../../../docs/testing/evidence/trace-summary-pagination-20261212/recovered-page-20.json",
        import.meta.url
      ),
      "utf8"
    )
  )
)

const screenshotDir = process.env.CAPACITY_SCREENSHOT_DIR

async function saveScreenshot(
  page: Page,
  filename: string,
  testInfoPath: string
) {
  await page.screenshot({
    path: screenshotDir ? join(screenshotDir, filename) : testInfoPath,
    animations: "disabled",
  })
}

test("Trace list differentiates 429 busy vs 413 page, window, single-trace, and single-span limits", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await prepare(page, "en-US")
  await mcpPage(page, { navigate: false })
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

  type Mode =
    | "ok"
    | "busy"
    | "page_encoded_limit"
    | "window_source_limit"
    | "single_trace_limit"
    | "single_span_limit"

  let mode: Mode = "page_encoded_limit"
  const requestedLimits: number[] = []

  await page.route("**/signoz/traces/list", (route) => {
    const params = route.request().postDataJSON()
    requestedLimits.push(params.limit)
    if (
      mode === "ok" ||
      (mode === "page_encoded_limit" && params.limit <= 10)
    ) {
      return route.fulfill({ json: { code: 0, data: recovered } })
    }
    if (mode === "busy") {
      return route.fulfill({
        status: 429,
        headers: { "Retry-After": "5" },
        json: {
          code: 3037,
          message: "Trace query could not be completed right now",
          data: { reason: "query_capacity_busy" },
        },
      })
    }
    return route.fulfill({
      status: 413,
      json: {
        code: 3036,
        message: `Simulated ${mode}`,
        data: { reason: mode },
      },
    })
  })
  await page.route("**/signoz/traces/io", (route) =>
    route.fulfill({ json: { code: 0, data: { data: [] } } })
  )

  const query = new URLSearchParams({
    spaceId: "space-a",
    agent: "OpenCode",
    agent_uuid: "agent",
    from: "2026-12-11T00:00:00.000Z",
    to: "2026-12-11T00:01:00.000Z",
  })
  const label = (key: string) => uiText("en-US", key)
  const retryButton = page.getByRole("button", {
    name: label("common.retry"),
    exact: true,
  })

  // 1. page_encoded_limit: offers actionable "Switch to 10 per page", no blind Retry.
  await page.goto(`/trace?${query}`)
  await expect(
    page.getByText(label("queryCapacity.pageEncodedLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  const reducePageBtn = page.getByRole("button", {
    name: label("queryCapacity.reducePageSize").replace("{{count}}", "10"),
    exact: true,
  })
  await expect(reducePageBtn).toBeVisible()
  await saveScreenshot(
    page,
    "trace-list-413-page-encoded-limit.png",
    testInfo.outputPath("trace-list-413-page-encoded-limit.png")
  )

  // Clicking "Switch to 10 per page" re-queries with limit=10 and recovers.
  await reducePageBtn.click()
  await expect(
    page.getByRole("row").filter({ hasText: "fixture" })
  ).toHaveCount(20)
  expect(requestedLimits).toEqual([20, 10])

  // 2. window_source_limit: explains narrowing time range (no Retry button).
  mode = "window_source_limit"
  await page.reload()
  await expect(
    page.getByText(label("queryCapacity.windowSourceLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await saveScreenshot(
    page,
    "trace-list-413-window-source-limit.png",
    testInfo.outputPath("trace-list-413-window-source-limit.png")
  )

  // 3. single_trace_limit: explains narrowing time range still fails if trace remains included.
  mode = "single_trace_limit"
  await page.reload()
  await expect(
    page.getByText(label("queryCapacity.singleTraceLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await saveScreenshot(
    page,
    "trace-list-413-single-trace-limit.png",
    testInfo.outputPath("trace-list-413-single-trace-limit.png")
  )

  // 4. single_span_limit: explains single Span payload limit.
  mode = "single_span_limit"
  await page.reload()
  await expect(
    page.getByText(label("queryCapacity.singleSpanLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await saveScreenshot(
    page,
    "trace-list-413-single-span-limit.png",
    testInfo.outputPath("trace-list-413-single-span-limit.png")
  )

  // 5. 429 transient concurrency busy: shows retryable busy notice with Retry-After and Retry button.
  mode = "busy"
  await page.reload()
  await expect(
    page.getByRole("alert").filter({ hasText: label("traceLabels.listBusy") })
  ).toBeVisible()
  await expect(retryButton).toBeVisible()
  await saveScreenshot(
    page,
    "trace-list-429-busy.png",
    testInfo.outputPath("trace-list-429-busy.png")
  )
})

test("Model Pricing differentiates 429 busy vs 413 single-trace limit (zh-CN)", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await prepare(page, "zh-CN")
  await page.context().addCookies([
    {
      name: "csrftoken",
      value: "fixture-csrf",
      domain: "127.0.0.1",
      path: "/",
    },
  ])

  let inventoryMode: "single_trace_limit" | "busy" = "single_trace_limit"

  await page.route("**/api/**", async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (path === "/api/v1/version") return ok(localVersionObservation)
    if (path === "/api/v1/auth/me" || path === "/api/v1/user/me")
      return ok({
        user_uuid: "reviewer",
        name: "Reviewer",
        email: "review@example.invalid",
      })
    if (path === "/api/v1/spaces")
      return ok({
        items: [
          {
            space_id: "space-a",
            name: "Pricing review",
            type: 2,
            scope: 1,
            description: null,
            creator_name: "Reviewer",
            owner_uuid: "reviewer",
            is_owner: true,
            can_manage_admins: true,
            can_transfer_ownership: true,
            member_count: 1,
            agent_count: 1,
            status: 1,
            gmt_create: "2026-10-26T00:00:00Z",
            role: 1,
            permissions: ["model_pricing.read"],
            collaboration_enabled: true,
          },
        ],
      })
    if (path === "/api/v2/spaces/space-a/agents")
      return ok({ agents: [], agent_types: [] })
    const base = "/api/v1/spaces/space-a/model-pricing"
    if (path === `${base}/exchange-rates`)
      return ok({
        baseCurrency: "USD",
        supportedCurrencies: ["USD", "CNY", "JPY"],
        rates: { USD: "1", CNY: "7.2", JPY: "150" },
        snapshotId: "fx-fixture",
        rateDate: "2026-10-23",
        fetchedAt: "2026-10-26T00:00:00Z",
        sourceName: "ECB",
        sourceUrl: "https://www.ecb.europa.eu/",
        status: "ready",
        lastError: null,
        scope: "global",
        canManage: false,
      })
    if (path === base)
      return ok({
        catalog: {
          snapshotId: "snapshot-a",
          fetchedAt: "2026-10-26T00:00:00Z",
          modelCount: 1,
          status: "ready",
          lastError: null,
          scope: "global",
          warnings: [],
        },
        rules: [],
        canManage: false,
      })
    if (path === `${base}/inventory`) {
      if (inventoryMode === "busy") {
        return route.fulfill({
          status: 429,
          headers: { "Retry-After": "1" },
          json: {
            code: 3037,
            message: "Pricing inventory is busy. Retry shortly.",
            data: { reason: "query_capacity_busy" },
          },
        })
      }
      return route.fulfill({
        status: 413,
        json: {
          code: 3036,
          message:
            "Pricing inventory includes a Trace that exceeds the single-Trace payload budget.",
          data: { reason: "single_trace_limit", limit_bytes: 134217728 },
        },
      })
    }
    return route.fulfill({ status: 404, json: { code: 404, message: path } })
  })

  const label = (key: string) => uiText("zh-CN", key)
  const retryButton = page.getByRole("button", {
    name: label("common.retry"),
    exact: true,
  })

  await page.goto(
    "/model-pricing?spaceId=space-a&from=2026-12-11T00:00:00.000Z&to=2026-12-11T01:00:00.000Z"
  )
  await expect(
    page.getByText(label("queryCapacity.singleTraceLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await saveScreenshot(
    page,
    "model-pricing-413-single-trace-zh.png",
    testInfo.outputPath("model-pricing-413-single-trace-zh.png")
  )

  inventoryMode = "busy"
  await page.reload()
  await expect(page.getByText(label("queryCapacity.busy"))).toBeVisible()
  await expect(retryButton).toBeVisible()
  await saveScreenshot(
    page,
    "model-pricing-429-busy-zh.png",
    testInfo.outputPath("model-pricing-429-busy-zh.png")
  )
})

test("Prepared list 3040 capacity reasons and single-trace outline 413 give accurate guidance without blind retry (zh-CN)", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ reducedMotion: "reduce" })
  await prepare(page, "zh-CN")
  await mcpPage(page, { navigate: false })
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

  type PreparedMode =
    | "preparation_candidate_limit"
    | "preparation_cache_limit"
    | "preparation_page_payload_limit"
    | "preparation_page_payload_limit_always"
    | "preparation_busy"
    | "ok"

  let mode: PreparedMode = "preparation_candidate_limit"
  const requestedLimits: number[] = []

  await page.route("**/signoz/traces/list", (route) => {
    const params = route.request().postDataJSON()
    requestedLimits.push(params.limit)
    if (
      mode === "ok" ||
      (mode === "preparation_page_payload_limit" && params.limit <= 10)
    ) {
      return route.fulfill({ json: { code: 0, data: recovered } })
    }
    if (mode === "preparation_busy") {
      return route.fulfill({
        status: 429,
        headers: { "Retry-After": "1" },
        json: {
          code: 3037,
          message: "Trace summary preparation is busy; retry shortly",
          data: { reason: "preparation_busy" },
        },
      })
    }
    const reason =
      mode === "preparation_page_payload_limit_always"
        ? "preparation_page_payload_limit"
        : mode
    return route.fulfill({
      status: 409,
      json: {
        code: 3040,
        message: "Trace summaries could not be prepared",
        data: { reason },
      },
    })
  })
  await page.route("**/signoz/traces/io", (route) =>
    route.fulfill({ json: { code: 0, data: { data: [] } } })
  )
  await page.route(
    "**/signoz/trace/00000000000000000000000000000027/detail*",
    (route) => {
      const url = new URL(route.request().url())
      expect(url.searchParams.get("allow_outline")).toBe("1")
      return route.fulfill({
        status: 413,
        json: {
          code: 3036,
          message:
            "A Trace in this query exceeds the single-Trace payload budget",
          data: { reason: "single_trace_limit" },
        },
      })
    }
  )

  const query = new URLSearchParams({
    spaceId: "space-a",
    agent: "OpenCode",
    agent_uuid: "agent",
    from: "2026-12-11T00:00:00.000Z",
    to: "2026-12-11T00:01:00.000Z",
  })
  const label = (key: string) => uiText("zh-CN", key)
  const retryButton = page.getByRole("button", {
    name: label("common.retry"),
    exact: true,
  })
  const reducePageBtn = page.getByRole("button", {
    name: label("queryCapacity.reducePageSize").replace("{{count}}", "10"),
    exact: true,
  })

  // 1. 3040 preparation_candidate_limit: time-range guidance, no Retry, no smaller-page button.
  await page.goto(`/trace?${query}`)
  await expect(
    page.getByText(label("queryCapacity.windowSourceLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await expect(reducePageBtn).toHaveCount(0)
  expect(requestedLimits).toEqual([20])
  await saveScreenshot(
    page,
    "trace-list-3040-candidate-limit-zh.png",
    testInfo.outputPath("trace-list-3040-candidate-limit-zh.png")
  )

  // 2. 3040 preparation_cache_limit: time-range guidance, no Retry, no smaller-page button.
  mode = "preparation_cache_limit"
  requestedLimits.length = 0
  await page.reload()
  await expect(
    page.getByText(label("queryCapacity.windowSourceLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await expect(reducePageBtn).toHaveCount(0)
  expect(requestedLimits).toEqual([20])

  // 3. 3040 preparation_page_payload_limit: page-size guidance + "Switch to 10 per page", no Retry.
  mode = "preparation_page_payload_limit"
  requestedLimits.length = 0
  await page.reload()
  await expect(
    page.getByText(label("queryCapacity.pageEncodedLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await expect(reducePageBtn).toBeVisible()
  await saveScreenshot(
    page,
    "trace-list-3040-page-payload-limit-zh.png",
    testInfo.outputPath("trace-list-3040-page-payload-limit-zh.png")
  )

  // Clicking "Switch to 10 per page" sends limit=10 and recovers.
  await reducePageBtn.click()
  await expect(
    page.getByRole("row").filter({ hasText: "fixture" })
  ).toHaveCount(20)
  expect(requestedLimits).toEqual([20, 10])

  // 4. Single oversized trace outline 413: detail drawer explains per-trace limit, no Retry.
  await page.getByRole("row").filter({ hasText: "fixture" }).first().click()
  await expect(
    page.getByText(label("queryCapacity.singleTraceLimitDetail"))
  ).toBeVisible()
  await expect(
    page.getByText(label("queryCapacity.windowSourceLimitNoPage"))
  ).toHaveCount(0)
  await expect(retryButton).toHaveCount(0)
  await saveScreenshot(
    page,
    "trace-detail-413-single-trace-outline-zh.png",
    testInfo.outputPath("trace-detail-413-single-trace-outline-zh.png")
  )

  // 5. 3040 preparation_page_payload_limit at minimum page size (10): no Retry, no smaller-page button.
  mode = "preparation_page_payload_limit_always"
  await page.goto(`/trace?${query}`)
  await expect(reducePageBtn).toBeVisible()
  await reducePageBtn.click()
  await expect(
    page.getByText(label("queryCapacity.pageEncodedLimit"))
  ).toBeVisible()
  await expect(retryButton).toHaveCount(0)
  await expect(reducePageBtn).toHaveCount(0)

  // 6. 429 preparation_busy remains retryable.
  mode = "preparation_busy"
  await page.reload()
  await expect(
    page.getByRole("alert").filter({ hasText: label("traceLabels.listBusy") })
  ).toBeVisible()
  await expect(retryButton).toBeVisible()
})
