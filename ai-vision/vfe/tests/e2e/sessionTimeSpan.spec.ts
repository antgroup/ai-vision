import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const start = "2026-10-16T00:00:00.123456789Z"
const sessions = [
  { id: "multi-hour", end: "2026-10-16T22:09:55.321456789Z" },
  { id: "multi-day", end: "2026-10-17T02:15:10.123456789Z" },
  { id: "unfinished", end: null },
]

const localizedDetails = {
  "en-US": {
    hint: "Elapsed time from the first trace's start to the last trace's end, including idle time between turns.",
    start: "10/16/2026, 12:00:00.123456789 AM UTC",
    end: "10/16/2026, 10:09:55.321456789 PM UTC",
  },
  "zh-CN": {
    hint: "从会话首条轨迹开始到末条轨迹结束，包含轮次之间的空闲时间。",
    start: "2026/10/16 UTC 0:00:00.123456789",
    end: "2026/10/16 UTC 22:09:55.321456789",
  },
  "ja-JP": {
    hint: "最初のトレースの開始から最後のトレースの終了までの経過時間です。ターン間の待ち時間も含みます。",
    start: "2026/10/16 0:00:00.123456789 UTC",
    end: "2026/10/16 22:09:55.321456789 UTC",
  },
}

test.use({ timezoneId: "UTC" })

for (const language of ["en-US", "zh-CN", "ja-JP"] as const) {
  for (const [theme, width] of [
    ["light", 1440],
    ["dark", 800],
  ] as const) {
    test(`${language} ${theme}: Session Time Span explains and reveals the full interval`, async ({
      page,
    }, info) => {
      await page.setViewportSize({ width, height: 1000 })
      await prepare(page, language)
      await page.addInitScript(
        (theme) => localStorage.setItem("theme", theme),
        theme
      )
      const fixture = await mcpPage(page, { navigate: false })
      await page.route("**/signoz/sessions/list", (route) =>
        route.fulfill({
          json: {
            code: 0,
            data: {
              data: sessions.map(({ id, end }) => ({
                session_id: id,
                session_status: "ok",
                trace_count: 2,
                total_tokens: 15,
                created_at: start,
                last_activity: end ?? start,
                start_time_unix_nano: start,
                end_time_unix_nano: end,
                scenes: [],
                ioPreview: {
                  version: "native-session-preview-v1",
                  complete: true,
                  input: "Question",
                  output: "Answer",
                  inputTruncated: false,
                  outputTruncated: false,
                },
              })),
              meta: {
                page: 1,
                limit: 20,
                totalItems: sessions.length,
                totalPages: 1,
              },
            },
          },
        })
      )
      await page.route("**/signoz/session/multi-hour/detail?*", (route) =>
        route.fulfill({
          json: { code: 0, data: { sessionId: "multi-hour", traceIds: [] } },
        })
      )
      await page.route("**/signoz/sessions/usage", (route) =>
        route.fulfill({
          json: {
            code: 0,
            data: { data: sessions.map(({ id }) => ({ id, totalTokens: 15 })) },
          },
        })
      )
      await page.goto(
        "/trace?spaceId=space-a&agent=Codex&view=session&from=2026-10-16T00%3A00%3A00Z&to=2026-10-18T00%3A00%3A00Z"
      )

      const row = (id: string) => page.getByRole("row").filter({ hasText: id })
      const spanLabel = uiText(language, "sessionFilters.duration")
      const header = page
        .getByRole("columnheader")
        .filter({ hasText: spanLabel })
      const help = header.getByRole("button", {
        name: uiText(language, "labs.common.metricHelp").replace(
          "{{metric}}",
          spanLabel
        ),
      })
      const tooltip = page.locator("[data-slot=tooltip-content]")
      const hourSpan = row("multi-hour").getByRole("button", {
        name: "22h 9m",
        exact: true,
      })
      const daySpan = row("multi-day").getByRole("button", {
        name: "1d 2h",
        exact: true,
      })
      await expect(hourSpan).toBeVisible()
      await expect(daySpan).toBeVisible()
      const unfinishedSpan = row("unfinished").getByRole("cell").nth(7)
      await expect(unfinishedSpan).toHaveText("-")
      await expect(unfinishedSpan.getByRole("button")).toHaveCount(0)
      await expect(page.locator("html")).toHaveClass(
        new RegExp(`\\b${theme}\\b`)
      )
      if (language === "en-US" && theme === "light") {
        await page.screenshot({
          path: info.outputPath("sessions.png"),
          animations: "disabled",
        })
      }

      const sessionSearch = page.getByRole("textbox", {
        name: uiText(language, "traceLabels.sessionId"),
      })
      await sessionSearch.focus()
      await page.keyboard.press("Tab")
      await expect(help).toBeFocused()
      await expect(help).toBeInViewport({ ratio: 1 })
      await expect(tooltip).toBeVisible()
      await expect(tooltip).toBeInViewport({ ratio: 1 })
      await expect(tooltip).toContainText(localizedDetails[language].hint)
      await expect(help).toHaveAccessibleDescription(
        localizedDetails[language].hint
      )
      if (language === "en-US" && theme === "light") {
        await page.screenshot({
          path: info.outputPath("header-help.png"),
          animations: "disabled",
        })
      }
      await page.keyboard.press("Escape")
      await expect(tooltip).toBeHidden()
      await expect(help).toBeFocused()
      await page.keyboard.press("Shift+Tab")
      await expect(sessionSearch).toBeFocused()
      await page.keyboard.press("Tab")
      await expect(help).toHaveAccessibleDescription(
        localizedDetails[language].hint
      )
      await page.keyboard.press("Escape")
      await expect(tooltip).toBeHidden()

      await hourSpan.hover()
      await expect(tooltip).toBeVisible()
      const timestampText = (key: string, value: string) =>
        `${uiText(language, key)}: ${value}`
      await expect(tooltip).toContainText(
        timestampText("timeFilter.startTime", localizedDetails[language].start)
      )
      await expect(tooltip).toContainText(
        timestampText("timeFilter.endTime", localizedDetails[language].end)
      )
      await expect(tooltip).toContainText(`${spanLabel}: 22h 9m 55.198s`)
      if (
        (language === "en-US" && theme === "light") ||
        (language === "ja-JP" && theme === "dark")
      ) {
        await page.screenshot({
          path: info.outputPath("precise-span.png"),
          animations: "disabled",
        })
      }
      await page.keyboard.press("Escape")
      await expect(tooltip).toBeHidden()
      await daySpan.focus()
      await expect(daySpan).toBeFocused()
      await expect(tooltip).toContainText(`${spanLabel}: 1d 2h 15m 10s`)
      await page.keyboard.press("Escape")
      await expect(tooltip).toBeHidden()

      await page.mouse.move(0, 0)
      await hourSpan.hover()
      await expect(tooltip).toBeVisible()
      const detail = page.waitForResponse(
        "**/signoz/session/multi-hour/detail?*"
      )
      await hourSpan.click()
      expect((await detail).ok()).toBe(true)
      await expect(
        page.getByRole("dialog", {
          name: uiText(language, "traceLabels.sessionDetail"),
          exact: true,
        })
      ).toBeVisible()
      await expect(tooltip).toBeHidden()
      expect(fixture.unexpected).toEqual([])
    })
  }
}
