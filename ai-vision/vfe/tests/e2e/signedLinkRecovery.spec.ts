import { expect, test, type Page } from "@playwright/test"
import { prepare, trace, uiText } from "./traceLabs.fixtures"

const signature = "payload=fixture&sig=fixture"
const shareInfo = {
  sharer_name: "Fixture reviewer",
  created_at: "2026-10-16T00:00:00Z",
  expires_at: "2099-01-01T00:00:00Z",
}
const traceScope = { space_id: "space-a", agent_product: "Codex" }
const traceData = { trace, ...traceScope }
const observation = {
  id: "fixture-observation",
  traceId: "fixture-trace",
  name: "Recovery fixture observation",
  type: "SPAN",
  input: null,
  output: null,
  metadata: null,
  latency: null,
}
const invalidSignature = {
  code: 3023,
  message: "SHARE_SIGNATURE_INVALID",
  data: { error_key: "SHARE_SIGNATURE_INVALID" },
}

const routes = [
  {
    name: "shared Trace",
    path: "/share/trace",
    endpoint: "/share/data",
    locale: "en-US",
    missing: "share.missingParams",
    invalid: "share.expired",
    invalidBody: invalidSignature,
    loadedText: "MCP decision workflow",
    data: {
      ...traceData,
      resource_type: "trace",
      protocol: "signoz",
      share_info: shareInfo,
    },
  },
  {
    name: "embedded signed Trace",
    path: "/trace-link",
    endpoint: "/trace-link/detail",
    locale: "zh-CN",
    missing: "linkPage.missingSignature",
    invalid: "linkPage.invalidDescription",
    invalidBody: { code: 3023, message: "Signature expired" },
    loadedText: "MCP decision workflow",
    data: traceData,
  },
  {
    name: "embedded signed Observation",
    path: "/observation-link",
    endpoint: "/observation-link/detail",
    locale: "ja-JP",
    missing: "linkPage.missingSignature",
    invalid: "linkPage.invalidDescription",
    invalidBody: {
      message: "Signature expired",
      data: { error_key: "SHARE_SIGNATURE_INVALID" },
    },
    loadedText: observation.name,
    data: {
      trace: { id: observation.traceId },
      observation,
      selected_observation_id: observation.id,
      space_id: "space-a",
    },
  },
]

function retryButton(page: Page, locale: string) {
  return page.getByRole("button", {
    name: uiText(locale, "common.retry"),
    exact: true,
  })
}

for (const scenario of routes) {
  const embedded = scenario.path.endsWith("-link")
  const url = `${scenario.path}?${signature}${embedded ? "&embed=1" : ""}`

  test(`${scenario.name} recovers from HTTP 503 and a network failure on the same link`, async ({
    page,
  }) => {
    await prepare(page, scenario.locale)
    const requests: string[] = []
    const networkFailure = Promise.withResolvers<void>()
    await page.route("**/api/**", async (route) => {
      const request = new URL(route.request().url())
      requests.push(request.pathname + request.search)
      if (request.pathname !== `/api/v1${scenario.endpoint}`) {
        return route.fulfill({ status: 500, body: "Unexpected request" })
      }
      if (requests.length === 1) {
        return route.fulfill({
          status: 503,
          contentType: "text/plain",
          body: "Service Unavailable",
        })
      }
      if (requests.length === 2) {
        await networkFailure.promise
        return route.abort("failed")
      }
      return route.fulfill({ json: { code: 0, data: scenario.data } })
    })

    await page.goto(url)
    const retry = retryButton(page, scenario.locale)
    const retryMessage = page.getByText(
      uiText(scenario.locale, "linkPage.retryDescription"),
      { exact: true }
    )
    const invalidMessage = page.getByText(
      uiText(scenario.locale, scenario.invalid)
    )

    await expect(retryMessage).toBeVisible()
    await expect(invalidMessage).toHaveCount(0)
    expect(requests).toHaveLength(1)

    try {
      await retry.click()
      await expect.poll(() => requests.length).toBe(2)
      await expect(retry).toHaveCount(0)
    } finally {
      networkFailure.resolve()
    }
    await expect(retryMessage).toBeVisible()
    await expect(invalidMessage).toHaveCount(0)

    await retry.press("Enter")
    await expect(
      page.getByText(scenario.loadedText, { exact: true }).first()
    ).toBeVisible()
    await expect(retry).toHaveCount(0)
    if (embedded) {
      await expect(page.getByRole("link", { name: "AI Vision" })).toHaveCount(0)
    }
    expect(new URL(page.url()).pathname + new URL(page.url()).search).toBe(url)
    expect(requests).toEqual(
      Array(3).fill(`/api/v1${scenario.endpoint}?${signature}`)
    )
  })

  test(`${scenario.name} keeps incomplete and rejected links non-retryable`, async ({
    page,
  }) => {
    await prepare(page, scenario.locale)
    const requests: string[] = []
    await page.route("**/api/**", async (route) => {
      const { pathname } = new URL(route.request().url())
      requests.push(pathname)
      if (pathname !== `/api/v1${scenario.endpoint}`) {
        return route.fulfill({ status: 503, body: "Unexpected request" })
      }
      return route.fulfill({ status: 401, json: scenario.invalidBody })
    })

    const retry = retryButton(page, scenario.locale)
    for (const param of ["payload", "sig"]) {
      await page.goto(`${scenario.path}?${param}=fixture`)
      await expect(
        page.getByText(uiText(scenario.locale, scenario.missing), {
          exact: true,
        })
      ).toBeVisible()
      await expect(retry).toHaveCount(0)
    }
    expect(requests).toEqual([])

    await page.goto(url)
    await expect(
      page.getByText(uiText(scenario.locale, scenario.invalid), { exact: true })
    ).toBeVisible()
    await expect(retry).toHaveCount(0)
    expect(requests).toEqual([`/api/v1${scenario.endpoint}`])
  })

  test(`${scenario.name} revalidates when reopened through browser history`, async ({
    page,
  }) => {
    await prepare(page, scenario.locale)
    const deletedResponse = Promise.withResolvers<void>()
    let originalReads = 0
    await page.route(`**/api/v1${scenario.endpoint}?*`, async (route) => {
      const { searchParams } = new URL(route.request().url())
      if (searchParams.get("payload") === "alternate") {
        return route.fulfill({ status: 404, body: "Not found" })
      }
      originalReads += 1
      if (originalReads === 1) {
        return route.fulfill({ json: { code: 0, data: scenario.data } })
      }
      await deletedResponse.promise
      return route.fulfill({ status: 404, body: "Not found" })
    })

    await page.goto(url)
    const content = page.getByText(scenario.loadedText, { exact: true }).first()
    const failed = page.getByText(
      uiText(scenario.locale, "linkPage.retryDescription"),
      { exact: true }
    )
    await expect(content).toBeVisible()

    // Push a different signature without reloading the SPA or its query cache.
    await page.evaluate(
      (next) => {
        window.history.pushState(
          { key: "alternate-link", idx: window.history.state.idx + 1 },
          "",
          next
        )
        window.dispatchEvent(
          new PopStateEvent("popstate", { state: history.state })
        )
      },
      url.replace("payload=fixture", "payload=alternate")
    )
    await expect(failed).toBeVisible()
    try {
      await page.goBack()
      await expect.poll(() => originalReads).toBe(2)
      await expect(content).toHaveCount(0)
      await expect(failed).toHaveCount(0)
    } finally {
      deletedResponse.resolve()
    }

    await expect(failed).toBeVisible()
    await expect(content).toHaveCount(0)
  })
}

test("an unrelated HTTP 401 still offers retry", async ({ page }) => {
  await prepare(page)
  const requests: string[] = []
  await page.route("**/api/**", async (route) => {
    requests.push(new URL(route.request().url()).pathname)
    return route.fulfill({
      status: 401,
      json: { code: 401, message: "Unauthorized" },
    })
  })
  await page.goto(`/trace-link?${signature}`)
  await expect(retryButton(page, "en-US")).toBeVisible()
  await expect(
    page.getByText(uiText("en-US", "linkPage.invalidDescription"))
  ).toHaveCount(0)
  expect(requests).toEqual(["/api/v1/trace-link/detail"])
})

for (const expired of [false, true]) {
  test(`shared session Trace drilldown ${expired ? "keeps its Back action after expiry" : "retries in place"}`, async ({
    page,
  }) => {
    await prepare(page)
    let sessionRequests = 0
    const traceRequests: string[] = []
    const unexpected: string[] = []
    await page.route("**/api/**", async (route) => {
      const request = new URL(route.request().url())
      if (request.pathname === "/api/v1/share/data") {
        sessionRequests++
        return route.fulfill({
          json: {
            code: 0,
            data: {
              ...traceScope,
              resource_type: "session",
              protocol: "signoz",
              share_info: shareInfo,
              session: {
                sessionId: "shared-session",
                traceCount: 1,
                traceIds: [trace.traceId],
                traces: [{ ...trace.spans[0], trace_id: trace.traceId }],
                io: [],
              },
            },
          },
        })
      }
      if (request.pathname === `/api/v1/share/trace/${trace.traceId}`) {
        traceRequests.push(request.search)
        if (expired) {
          return route.fulfill({
            status: 400,
            json: { code: 3023, message: "Share link has expired" },
          })
        }
        if (traceRequests.length === 1) {
          return route.fulfill({ status: 503, body: "Service Unavailable" })
        }
        return route.fulfill({ json: { code: 0, data: trace } })
      }

      unexpected.push(request.pathname)
      return route.fulfill({ status: 500, body: "Unexpected request" })
    })

    await page.goto(`/share/session?${signature}`)
    const openTrace = page.getByTitle(
      uiText("en-US", "traceLabels.traceDetail")
    )
    await openTrace.click()
    await expect(
      page.getByText(uiText("en-US", "share.traceLoadFailed"))
    ).toBeVisible()
    const back = page.getByRole("button", {
      name: uiText("en-US", "share.backToSession"),
    })
    await expect(back).toBeVisible()
    const retry = retryButton(page, "en-US")
    if (expired) {
      await expect(retry).toHaveCount(0)
      await back.click()
    } else {
      await retry.click()
      await expect(
        page.getByText("MCP decision workflow", { exact: true }).first()
      ).toBeVisible()
      await page
        .getByTestId("native-trace-detail")
        .getByRole("button", {
          name: uiText("en-US", "common.close"),
          exact: true,
        })
        .click()
    }
    await expect(openTrace).toBeVisible()
    expect(sessionRequests).toBe(1)
    expect(traceRequests).toEqual(Array(expired ? 1 : 2).fill(`?${signature}`))
    expect(unexpected).toEqual([])
  })
}

test("reopening a shared Session member validates the Trace and refreshes membership when it is gone", async ({
  page,
}) => {
  await prepare(page)
  const deletedResponse = Promise.withResolvers<void>()
  let sessionReads = 0
  let traceReads = 0
  await page.route("**/api/v1/share/data?*", (route) => {
    sessionReads += 1
    if (sessionReads > 1) {
      return route.fulfill({ status: 404, body: "Session no longer exists" })
    }
    return route.fulfill({
      json: {
        code: 0,
        data: {
          ...traceScope,
          resource_type: "session",
          protocol: "signoz",
          share_info: shareInfo,
          session: {
            sessionId: "shared-session",
            traceCount: 1,
            traceIds: [trace.traceId],
            traces: [{ ...trace.spans[0], trace_id: trace.traceId }],
            io: [],
          },
        },
      },
    })
  })
  await page.route(
    `**/api/v1/share/trace/${trace.traceId}?*`,
    async (route) => {
      traceReads += 1
      if (traceReads === 1) {
        return route.fulfill({ json: { code: 0, data: trace } })
      }
      await deletedResponse.promise
      return route.fulfill({ status: 404, body: "Trace no longer exists" })
    }
  )

  await page.goto(`/share/session?${signature}`)
  const openTrace = page.getByTitle(uiText("en-US", "traceLabels.traceDetail"))
  const content = page
    .getByText("MCP decision workflow", { exact: true })
    .first()
  await openTrace.click()
  await expect(content).toBeVisible()
  await page
    .getByTestId("native-trace-detail")
    .getByRole("button", {
      name: uiText("en-US", "common.close"),
      exact: true,
    })
    .click()
  await expect(openTrace).toBeVisible()

  try {
    await openTrace.click()
    await expect.poll(() => traceReads).toBe(2)
    await expect(content).toHaveCount(0)
    await expect(
      page.getByText(uiText("en-US", "share.loadingTrace"))
    ).toBeVisible()
  } finally {
    deletedResponse.resolve()
  }
  await expect(
    page.getByText(uiText("en-US", "share.traceLoadFailed"))
  ).toBeVisible()
  await expect(content).toHaveCount(0)
  await page
    .getByRole("button", { name: uiText("en-US", "share.backToSession") })
    .click()
  await expect.poll(() => sessionReads).toBe(2)
  await expect(
    page.getByText(uiText("en-US", "share.openFailed"))
  ).toBeVisible()
  await expect(openTrace).toHaveCount(0)
})
