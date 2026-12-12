import { expect, test, type Page } from "@playwright/test"
import type {
  AssistantSpan,
  AssistantTrace,
} from "../../src/components/traces/assistant/observability/api"
import { mcpPage, prepare, trace, uiText } from "./traceLabs.fixtures"

const project = "/api/v1/spaces/space-a/trace-assistant/project/traces"
const businessUrl =
  "/trace?spaceId=space-a&agent=Codex&traceId=" + trace.traceId

async function openHistory(page: Page) {
  const drawer = page.getByTestId("native-trace-detail")
  await drawer.getByTestId("trace-assistant-open").click()
  await drawer.getByTestId("question-history-open").click()
  await expect(drawer.getByTestId("question-history")).toBeVisible()
}

type Report = Omit<
  AssistantTrace,
  "created_at" | "helpful" | "can_rate" | "version" | "spans" | "server_state"
> & {
  steps: Pick<AssistantSpan, "name" | "offset_ms" | "duration_ms" | "state">[]
}

// The browser runs AVA. The test server holds its reports across page loads.
// The two nested server spans are fixtures for the timeline only.
function storedTrace({ steps, ...report }: Report): AssistantTrace {
  const root = "0000000000000001"
  const spans: AssistantSpan[] = [
    {
      span_id: root,
      parent_span_id: null,
      name: "assistant.turn",
      state: "ok",
      origin: "browser",
      offset_ms: 0,
      duration_ms: report.elapsed_ms,
    },
  ]
  for (const step of steps) {
    const id = String(spans.length + 1).padStart(16, "0")
    spans.push({
      ...step,
      span_id: id,
      parent_span_id: root,
      origin: "browser",
    })
    if (step.name === "model.request") {
      const ms = Math.floor(step.duration_ms * 0.9)
      const child = {
        origin: "server",
        parent_span_id: id,
        state: "ok",
      } as const
      spans.push(
        {
          ...child,
          name: "model.trial",
          span_id: "0000000000000005",
          offset_ms: step.offset_ms,
          duration_ms: ms,
        },
        {
          ...child,
          name: "answer.validate",
          span_id: "0000000000000006",
          offset_ms: step.offset_ms + ms,
          duration_ms: step.duration_ms - ms,
        }
      )
    }
  }
  return {
    ...report,
    spans,
    created_at: new Date().toISOString(),
    version: "ava-v1",
    server_state: report.mode === "model" ? "answered" : null,
    helpful: null,
    can_rate: true,
  }
}

async function projectApi(page: Page) {
  const reports: Report[] = []
  const records: AssistantTrace[] = []
  const reads: URL[] = []
  await page.route(new RegExp(project + "(?:[/?]|$)"), (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (request.method() === "GET") reads.push(url)
    else expect(request.headers()["x-csrftoken"]).toBe("fixture-csrf")
    if (request.method() === "POST" && url.pathname === project) {
      const report: Report = request.postDataJSON()
      reports.push(report)
      records.unshift(storedTrace(report))
      return ok({ trace_id: report.trace_id })
    }
    if (url.pathname !== project) {
      const record = records.find(
        (r) => url.pathname === project + "/" + r.trace_id
      )
      if (!record) return route.fallback()
      if (request.method() === "PATCH") {
        const body = request.postDataJSON()
        expect(Object.keys(body)).toEqual(["helpful"])
        expect([true, false, null]).toContain(body.helpful)
        record.helpful = body.helpful
      } else if (request.method() !== "GET") return route.fallback()
      return ok(record)
    }
    if (request.method() !== "GET") return route.fallback()
    const q = url.searchParams
    const items = records.filter((r) => {
      const rating =
        r.helpful === null ? "unrated" : r.helpful ? "helpful" : "unhelpful"
      const filters = {
        state: r.state,
        mode: r.mode,
        session_id: r.session_id,
        rating,
      }
      return Object.entries(filters).every(
        ([key, value]) => !q.has(key) || q.get(key) === value
      )
    })
    const summary = {
      answered: 0,
      insufficient: 0,
      failed: 0,
      stopped: 0,
      helpful: 0,
      unhelpful: 0,
    }
    for (const r of items) {
      summary[r.state]++
      if (r.helpful !== null) summary[r.helpful ? "helpful" : "unhelpful"]++
    }
    return ok({
      project: "ava",
      space_wide: false,
      page: 1,
      total: items.length,
      items,
      summary,
    })
  })
  return { reports, reads }
}

test("unsaved turns keep their own traces, timeline and feedback inside the assistant", async ({
  page,
}, info) => {
  await prepare(page)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: [
      "telemetry.trace.read",
      "model_connection.read",
      "diagnosis.execute",
    ],
  })
  const { reports, reads } = await projectApi(page)
  const model = {
    uuid: "connection-a",
    space_uuid: "space-a",
    name: "Trace review",
    endpoint: "https://example.invalid/v1",
    model_name: "review-model",
    api_key_configured: true,
    status: "available",
  }
  await page.route("**/spaces/space-a/diagnose/model-connections", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [model], total: 1 } } })
  )
  const question = "How long did that repository lookup take?"
  const answer = "The repository lookup took two seconds [4]."
  await page.route("**/spaces/space-a/trace-assistant/ask", (route) =>
    route.fulfill({ json: { code: 0, data: { supported: true, answer } } })
  )
  await page.goto(businessUrl)
  const drawer = page.getByTestId("native-trace-detail")
  await drawer.getByTestId("trace-assistant-open").click()
  const assistant = drawer.getByTestId("trace-assistant")
  const inspect = assistant.getByTestId("assistant-view-trace")
  await assistant.getByTestId("ask-errors").click()
  await expect(assistant.getByTestId("trace-evidence")).toContainText(
    "github.search"
  )
  await expect(inspect).toHaveCount(1)
  const connection = assistant.getByTestId("trace-assistant-model")
  await connection.selectOption(model.uuid)
  const composer = assistant.locator("textarea")
  await composer.fill(question)
  await composer.press("Enter")
  await expect(assistant).toContainText(answer)
  await expect(inspect).toHaveCount(2)
  const feedback = assistant.getByTestId("assistant-answer-unhelpful").last()
  await feedback.click()
  await expect(feedback).toHaveAttribute("aria-pressed", "true")
  expect(reads).toHaveLength(0)
  const originalUrl = page.url()
  const timeline = assistant.getByTestId("assistant-trace-timeline")
  const detail = assistant.getByTestId("assistant-trace-detail")
  const rows = assistant.getByTestId("assistant-trace-row")
  const draft = "What happened after that call?"
  await composer.fill(draft)
  await inspect.last().click()
  await expect(timeline).toBeVisible()
  expect(
    reads.some((url) => url.pathname === project + "/" + reports[1].trace_id)
  ).toBe(true)
  await expect(rows).toHaveCount(0)
  await expect(page).toHaveURL(originalUrl)
  const toggle = detail.getByTestId("assistant-trace-unhelpful")
  await expect(toggle).toHaveAttribute("aria-pressed", "true")
  await toggle.click()
  await expect(toggle).toHaveAttribute("aria-pressed", "false")
  await assistant.getByTestId("question-history-open").click()
  await expect(assistant.getByText(answer, { exact: true })).toBeVisible()
  await expect(composer).toHaveValue(draft)
  await expect(connection).toHaveValue(model.uuid)
  await expect(feedback).toHaveAttribute("aria-pressed", "false")
  await feedback.click()
  await expect(feedback).toHaveAttribute("aria-pressed", "true")
  await expect(detail).toHaveCount(0)

  await assistant
    .getByRole("button", { name: uiText("en-US", "traceAssistant.clear") })
    .click()
  await connection.selectOption("")
  await composer.fill("Explain the root cause")
  await composer.press("Enter")
  await expect(assistant).toContainText(
    uiText("en-US", "traceAssistant.unsupported")
  )
  await expect(inspect).toHaveCount(1)
  expect(reports).toHaveLength(3)
  const [first, followUp, fresh] = reports
  expect(first).toMatchObject({
    scope: "spans",
    mode: "local",
    topic: "errors",
    source: "signoz",
    state: "answered",
    turn: 1,
    citation_count: 1,
    total_rows: 5,
  })
  expect(followUp).toMatchObject({
    session_id: first.session_id,
    turn: 2,
    state: "answered",
    mode: "model",
    topic: "latency",
    sample_rows: 5,
    citation_count: 1,
  })
  expect(fresh).toMatchObject({ mode: "local", turn: 1, state: "insufficient" })
  expect(fresh.session_id).not.toBe(first.session_id)
  expect(new Set(reports.map((r) => r.trace_id)).size).toBe(3)
  expect(first.steps.map((s) => s.name)).toEqual([
    "ava.analyze",
    "answer.local",
  ])
  expect(followUp.steps.map((s) => s.name)).toEqual([
    "ava.analyze",
    "context.sample",
    "model.request",
  ])
  expect(JSON.stringify(reports)).not.toMatch(
    /repository lookup|Explain the root cause|github\.search|labs-trace|review-model|connection-a|Find the issue|Verified answer|"(question|answer|rows|excerpts)":/
  )
  expect(fixture.writes.some((w) => w.path.endsWith("/runs"))).toBe(false)
  // A reload clears the recent Q&A journal, but retains the execution traces.
  await page.reload()
  await openHistory(page)
  await expect(assistant.getByTestId("question-run")).toHaveCount(0)
  await expect(page.getByTestId("assistant-traces-nav")).toHaveCount(0)
  await expect(page.locator('a[href^="/assistant-traces"]')).toHaveCount(0)
  const tab = assistant.getByTestId("assistant-history-traces")
  await tab.click()
  await expect(rows).toHaveCount(3)
  await expect(page).toHaveURL(originalUrl)
  await page.screenshot({
    path: info.outputPath("assistant-project.png"),
    animations: "disabled",
  })
  await assistant.getByTestId("assistant-trace-mode").selectOption("model")
  await expect(rows).toHaveCount(1)
  await expect(rows).toHaveAttribute("data-trace-id", followUp.trace_id)
  await page.setViewportSize({ width: 1440, height: 1220 })
  await rows.click()
  await expect(timeline).toBeVisible()
  await expect(rows).toHaveCount(0)
  await expect(detail.getByTestId("assistant-trace-span")).toHaveCount(6)
  const trial = timeline.locator('[data-span-name="model.trial"]')
  await trial.click()
  await expect(trial).toHaveAttribute("aria-pressed", "true")
  await expect(
    timeline.getByText("model.request", { exact: true })
  ).toBeVisible()
  await expect(detail).not.toContainText(/repository lookup|github\.search/)
  await expect(detail.getByTestId("assistant-trace-unhelpful")).toHaveAttribute(
    "aria-pressed",
    "true"
  )
  const helpful = detail.getByTestId("assistant-trace-helpful")
  await helpful.click()
  await expect(helpful).toHaveAttribute("aria-pressed", "true")
  await page.screenshot({
    path: info.outputPath("assistant-timeline.png"),
    animations: "disabled",
  })
  await detail.getByTestId("assistant-trace-session").click()
  await expect(rows).toHaveCount(2)
  await expect(page.locator(`[data-trace-id="${fresh.trace_id}"]`)).toHaveCount(
    0
  )
  expect(
    reads.some((u) => u.searchParams.get("session_id") === first.session_id)
  ).toBe(true)
  await assistant.getByTestId("assistant-trace-rating").selectOption("helpful")
  await expect(rows).toHaveCount(1)
  await expect(rows).toHaveAttribute("data-trace-id", followUp.trace_id)
  await assistant.getByTestId("assistant-trace-state").selectOption("failed")
  await expect(assistant.getByTestId("assistant-traces-empty")).toBeVisible()
  await expect(page).toHaveURL(originalUrl)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await openHistory(page)
  await tab.click()
  await expect(rows).toHaveCount(3)
  const modelRow = assistant.locator(`[data-trace-id="${followUp.trace_id}"]`)
  await modelRow.click()
  await expect(helpful).toHaveAttribute("aria-pressed", "true")
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()
  await expect(rows).toHaveCount(3)
  await expect(detail).toHaveCount(0)
  await modelRow.click()
  await expect(timeline).toBeVisible()
  await trial.click()
  await expect(trial).toHaveAttribute("aria-pressed", "true")
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth)
  ).toBeLessThanOrEqual(390)
  // Membership may be revoked while the stored detail is still open.
  await page.route("**" + project + "/" + followUp.trace_id, (route) =>
    route.fulfill({
      status: 404,
      json: { code: 4040, message: "Space not found" },
    })
  )
  await detail
    .getByRole("button", {
      name: uiText("en-US", "common.refresh"),
      exact: true,
    })
    .click()
  await expect(
    assistant.getByText(uiText("en-US", "assistantTraces.detailError"), {
      exact: false,
    })
  ).toBeVisible()
  await expect(timeline).toHaveCount(0)
  await expect(rows).toHaveCount(0)
  await expect(page).toHaveURL(originalUrl)
  expect(reports).toHaveLength(3)
  expect(fixture.unexpected).toEqual([])
})

test("removing trace access hides execution history and stops automatic monitoring", async ({
  page,
}) => {
  await prepare(page)
  const spacePermissions = ["telemetry.trace.read"]
  const fixture = await mcpPage(page, {
    navigate: false,
    traceDetail: true,
    spacePermissions,
  })
  const { reads, reports } = await projectApi(page)
  await page.goto(businessUrl)
  await openHistory(page)
  const tab = page.getByTestId("assistant-history-traces")
  await tab.click()
  await expect(page.getByTestId("assistant-traces-empty")).toBeVisible()
  expect(reads.length).toBeGreaterThan(0)
  spacePermissions.length = 0
  reads.length = 0
  await page.reload()
  await openHistory(page)
  await expect(tab).toHaveCount(0)
  await page.getByTestId("question-history-open").click()
  await page.getByTestId("ask-errors").click()
  await expect(page.getByTestId("trace-evidence")).toContainText(
    "github.search"
  )
  await expect(page.getByTestId("assistant-view-trace")).toHaveCount(0)
  expect(reads).toEqual([])
  expect(reports).toEqual([])
  expect(fixture.unexpected).toEqual([])
})
