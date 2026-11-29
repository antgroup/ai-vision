import { expect, test, type Locator } from "@playwright/test"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

test.use({ timezoneId: "UTC" })

const language = "en-US"
const createdAt = "2026-11-29T00:00:00+00:00"
const sessionId = "shared-session"
const timeRange = { from: "2026-10-16T00:00:00Z", to: "2026-10-16T01:00:00Z" }
const sessionIO = [{ id: trace.traceId, input: "Find the issue" }]
const session = {
  sessionId,
  traceCount: 1,
  traceIds: [trace.traceId],
  traces: [trace.spans[0]],
  io: sessionIO,
  timeRange,
}
async function expectUncoveredText(locator: Locator) {
  await expect
    .poll(() =>
      locator.evaluate((element) => {
        const { x, y, width, height } = element.getBoundingClientRect()
        return element.contains(
          element.ownerDocument.elementFromPoint(x + width / 2, y + height / 2)
        )
      })
    )
    .toBe(true)
}

const cases = [
  {
    name: "one-hour Trace expiration",
    type: "trace",
    expiresAt: "2026-11-29T01:00:00+00:00",
    expected: "Expires at 11/29/2026, 1:00:00 AM UTC",
  },
  {
    name: "seven-day session expiration",
    type: "session",
    expiresAt: "2026-12-06T00:00:00+00:00",
    expected: "Expires at 12/6/2026, 12:00:00 AM UTC",
  },
  { name: "missing expiration", type: "trace", expiresAt: undefined },
  {
    name: "invalid expiration",
    type: "session",
    expiresAt: "2026-02-30T00:00:00Z",
  },
] as const

for (const scenario of cases) {
  test(`${scenario.name} in the share dialog and recipient banner`, async ({
    context,
    page,
  }) => {
    const { type, expiresAt } = scenario
    const expected = "expected" in scenario ? scenario.expected : undefined
    const resourceId = type === "trace" ? trace.traceId : sessionId
    const sharePath = `/share/${type}?payload=fixture&sig=fixture`

    await prepare(page, language)
    const creator = await mcpPage(page, { traceDetail: true, navigate: false })
    if (type === "session") {
      const meta = { page: 1, limit: 20, totalItems: 1, totalPages: 1 }
      await page.route("**/signoz/sessions/list", (route) =>
        route.fulfill({
          json: {
            code: 0,
            data: {
              data: [
                {
                  session_id: sessionId,
                  trace_count: session.traceCount,
                  start_time_unix_nano: timeRange.from,
                  end_time_unix_nano: timeRange.to,
                },
              ],
              meta,
            },
          },
        })
      )
      await page.route("**/signoz/sessions/usage", (route) =>
        route.fulfill({ json: { code: 0, data: { data: [] } } })
      )
      await page.route("**/signoz/sessions/io", (route) =>
        route.fulfill({ json: { code: 0, data: { data: [] } } })
      )
      await page.route("**/signoz/traces/list", (route) =>
        route.fulfill({
          json: { code: 0, data: { data: session.traces, meta } },
        })
      )
      await page.route("**/signoz/traces/io", (route) =>
        route.fulfill({ json: { code: 0, data: { data: sessionIO } } })
      )
      await page.route(`**/signoz/session/${sessionId}/detail?*`, (route) =>
        route.fulfill({ json: { code: 0, data: session } })
      )
    }
    await page.route("**/spaces/space-a/share-links/generate", (route) => {
      expect(route.request().method()).toBe("POST")
      expect(route.request().postDataJSON()).toMatchObject({
        resource_type: type,
        resource_id: resourceId,
      })
      return route.fulfill({
        json: { code: 0, data: { url: sharePath, expires_at: expiresAt } },
      })
    })
    await page.route("**/api/v1/share/data?*", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            resource_type: type,
            ...(type === "trace" ? { trace } : { session }),
            protocol: "signoz",
            space_id: "space-a",
            agent_product: "Codex",
            share_info: {
              sharer_name: "Reviewer",
              created_at: createdAt,
              expires_at: expiresAt,
            },
          },
        },
      })
    )

    await page.route(`**/api/v1/share/trace/${trace.traceId}?*`, (route) =>
      route.fulfill({ json: { code: 0, data: trace } })
    )

    const params = new URLSearchParams({
      spaceId: "space-a",
      agent: "Codex",
      from: timeRange.from,
      to: timeRange.to,
      ...(type === "trace" ? { traceId: resourceId } : { view: "session" }),
    })
    await page.goto(`/trace?${params}`)
    if (type === "session") {
      await page.getByRole("row").filter({ hasText: sessionId }).click()
    }
    await page
      .getByRole("button", {
        name: uiText(
          language,
          type === "trace" ? "share.title" : "traceLabels.share"
        ),
        exact: true,
      })
      .click()
    const dialog = page.getByRole("dialog", { name: /^Share Link - / })
    const link = new URL(sharePath, page.url()).href
    await expect(dialog.getByRole("textbox")).toHaveValue(link)
    await expect(dialog).not.toContainText(/7 days|Invalid Date/)
    if (expected)
      await expect(dialog.getByText(expected, { exact: true })).toBeVisible()
    else await expect(dialog).not.toContainText("Expires at")

    await context.grantPermissions(["clipboard-read", "clipboard-write"])
    await dialog.getByRole("button", { name: "Copy Link", exact: true }).click()
    await expect(
      dialog.getByRole("button", { name: "Copied", exact: true })
    ).toBeVisible()
    const copied = await page.evaluate(() => navigator.clipboard.readText())
    expect(copied).toBe(link)
    if (expected)
      await expect(dialog.getByText(expected, { exact: true })).toBeVisible()
    else await expect(dialog).not.toContainText("Expires at")

    await page.goto(copied)
    const banner = page.getByText(/^Shared by Reviewer · /)
    await expect(banner).toBeVisible()
    await expect(banner).toContainText("11/29/2026, 12:00:00 AM")
    await expect(banner).not.toContainText(/7 days|Invalid Date/)
    if (expected) await expect(banner).toContainText(expected)
    else await expect(banner).not.toContainText("Expires at")
    await expectUncoveredText(banner)

    if (type === "session" && expected) {
      await page.getByTitle(uiText(language, "traceLabels.traceDetail")).click()
      const drilldownBanner = page
        .getByTestId("native-trace-detail")
        .getByText(/^Shared by Reviewer · /)
      await expect(drilldownBanner).toContainText(expected)
      await expectUncoveredText(drilldownBanner)
    }
    expect(creator.unexpected).toEqual([])
  })
}
