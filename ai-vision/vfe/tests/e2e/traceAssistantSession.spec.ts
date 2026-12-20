import { expect, test, type Page } from "@playwright/test"
import {
  mcpPage,
  prepare,
  sharedTrace,
  trace,
  uiText,
} from "./traceLabs.fixtures"

const sessionId = "review-changes"
const sessionUrl = `/trace?spaceId=space-a&agent=Codex&view=session&sessionId=${sessionId}&from=2026-10-15T23:55:00Z&to=2026-10-16T00:30:00Z`
const list = (data: unknown[]) => ({
  data,
  meta: {
    page: 1,
    limit: 200,
    totalItems: data.length,
    totalPages: data.length ? 1 : 0,
  },
})

async function openSession(page: Page, language: string) {
  await prepare(page, language)
  const fixture = await mcpPage(page, { traceDetail: true, navigate: false })
  // The API order deliberately differs from both chronological and usage order.
  const turns = [
    { id: "retry", name: "重试查询", second: 9, duration: 1, tokens: 0 },
    {
      id: trace.traceId,
      name: "查询代码仓库",
      second: 0,
      duration: 6,
      tokens: null,
    },
    {
      id: "report",
      name: "生成审查报告",
      second: 12,
      duration: 2,
      tokens: 960,
    },
    { id: "plan", name: "拆解审查任务", second: -3, duration: 2, tokens: 42 },
  ]
  const timestamp = (seconds: number) =>
    new Date(Date.UTC(2026, 9, 16, 0, 0, seconds)).toISOString()
  await page.route("**/spaces/space-a/signoz/**", (route) => {
    const path = new URL(route.request().url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (path.endsWith("/sessions/list")) return ok(list([]))
    if (path.endsWith(`/session/${sessionId}/detail`))
      return ok({
        sessionId,
        traceIds: turns.map((turn) => turn.id),
        traceCount: turns.length,
        usage: { id: sessionId, totalTokens: null },
      })
    if (path.endsWith("/traces/list")) {
      if (route.request().postDataJSON().purpose !== "session_members")
        return ok(list([]))
      return ok(
        list(
          turns.map((turn) => ({
            trace_id: turn.id,
            session_id: sessionId,
            name: turn.name,
            status_code: turn.id === trace.traceId ? 2 : 1,
            start_time_unix_nano: timestamp(turn.second),
            end_time_unix_nano: timestamp(turn.second + turn.duration),
            usage: { total: turn.tokens },
          }))
        )
      )
    }
    if (path.endsWith("/traces/io"))
      return ok({
        data: turns.map(({ id, name }) => ({
          id,
          input: name,
          output: id === trace.traceId ? "连接超时" : "已完成",
        })),
      })
    return route.fallback()
  })
  await page.goto(sessionUrl)
  const drawer = page.locator("#native-session-detail-sheet")
  await expect(drawer.getByTestId("native-session-turn")).toHaveCount(4)
  await drawer.getByTestId("trace-assistant-open").click()
  return { drawer, fixture }
}

test("reusing the recovery starter still finds the first success after failure", async ({
  page,
}) => {
  const { drawer } = await openSession(page, "en-US")
  const panel = drawer.getByTestId("trace-assistant")
  await panel.getByTestId("more-questions").click()
  await panel.getByTestId("ask-recovery").click()
  const log = panel.getByRole("log")
  const answer = "Turn 2 failed. Turn 3 was the next to report success"
  await expect(log).toContainText(answer)
  await panel.getByTestId("question-history-open").click()
  const run = panel.getByTestId("question-run").first()
  await run.locator("summary").click()
  await run.getByText(uiText("en-US", "traceAssistant.journal.reuse")).click()
  await panel.locator("textarea").press("Enter")
  await expect(log.getByText(answer, { exact: false })).toHaveCount(2)
  await expect(log.getByTestId("trace-evidence")).toHaveText([
    /\[2\]/,
    /\[3\]/,
    /\[2\]/,
    /\[3\]/,
  ])
  const composer = panel.locator("textarea")
  await composer.fill(uiText("en-US", "traceAssistant.prompts.recovery"))
  await composer.press("Enter")
  await expect(log.getByText(answer, { exact: false })).toHaveCount(3)
})

test("session questions keep chronological citations across a failed turn and recovery", async ({
  page,
}, info) => {
  const { drawer, fixture } = await openSession(page, "zh-CN")
  await expect(drawer.getByTestId("native-session-turn").first()).toContainText(
    "42 Token"
  )
  await expect(drawer.getByTestId("native-session-turn").nth(2)).toContainText(
    "0 Token"
  )
  const panel = drawer.getByTestId("trace-assistant")
  await expect(panel.getByTestId("ask-errors")).toBeVisible()
  await expect(panel.getByTestId("ask-tokens")).toBeVisible()
  await panel.getByTestId("ask-sequence").click()
  const evidence = panel.getByTestId("trace-evidence")
  await expect(evidence).toHaveText([
    /拆解审查任务/,
    /查询代码仓库/,
    /重试查询/,
    /生成审查报告/,
  ])
  const composer = panel.locator("textarea")
  await composer.fill("哪些轮次使用的 Token 最多？")
  await composer.press("Enter")
  await expect(evidence).toHaveCount(7)
  await expect(evidence.nth(4)).toContainText("生成审查报告")
  await expect(evidence.nth(6)).toContainText("重试查询")
  await composer.fill("哪一轮失败了？")
  await composer.press("Enter")
  await expect(evidence).toHaveCount(8)
  await expect(evidence.last()).toContainText("[2]")
  await expect(evidence.last()).toContainText("查询代码仓库")
  await page.screenshot({
    path: info.outputPath("session-sequence.png"),
    animations: "disabled",
  })
  await composer.fill("它耗时多久？")
  await composer.press("Enter")
  await expect(evidence).toHaveCount(9)
  await expect(panel).toContainText(
    "[2] 状态为失败，耗时 6.00s，Token 用量 未上报"
  )
  await composer.fill("失败后哪一轮首次报告成功？")
  await composer.press("Enter")
  await expect(evidence).toHaveCount(11)
  await expect(panel).toContainText("首次报告成功的是第 3 轮")
  const browse = panel.getByTestId("question-history-open")
  await browse.click()
  const history = panel.getByTestId("question-history")
  const entries = history.getByTestId("question-run")
  await expect(entries).toHaveCount(5)
  await entries.first().locator("summary").click()
  await expect(entries.first()).toContainText("有耗时 4 条")
  await expect(entries.first()).toContainText("失败 1 条")
  await page.screenshot({
    path: info.outputPath("question-history.png"),
    animations: "disabled",
  })
  await history.getByRole("searchbox").fill("Token 最多")
  await expect(entries).toHaveCount(1)
  await entries.first().locator("summary").click()
  await entries.first().getByText("用当前数据重新提问").click()
  await expect(composer).toHaveValue("哪些轮次使用的 Token 最多？")
  await browse.click()
  await entries.first().locator("summary").click()
  await entries
    .first()
    .getByRole("button", { name: /查询代码仓库/ })
    .click()
  await expect(page.getByTestId("native-trace-detail")).toHaveAttribute(
    "data-guide-trace",
    trace.traceId
  )
  expect(fixture.unexpected).toEqual([])
})

test("Langfuse session questions use only the active session's turns", async ({
  page,
}) => {
  await prepare(page)
  const fixture = await mcpPage(page, { navigate: false })
  await page.route("**/datasource-config", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: { traceSources: ["langfuse"], defaultSource: "langfuse" },
      },
    })
  )
  const traces = [
    {
      id: "b",
      name: "Report",
      timestamp: "2026-10-16T00:00:04Z",
      latency: 1,
      totalTokens: 0,
    },
    {
      id: "a",
      name: "Check",
      timestamp: "2026-10-16T00:00:00Z",
      latency: 3,
      totalTokens: 0,
      usageDetails: { total: 0 },
    },
  ].map((turn) => ({ ...turn, sessionId, input: "Input", output: "Output" }))
  await page.route("**/spaces/space-a/lf/**", (route) => {
    const path = new URL(route.request().url()).pathname
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (path.endsWith("/sessions/list")) return ok(list([]))
    if (path.endsWith(`/session/${sessionId}/detail`))
      return ok({
        id: sessionId,
        traceCount: 2,
        createdAt: traces[1].timestamp,
        traces,
      })
    return route.fallback()
  })
  const drawer = page.getByRole("dialog", {
    name: uiText("en-US", "traceLabels.sessionDetail"),
  })
  await page.goto(sessionUrl)
  await drawer.getByTestId("trace-assistant-open").click()
  const panel = drawer.getByTestId("trace-assistant")
  await panel.getByTestId("ask-sequence").click()
  await expect(panel.getByTestId("trace-evidence")).toHaveText([
    /Check/,
    /Report/,
  ])
  const composer = panel.locator("textarea")
  await composer.fill("Which turn used the most tokens?")
  await composer.press("Enter")
  await expect(panel.getByTestId("trace-evidence")).toHaveText([
    /Check/,
    /Report/,
    /Check/,
  ])
  traces[0].sessionId = "other-session"
  await page.reload()
  await expect(drawer.getByText("Check", { exact: true })).toBeVisible()
  await expect(drawer.getByTestId("trace-assistant-open")).toHaveCount(0)
  expect(fixture.unexpected).toEqual([])
})

test("shared sessions never expose the private assistant or fetch private models", async ({
  page,
}) => {
  await prepare(page)
  const unexpected = await sharedTrace(page, "session")
  const detail = page.getByTestId("native-trace-detail")
  await detail
    .getByRole("button", { name: uiText("en-US", "common.close"), exact: true })
    .click()
  await expect(page.getByTestId("native-session-turn")).toBeVisible()
  await expect(page.getByTestId("trace-assistant-open")).toHaveCount(0)
  expect(unexpected).toEqual([])
})
