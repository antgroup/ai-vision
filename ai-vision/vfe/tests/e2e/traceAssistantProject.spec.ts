import { expect, test, type Page } from "@playwright/test"
import type {
  AssistantSpan,
  AssistantTrace,
  ModelVerdict,
  ServerSummary,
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
  | "created_at"
  | "version"
  | "spans"
  | "server_state"
  | "server_summary"
  | "display_result"
  | "verified_answer"
> & {
  display_result?: AssistantTrace["display_result"]
  steps: Pick<AssistantSpan, "name" | "offset_ms" | "duration_ms" | "state">[]
}

type ServerTurnMeta = {
  server_state: ModelVerdict
  server_summary: ServerSummary | null
}

// The browser runs AVA. The test server holds its reports across page loads.
// The two nested server spans are fixtures for the timeline only.
function storedTrace(
  { steps, ...report }: Report,
  server?: ServerTurnMeta
): AssistantTrace {
  const root = "0000000000000001"
  const spans: AssistantSpan[] = [
    {
      span_id: root,
      parent_span_id: null,
      name: "assistant.turn",
      state:
        report.state === "failed" || report.state === "stopped"
          ? report.state
          : "ok",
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
  const serverState =
    report.mode === "model" ? (server?.server_state ?? "answered") : null
  const serverSummary =
    report.mode === "model" ? (server?.server_summary ?? "none") : null
  const displayResult = report.display_result ?? null
  const terminal = report.state === "failed" || report.state === "stopped"
  const verifiedAnswer =
    !terminal &&
    report.mode === "model" &&
    displayResult === "verified_answer" &&
    serverSummary === "available" &&
    (serverState === "answered" || serverState === "insufficient")
  const isVerifiedClaim =
    displayResult === "verified_answer" ||
    displayResult === "verified_withheld" ||
    displayResult === "verified_unavailable"
  const effectiveState = terminal
    ? report.state
    : report.mode !== "model"
      ? report.state
      : serverState === "failed"
        ? "failed"
        : isVerifiedClaim
          ? verifiedAnswer
            ? "answered"
            : "insufficient"
          : (serverState ?? report.state)
  return {
    ...report,
    state: effectiveState,
    spans,
    created_at: new Date().toISOString(),
    version: "ava-v1",
    server_state: serverState,
    server_summary: serverSummary,
    display_result: displayResult,
    verified_answer: verifiedAnswer,
  }
}

async function projectApi(
  page: Page,
  options?: {
    initialRecords?: AssistantTrace[]
    serverMeta?: Map<string, ServerTurnMeta>
  }
) {
  const reports: Report[] = []
  const records: AssistantTrace[] = [...(options?.initialRecords ?? [])]
  const serverMeta = options?.serverMeta ?? new Map<string, ServerTurnMeta>()
  const reads: URL[] = []
  const recordServerTurn = (traceRecord: AssistantTrace) => {
    if (traceRecord.server_state) {
      serverMeta.set(traceRecord.trace_id, {
        server_state: traceRecord.server_state,
        server_summary: traceRecord.server_summary ?? null,
      })
    }
    const existing = records.findIndex(
      (r) => r.trace_id === traceRecord.trace_id
    )
    if (existing === -1) records.unshift(traceRecord)
  }
  await page.route(new RegExp(project + "(?:[/?]|$)"), (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (request.method() === "GET") reads.push(url)
    else expect(request.headers()["x-csrftoken"]).toBe("fixture-csrf")
    if (request.method() === "POST" && url.pathname === project) {
      const report: Report = request.postDataJSON()
      reports.push(report)
      const merged = storedTrace(report, serverMeta.get(report.trace_id))
      const existing = records.findIndex((r) => r.trace_id === report.trace_id)
      if (existing === -1) records.unshift(merged)
      else records[existing] = merged
      return ok({ trace_id: report.trace_id })
    }
    expect(request.method()).toBe("GET")
    if (url.pathname !== project) {
      const record = records.find(
        (r) => url.pathname === project + "/" + r.trace_id
      )
      if (!record) return route.fallback()
      // A previously rated trace must still open without exposing controls.
      return ok({ ...record, helpful: false, can_rate: true })
    }
    const q = url.searchParams
    expect(q.has("rating")).toBe(false)
    const items = records.filter((r) => {
      const filters = {
        state: r.state,
        verdict: r.server_state ?? "",
        mode: r.mode,
        session_id: r.session_id,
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
    }
    const verdicts = {
      answered: 0,
      insufficient: 0,
      failed: 0,
      verified_answers: 0,
      verified_with_negative_verdict: 0,
      withheld: 0,
      unavailable: 0,
    }
    for (const r of items) {
      summary[r.state]++
      if (r.server_state) verdicts[r.server_state]++
      if (r.verified_answer) {
        verdicts.verified_answers++
        if (r.server_state === "insufficient")
          verdicts.verified_with_negative_verdict++
      }
      if (
        r.state !== "failed" &&
        r.state !== "stopped" &&
        r.display_result === "verified_withheld" &&
        r.server_summary === "withheld"
      )
        verdicts.withheld++
      if (
        r.state !== "failed" &&
        r.state !== "stopped" &&
        r.display_result === "verified_unavailable" &&
        r.server_summary === "unavailable"
      )
        verdicts.unavailable++
    }
    return ok({
      project: "ava",
      space_wide: false,
      page: 1,
      total: items.length,
      items,
      summary,
      verdicts,
    })
  })
  return { reports, reads, records, recordServerTurn }
}

test("unsaved turns keep their own traces and timeline inside the assistant", async ({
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
  await expect(
    assistant.getByTestId(/^assistant-answer-(un)?helpful$/)
  ).toHaveCount(0)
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
  await expect(
    detail.getByTestId(/^assistant-trace-(un)?helpful$/)
  ).toHaveCount(0)
  await assistant.getByTestId("question-history-open").click()
  await expect(assistant.getByText(answer, { exact: true })).toBeVisible()
  await expect(composer).toHaveValue(draft)
  await expect(connection).toHaveValue(model.uuid)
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
  await expect(assistant.getByTestId("assistant-trace-rating")).toHaveCount(0)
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
  await assistant.getByTestId("assistant-trace-mode").selectOption("local")
  await expect(rows).toHaveCount(1)
  await expect(rows).toHaveAttribute("data-trace-id", first.trace_id)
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
  await expect(detail).toContainText(followUp.trace_id)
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

test("negative model verdicts stay distinct from verified 15-token, zero-token, withheld overlap and unsupported turns", async ({
  page,
}) => {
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
  // Add a 0-token model span (ref [6]) alongside the existing 15-token model span (ref [3])
  // so one trace exercises 15-token subtotal, explicit 0-token call, withheld overlap, and unsupported.
  await page.route(
    /\/api\/v1\/spaces\/space-a\/signoz\/trace\/labs-trace\/detail(?:\?|$)/,
    (route) => {
      const zeroModelSpan = {
        trace_id: "labs-trace",
        span_id: "zero-model",
        parent_span_id: "root",
        name: "zero-token-model",
        start_time_unix_nano: new Date(
          Date.UTC(2026, 9, 16) + 2700
        ).toISOString(),
        end_time_unix_nano: new Date(
          Date.UTC(2026, 9, 16) + 2800
        ).toISOString(),
        attributes: {
          "gen_ai.span.kind": "LLM",
          "gen_ai.request.model": "gpt-6-sol",
          "gen_ai.usage.total_tokens": 0,
        },
        status: { code: "OK", message: "" },
      }
      return route.fulfill({
        json: {
          code: 0,
          data: { ...trace, spans: [...trace.spans, zeroModelSpan] },
        },
      })
    }
  )

  const serverMeta = new Map<string, ServerTurnMeta>()
  const { reports } = await projectApi(page, { serverMeta })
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

  let scenario: "subtotal15" | "zeroCall" | "withheldOverlap" | "unsupported" =
    "subtotal15"
  await page.route("**/spaces/space-a/trace-assistant/ask", (route) => {
    const req = route.request()
    const payload = req.postDataJSON() as {
      total_rows: number
      rows: Array<{ ref: number; call_type?: string; tokens: number | null }>
      summary: { tokens_count: number }
    }
    const traceId = req.headers()["x-ava-trace-id"]
    const modelRows = payload.rows.filter((r) => r.call_type === "model")
    const reportedModels = modelRows.filter((r) => r.tokens !== null)
    const unknownTypes = payload.rows.filter(
      (r) => !r.call_type || r.call_type === "unknown"
    ).length
    if (scenario === "subtotal15") {
      serverMeta.set(traceId, {
        server_state: "insufficient",
        server_summary: "available",
      })
      return route.fulfill({
        json: {
          code: 0,
          data: {
            supported: false,
            answer: "Not enough evidence to confirm total tokens.",
            token_summary: {
              scope: "loaded",
              total_rows: payload.total_rows,
              measured_rows: payload.summary.tokens_count,
              model_calls: modelRows.length,
              reported_model_calls: reportedModels.length,
              missing_model_calls: modelRows.length - reportedModels.length,
              unknown_call_types: unknownTypes,
              reported_model_tokens: 15,
              subtotal_status: "available",
            },
          },
        },
      })
    }
    if (scenario === "zeroCall") {
      const zeroRow = payload.rows.find((r) => r.tokens === 0)!
      serverMeta.set(traceId, {
        server_state: "insufficient",
        server_summary: "available",
      })
      return route.fulfill({
        json: {
          code: 0,
          data: {
            supported: false,
            answer: "Cannot confirm usage for that call.",
            token_summary: {
              scope: "call",
              ref: zeroRow.ref,
              tokens: 0,
            },
          },
        },
      })
    }
    if (scenario === "withheldOverlap") {
      serverMeta.set(traceId, {
        server_state: "insufficient",
        server_summary: "withheld",
      })
      return route.fulfill({
        json: {
          code: 0,
          data: {
            supported: false,
            answer: "Nested calls overlap.",
            token_summary: {
              scope: "loaded",
              total_rows: payload.total_rows,
              measured_rows: payload.summary.tokens_count,
              model_calls: modelRows.length,
              reported_model_calls: reportedModels.length,
              missing_model_calls: modelRows.length - reportedModels.length,
              unknown_call_types: unknownTypes,
              reported_model_tokens: null,
              subtotal_status: "overlap",
            },
          },
        },
      })
    }
    serverMeta.set(traceId, {
      server_state: "insufficient",
      server_summary: "none",
    })
    return route.fulfill({
      json: {
        code: 0,
        data: {
          supported: false,
          answer: "The trace does not contain the downstream root cause.",
        },
      },
    })
  })

  await page.goto(businessUrl)
  const drawer = page.getByTestId("native-trace-detail")
  await drawer.getByTestId("trace-assistant-open").click()
  const assistant = drawer.getByTestId("trace-assistant")
  const connection = assistant.getByTestId("trace-assistant-model")
  await connection.selectOption(model.uuid)
  const composer = assistant.locator("textarea")

  async function askFresh(question: string) {
    const clearBtn = assistant.getByRole("button", {
      name: uiText("en-US", "traceAssistant.clear"),
    })
    if (await clearBtn.isVisible()) await clearBtn.click()
    await composer.fill(question)
    await composer.press("Enter")
  }

  // 1. Negative model verdict + displayed 15-token subtotal.
  scenario = "subtotal15"
  await askFresh("How many tokens were recorded in total?")
  await expect(assistant).toContainText("15 tokens")

  // 2. Negative model verdict + displayed explicit 0 tokens.
  scenario = "zeroCall"
  await askFresh("How many tokens did call [6] report?")
  await expect(assistant).toContainText("0 tokens")

  // 3. Negative model verdict + withheld sum due to overlapping usage.
  scenario = "withheldOverlap"
  await askFresh("How many tokens were recorded in total?")
  await expect(assistant).toContainText(
    uiText("en-US", "traceAssistant.tokenSummary.overlap")
  )

  // 4. Genuinely unsupported question.
  scenario = "unsupported"
  await askFresh("Explain the downstream root cause")
  await expect(assistant).toContainText(
    "The trace does not contain the downstream root cause."
  )

  await expect.poll(() => reports.length).toBe(4)
  const [r15, rZero, rWithheld, rUnsupported] = reports
  expect(r15).toMatchObject({
    mode: "model",
    state: "insufficient",
    display_result: "verified_answer",
  })
  expect(rZero).toMatchObject({
    mode: "model",
    state: "insufficient",
    display_result: "verified_answer",
  })
  expect(rWithheld).toMatchObject({
    mode: "model",
    state: "insufficient",
    display_result: "verified_withheld",
  })
  expect(rUnsupported).toMatchObject({
    mode: "model",
    state: "insufficient",
    display_result: "insufficient",
  })
  // Privacy: no raw questions, answers, token values, or model names in browser telemetry.
  expect(JSON.stringify(reports)).not.toMatch(
    /downstream root cause|Not enough evidence|15 tokens|review-model|gpt-6-sol/
  )

  // QuestionHistory stays unchanged (all 4 runs keep their original QuestionRun state).
  await drawer.getByTestId("question-history-open").click()
  await expect(assistant.getByTestId("question-run")).toHaveCount(4)

  // Switch to Execution traces and verify counts, labels, and separate filters.
  await assistant.getByTestId("assistant-history-traces").click()
  const rows = assistant.getByTestId("assistant-trace-row")
  await expect(rows).toHaveCount(4)

  const counts = assistant.getByTestId("assistant-trace-counts")
  await expect(counts).toContainText("Answered: 2")
  await expect(counts).toContainText("Insufficient: 2")
  await expect(counts).toContainText("Model insufficient: 4")
  await expect(counts).toContainText("Verified despite negative verdict: 2")
  await expect(counts).toContainText("Sum withheld: 1")

  const row15 = assistant.locator(`[data-trace-id="${r15.trace_id}"]`)
  const rowZero = assistant.locator(`[data-trace-id="${rZero.trace_id}"]`)
  const rowWithheld = assistant.locator(
    `[data-trace-id="${rWithheld.trace_id}"]`
  )
  const rowUnsupported = assistant.locator(
    `[data-trace-id="${rUnsupported.trace_id}"]`
  )
  await expect(row15).toHaveAttribute("data-display-result", "verified_answer")
  await expect(row15).toContainText(
    uiText("en-US", "assistantTraces.displayBadge.verified_answer")
  )
  await expect(row15).toContainText(
    uiText("en-US", "assistantTraces.verdict.insufficient")
  )
  await expect(rowZero).toHaveAttribute(
    "data-display-result",
    "verified_answer"
  )
  await expect(rowWithheld).toHaveAttribute(
    "data-display-result",
    "verified_withheld"
  )
  await expect(rowWithheld).toContainText(
    uiText("en-US", "assistantTraces.displayBadge.verified_withheld")
  )
  await expect(rowUnsupported).toHaveAttribute(
    "data-display-result",
    "insufficient"
  )

  // Separate outcome and model-verdict filters.
  await assistant
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(rows).toHaveCount(4)
  await assistant.getByTestId("assistant-trace-state").selectOption("answered")
  await expect(rows).toHaveCount(2)
  await expect(row15).toBeVisible()
  await expect(rowZero).toBeVisible()
  await assistant
    .getByTestId("assistant-trace-state")
    .selectOption("insufficient")
  await expect(rows).toHaveCount(2)
  await expect(rowWithheld).toBeVisible()
  await expect(rowUnsupported).toBeVisible()
  await assistant.getByTestId("assistant-trace-state").selectOption("")
  await assistant.getByTestId("assistant-trace-verdict").selectOption("")
  await expect(rows).toHaveCount(4)

  // Inspector displays all three signals distinctly for all four turns.
  const detail = assistant.getByTestId("assistant-trace-detail")
  await row15.click()
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.modelCitations")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.verified_answer")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.verdict.insufficient")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.verdictValue.insufficient")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.summaryState.available")
  )
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()

  await rowZero.click()
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.verified_answer")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.verdict.insufficient")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.summaryState.available")
  )
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()

  await rowWithheld.click()
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.verified_withheld")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.verdict.insufficient")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.summaryState.withheld")
  )
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()

  await rowUnsupported.click()
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.insufficient")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.verdictValue.insufficient")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.summaryState.none")
  )
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()

  // Mobile 390px width stays free of horizontal overflow.
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(rows).toHaveCount(4)
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth)
  ).toBeLessThanOrEqual(390)
  expect(fixture.unexpected).toEqual([])
})

test("unconfirmed server-only, pending browser-first, conflicting, legacy, failed and stopped traces stay distinct without guessing", async ({
  page,
}) => {
  await prepare(page)
  const fixture = await mcpPage(page, {
    traceDetail: true,
    navigate: false,
    spacePermissions: ["telemetry.trace.read"],
  })
  const now = new Date().toISOString()
  const base: Omit<
    AssistantTrace,
    | "trace_id"
    | "state"
    | "server_state"
    | "server_summary"
    | "display_result"
    | "verified_answer"
    | "spans"
  > = {
    session_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    turn: 1,
    created_at: now,
    mode: "model",
    scope: "spans",
    topic: "tokens",
    total_rows: 5,
    sample_rows: 5,
    citation_count: 0,
    elapsed_ms: 25,
    attached: false,
    version: "ava-v1-12345678",
    source: "signoz",
  }
  const serverOnlySpan: AssistantSpan = {
    span_id: "0000000000000001",
    parent_span_id: null,
    name: "assistant.turn",
    origin: "server",
    offset_ms: 0,
    duration_ms: 25,
    state: "ok",
  }
  const browserSpan: AssistantSpan = {
    ...serverOnlySpan,
    origin: "browser",
  }
  const seeded: AssistantTrace[] = [
    {
      ...base,
      trace_id: "11111111111111111111111111111111",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: "available",
      display_result: null,
      verified_answer: false,
      spans: [serverOnlySpan],
    },
    {
      ...base,
      trace_id: "22222222222222222222222222222222",
      state: "insufficient",
      server_state: null,
      server_summary: null,
      display_result: "verified_answer",
      verified_answer: false,
      spans: [browserSpan],
    },
    {
      ...base,
      trace_id: "33333333333333333333333333333333",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: "none",
      display_result: "verified_answer",
      verified_answer: false,
      spans: [browserSpan],
    },
    {
      ...base,
      trace_id: "44444444444444444444444444444444",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: null,
      display_result: null,
      verified_answer: false,
      spans: [browserSpan],
    },
    {
      ...base,
      trace_id: "55555555555555555555555555555555",
      state: "failed",
      server_state: "failed",
      server_summary: null,
      display_result: "failed",
      verified_answer: false,
      spans: [{ ...browserSpan, state: "failed" }],
    },
    {
      ...base,
      trace_id: "66666666666666666666666666666666",
      state: "stopped",
      server_state: "insufficient",
      server_summary: "available",
      display_result: "stopped",
      verified_answer: false,
      spans: [{ ...browserSpan, state: "stopped" }],
    },
    {
      ...base,
      trace_id: "77777777777777777777777777777777",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: "unavailable",
      display_result: "verified_unavailable",
      verified_answer: false,
      spans: [browserSpan],
    },
    {
      ...base,
      trace_id: "88888888888888888888888888888888",
      mode: "local",
      state: "answered",
      server_state: null,
      spans: [browserSpan],
    },
    {
      ...base,
      trace_id: "99999999999999999999999999999999",
      state: "failed",
      server_state: "failed",
      server_summary: null,
      display_result: null,
      verified_answer: false,
      spans: [{ ...serverOnlySpan, state: "failed" }],
    },
    {
      ...base,
      trace_id: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      state: "failed",
      server_state: "failed",
      server_summary: null,
      display_result: null,
      verified_answer: false,
      spans: [
        { ...browserSpan, state: "failed" },
        { ...serverOnlySpan, span_id: "0000000000000002", state: "failed" },
      ],
    },
    {
      ...base,
      trace_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      state: "stopped",
      server_state: null,
      server_summary: null,
      display_result: "stopped",
      verified_answer: false,
      spans: [
        { ...browserSpan, state: "stopped" },
        {
          span_id: "0000000000000002",
          parent_span_id: "0000000000000001",
          name: "ava.analyze",
          origin: "browser",
          offset_ms: 0,
          duration_ms: 12,
          state: "stopped",
        },
      ],
    },
  ]
  await projectApi(page, { initialRecords: seeded })
  await page.goto(businessUrl)
  await openHistory(page)
  const assistant = page.getByTestId("trace-assistant")
  await assistant.getByTestId("assistant-history-traces").click()

  const rows = assistant.getByTestId("assistant-trace-row")
  await expect(rows).toHaveCount(11)
  // None of these rows may be promoted or labeled as a verified answer.
  await expect(assistant).not.toContainText(
    uiText("en-US", "assistantTraces.displayBadge.verified_answer")
  )

  // Verified unavailable row exposes both its display badge and model verdict cue.
  const rowUnavailable = assistant.locator(
    '[data-trace-id="77777777777777777777777777777777"]'
  )
  await expect(rowUnavailable).toContainText(
    uiText("en-US", "assistantTraces.displayBadge.verified_unavailable")
  )
  await expect(rowUnavailable).toContainText(
    uiText("en-US", "assistantTraces.verdict.insufficient")
  )

  // Server-only failure keeps Failed badge while flagging unconfirmed display.
  const rowServerFailure = assistant.locator(
    '[data-trace-id="99999999999999999999999999999999"]'
  )
  await expect(rowServerFailure).toHaveAttribute(
    "data-display-result",
    "browser_unconfirmed"
  )
  await expect(rowServerFailure).toContainText(
    uiText("en-US", "traceAssistant.journal.failed")
  )
  await expect(rowServerFailure).toContainText(
    uiText("en-US", "assistantTraces.displayCue.browser_unconfirmed")
  )

  const detail = assistant.getByTestId("assistant-trace-detail")
  const checks: Array<[string, string]> = [
    [
      "11111111111111111111111111111111",
      "assistantTraces.displayDetail.browser_unconfirmed",
    ],
    [
      "22222222222222222222222222222222",
      "assistantTraces.displayDetail.pending_corroboration",
    ],
    [
      "33333333333333333333333333333333",
      "assistantTraces.displayDetail.unverified_conflict",
    ],
    [
      "44444444444444444444444444444444",
      "assistantTraces.displayDetail.legacy_unrecorded",
    ],
    [
      "55555555555555555555555555555555",
      "assistantTraces.displayDetail.failed",
    ],
    [
      "66666666666666666666666666666666",
      "assistantTraces.displayDetail.stopped",
    ],
    [
      "77777777777777777777777777777777",
      "assistantTraces.displayDetail.verified_unavailable",
    ],
    [
      "99999999999999999999999999999999",
      "assistantTraces.displayDetail.browser_unconfirmed",
    ],
    [
      "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "assistantTraces.displayDetail.legacy_unrecorded",
    ],
  ]
  for (const [id, detailKey] of checks) {
    await assistant.locator(`[data-trace-id="${id}"]`).click()
    await expect(detail).toContainText(uiText("en-US", detailKey))
    if (id === "99999999999999999999999999999999") {
      // Server-only failure preserves failed outcome and model verdict while showing unconfirmed display.
      await expect(detail).toContainText(
        uiText("en-US", "traceAssistant.journal.failed")
      )
      await expect(detail).toContainText(
        uiText("en-US", "assistantTraces.verdictValue.failed")
      )
      await expect(
        detail.getByTestId("assistant-trace-unconfirmed")
      ).toBeVisible()
    }
    await detail
      .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
      .click()
  }

  // Early stop before model.request shows "Model not requested" instead of "Pending server verdict".
  await assistant
    .locator('[data-trace-id="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"]')
    .click()
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.stopped")
  )
  await expect(detail).toContainText(
    uiText("en-US", "assistantTraces.verdictNotRequested")
  )
  await expect(detail).not.toContainText(
    uiText("en-US", "assistantTraces.verdictPending")
  )
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()

  // Local trace omitting new optional fields must not render model-only facts.
  await assistant
    .locator('[data-trace-id="88888888888888888888888888888888"]')
    .click()
  await expect(detail).not.toContainText(
    uiText("en-US", "assistantTraces.modelVerdict")
  )
  await expect(detail).not.toContainText(
    uiText("en-US", "assistantTraces.serverSummary")
  )
  await detail
    .getByRole("button", { name: uiText("en-US", "assistantTraces.back") })
    .click()
  expect(fixture.unexpected).toEqual([])
})

test("a hidden model reply stays unconfirmed if left unviewed, and confirms once when returned to visible chat", async ({
  page,
}) => {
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
  const { reports, recordServerTurn } = await projectApi(page)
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

  let releaseAsk: (() => void) | undefined
  let askHold: Promise<void> = Promise.resolve()
  let latestModelTraceId = ""
  await page.route("**/spaces/space-a/trace-assistant/ask", async (route) => {
    const req = route.request()
    const payload = req.postDataJSON() as {
      total_rows: number
      rows: Array<{ ref: number; call_type?: string; tokens: number | null }>
      summary: { tokens_count: number }
    }
    const traceId = req.headers()["x-ava-trace-id"]
    const sessionId = req.headers()["x-ava-session-id"]
    const turn = Number(req.headers()["x-ava-turn"] || "2")
    latestModelTraceId = traceId
    const modelRows = payload.rows.filter((r) => r.call_type === "model")
    const reportedModels = modelRows.filter((r) => r.tokens !== null)
    const unknownTypes = payload.rows.filter(
      (r) => !r.call_type || r.call_type === "unknown"
    ).length
    // Server records its side of the turn once Django produces the token summary.
    recordServerTurn({
      trace_id: traceId,
      session_id: sessionId,
      turn,
      created_at: new Date().toISOString(),
      mode: "model",
      scope: "spans",
      topic: "tokens",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: "available",
      display_result: null,
      verified_answer: false,
      total_rows: payload.total_rows,
      sample_rows: payload.rows.length,
      citation_count: 0,
      elapsed_ms: 40,
      attached: false,
      version: "ava-v1",
      source: "signoz",
      spans: [
        {
          span_id: "0000000000000001",
          parent_span_id: null,
          name: "assistant.turn",
          origin: "server",
          offset_ms: 0,
          duration_ms: 40,
          state: "ok",
        },
        {
          span_id: "0000000000000005",
          parent_span_id: "0000000000000001",
          name: "model.trial",
          origin: "server",
          offset_ms: 0,
          duration_ms: 35,
          state: "ok",
        },
        {
          span_id: "0000000000000006",
          parent_span_id: "0000000000000001",
          name: "answer.validate",
          origin: "server",
          offset_ms: 35,
          duration_ms: 5,
          state: "ok",
        },
      ],
    })
    await askHold
    return route.fulfill({
      json: {
        code: 0,
        data: {
          supported: false,
          answer: "Cannot confirm total tokens.",
          token_summary: {
            scope: "loaded",
            total_rows: payload.total_rows,
            measured_rows: payload.summary.tokens_count,
            model_calls: modelRows.length,
            reported_model_calls: reportedModels.length,
            missing_model_calls: modelRows.length - reportedModels.length,
            unknown_call_types: unknownTypes,
            reported_model_tokens: 15,
            subtotal_status: "available",
          },
        },
      },
    })
  })

  async function askBehindInspector() {
    await page.goto(businessUrl)
    const drawer = page.getByTestId("native-trace-detail")
    await drawer.getByTestId("trace-assistant-open").click()
    const assistant = drawer.getByTestId("trace-assistant")
    await assistant.getByTestId("ask-errors").click()
    await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(1)

    const connection = assistant.getByTestId("trace-assistant-model")
    await connection.selectOption(model.uuid)
    askHold = new Promise<void>((resolve) => {
      releaseAsk = resolve
    })
    const composer = assistant.locator("textarea")
    await composer.fill("How many tokens were recorded in total?")
    await composer.press("Enter")
    await expect.poll(() => latestModelTraceId).not.toBe("")

    // Open the first turn's execution inspector so the chat pane is hidden when the reply arrives.
    await assistant.getByTestId("assistant-view-trace").first().click()
    await expect(assistant.getByTestId("assistant-trace-detail")).toBeVisible()
    const reportsBeforeRelease = reports.length
    releaseAsk?.()

    // Wait for the request to complete behind the inspector; QuestionHistory records the run
    // once the response arrives (history button becomes enabled again).
    await expect(assistant.getByTestId("question-history-open")).toBeEnabled()
    // Browser must NOT have confirmed display while chat is hidden.
    expect(reports).toHaveLength(reportsBeforeRelease)
    return { assistant, modelTraceId: latestModelTraceId }
  }

  // Path 1: Reload directly from the inspector without viewing the reply -> counts 0.
  const firstRun = await askBehindInspector()
  await page.reload()
  await openHistory(page)
  const assistantAfterReload = page.getByTestId("trace-assistant")
  await assistantAfterReload.getByTestId("assistant-history-traces").click()
  await assistantAfterReload
    .getByTestId("assistant-trace-state")
    .selectOption("answered")
  await assistantAfterReload
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(
    assistantAfterReload.getByTestId("assistant-trace-row")
  ).toHaveCount(0)
  await assistantAfterReload
    .getByTestId("assistant-trace-state")
    .selectOption("")
  const unviewedRow = assistantAfterReload.locator(
    `[data-trace-id="${firstRun.modelTraceId}"]`
  )
  await expect(unviewedRow).toHaveAttribute(
    "data-display-result",
    "browser_unconfirmed"
  )

  // Path 2: Return to visible chat -> confirms display once, even across repeated switches.
  latestModelTraceId = ""
  const secondRun = await askBehindInspector()
  const { assistant } = secondRun
  const countForSecond = () =>
    reports.filter((r) => r.trace_id === secondRun.modelTraceId).length
  expect(countForSecond()).toBe(0)

  // Close the inspector and return to visible chat.
  await assistant.getByTestId("question-history-open").click()
  await expect(assistant.getByTestId("recorded-tokens")).toContainText(
    "15 tokens"
  )
  await expect.poll(countForSecond).toBe(1)
  expect(
    reports.find((r) => r.trace_id === secondRun.modelTraceId)
  ).toMatchObject({
    mode: "model",
    state: "insufficient",
    display_result: "verified_answer",
  })

  // Repeatedly toggling away and back to visible chat must never duplicate display confirmation.
  await assistant.getByTestId("question-history-open").click()
  await expect(assistant.getByTestId("question-run")).toHaveCount(2)
  await assistant.getByTestId("question-history-open").click()
  await expect(assistant.getByTestId("recorded-tokens")).toBeVisible()
  await assistant.getByTestId("question-history-open").click()
  await assistant.getByTestId("assistant-history-traces").click()
  expect(countForSecond()).toBe(1)

  // Execution traces filter shows exactly 1 verified answer with original negative verdict.
  await assistant.getByTestId("assistant-trace-state").selectOption("answered")
  await assistant
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(assistant.getByTestId("assistant-trace-row")).toHaveCount(1)
  await expect(
    assistant.locator(`[data-trace-id="${secondRun.modelTraceId}"]`)
  ).toHaveAttribute("data-display-result", "verified_answer")
  await expect(assistant.getByTestId("assistant-trace-counts")).toContainText(
    "Verified despite negative verdict: 1"
  )
  expect(fixture.unexpected).toEqual([])
})

test("an offscreen reply below the chat fold stays unconfirmed until scrolled into view, and confirms once across repeated scrolling", async ({
  page,
}) => {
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
  const { reports, recordServerTurn } = await projectApi(page)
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

  let releaseAsk: (() => void) | undefined
  let askHold: Promise<void> = Promise.resolve()
  let latestModelTraceId = ""
  await page.route("**/spaces/space-a/trace-assistant/ask", async (route) => {
    const req = route.request()
    const payload = req.postDataJSON() as {
      total_rows: number
      rows: Array<{ ref: number; call_type?: string; tokens: number | null }>
      summary: { tokens_count: number }
    }
    const traceId = req.headers()["x-ava-trace-id"]
    const sessionId = req.headers()["x-ava-session-id"]
    const turn = Number(req.headers()["x-ava-turn"] || "4")
    latestModelTraceId = traceId
    const modelRows = payload.rows.filter((r) => r.call_type === "model")
    const reportedModels = modelRows.filter((r) => r.tokens !== null)
    const unknownTypes = payload.rows.filter(
      (r) => !r.call_type || r.call_type === "unknown"
    ).length
    recordServerTurn({
      trace_id: traceId,
      session_id: sessionId,
      turn,
      created_at: new Date().toISOString(),
      mode: "model",
      scope: "spans",
      topic: "tokens",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: "available",
      display_result: null,
      verified_answer: false,
      total_rows: payload.total_rows,
      sample_rows: payload.rows.length,
      citation_count: 0,
      elapsed_ms: 40,
      attached: false,
      version: "ava-v1",
      source: "signoz",
      spans: [
        {
          span_id: "0000000000000001",
          parent_span_id: null,
          name: "assistant.turn",
          origin: "server",
          offset_ms: 0,
          duration_ms: 40,
          state: "ok",
        },
      ],
    })
    await askHold
    return route.fulfill({
      json: {
        code: 0,
        data: {
          supported: false,
          answer: "Cannot confirm total tokens.",
          token_summary: {
            scope: "loaded",
            total_rows: payload.total_rows,
            measured_rows: payload.summary.tokens_count,
            model_calls: modelRows.length,
            reported_model_calls: reportedModels.length,
            missing_model_calls: modelRows.length - reportedModels.length,
            unknown_call_types: unknownTypes,
            reported_model_tokens: 15,
            subtotal_status: "available",
          },
        },
      },
    })
  })

  async function returnAtTopWithOffscreenReply() {
    latestModelTraceId = ""
    await page.goto(businessUrl)
    const drawer = page.getByTestId("native-trace-detail")
    await drawer.getByTestId("trace-assistant-open").click()
    const assistant = drawer.getByTestId("trace-assistant")
    const composer = assistant.locator("textarea")

    // Build a long chat with 4 local turns so turn 5 sits below the visible scroll area.
    await assistant.getByTestId("ask-errors").click()
    await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(1)
    for (let i = 2; i <= 4; i++) {
      await composer.fill("What failed?")
      await composer.press("Enter")
      await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(i)
    }

    const connection = assistant.getByTestId("trace-assistant-model")
    await connection.selectOption(model.uuid)
    askHold = new Promise<void>((resolve) => {
      releaseAsk = resolve
    })
    await composer.fill("How many tokens were recorded in total?")
    await composer.press("Enter")
    await expect.poll(() => latestModelTraceId).not.toBe("")

    // Scroll back to the top and open the first turn's execution inspector while pending.
    const scroller = assistant.locator('[role="log"]').locator("../..")
    await scroller.evaluate((el) => {
      el.scrollTop = 0
    })
    await assistant.getByTestId("assistant-view-trace").first().click()
    await expect(assistant.getByTestId("assistant-trace-detail")).toBeVisible()
    releaseAsk?.()
    await expect(assistant.getByTestId("question-history-open")).toBeEnabled()

    // Return to chat while staying at the top: the 15-token reply is below the fold.
    await assistant.getByTestId("question-history-open").click()
    const subtotal = assistant.getByTestId("recorded-tokens")
    await expect(subtotal).toBeAttached()
    const geometry = await subtotal.evaluate((el) => {
      const pane = el.closest('[role="log"]')?.parentElement?.parentElement
      const rect = el.getBoundingClientRect()
      const paneRect = pane?.getBoundingClientRect()
      return {
        replyTop: rect.top,
        paneBottom: paneRect?.bottom ?? 0,
      }
    })
    expect(geometry.replyTop).toBeGreaterThanOrEqual(geometry.paneBottom)
    return { assistant, scroller, subtotal, modelTraceId: latestModelTraceId }
  }

  // Path 1: Returning to chat at top without scrolling leaves count at 0 across reload.
  const unviewed = await returnAtTopWithOffscreenReply()
  const countUnviewed = () =>
    reports.filter((r) => r.trace_id === unviewed.modelTraceId).length
  await page.waitForTimeout(150)
  expect(countUnviewed()).toBe(0)

  await page.reload()
  await openHistory(page)
  const afterReload = page.getByTestId("trace-assistant")
  await afterReload.getByTestId("assistant-history-traces").click()
  await afterReload
    .getByTestId("assistant-trace-state")
    .selectOption("answered")
  await afterReload
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(afterReload.getByTestId("assistant-trace-row")).toHaveCount(0)
  await afterReload.getByTestId("assistant-trace-state").selectOption("")
  await expect(
    afterReload.locator(`[data-trace-id="${unviewed.modelTraceId}"]`)
  ).toHaveAttribute("data-display-result", "browser_unconfirmed")

  // Path 2: Still 0 before scrolling, 1 once scrolled into view, and still 1 after repeated scrolling.
  const viewed = await returnAtTopWithOffscreenReply()
  const countViewed = () =>
    reports.filter((r) => r.trace_id === viewed.modelTraceId).length
  await page.waitForTimeout(150)
  expect(countViewed()).toBe(0)

  await viewed.subtotal.scrollIntoViewIfNeeded()
  await expect.poll(countViewed).toBe(1)
  expect(reports.find((r) => r.trace_id === viewed.modelTraceId)).toMatchObject(
    {
      mode: "model",
      state: "insufficient",
      display_result: "verified_answer",
    }
  )

  // Repeatedly scrolling away and back must keep confirmation count at 1.
  for (let i = 0; i < 2; i++) {
    await viewed.scroller.evaluate((el) => {
      el.scrollTop = 0
    })
    await page.waitForTimeout(50)
    await viewed.subtotal.scrollIntoViewIfNeeded()
    await page.waitForTimeout(50)
  }
  expect(countViewed()).toBe(1)

  await viewed.assistant.getByTestId("question-history-open").click()
  await viewed.assistant.getByTestId("assistant-history-traces").click()
  await viewed.assistant
    .getByTestId("assistant-trace-state")
    .selectOption("answered")
  await viewed.assistant
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(viewed.assistant.getByTestId("assistant-trace-row")).toHaveCount(
    1
  )
  await expect(
    viewed.assistant.locator(`[data-trace-id="${viewed.modelTraceId}"]`)
  ).toHaveAttribute("data-display-result", "verified_answer")
  await expect(
    viewed.assistant.getByTestId("assistant-trace-counts")
  ).toContainText("Verified despite negative verdict: 1")
  expect(fixture.unexpected).toEqual([])
})

test("an exposed card padding edge does not confirm an unseen subtotal until the value enters view", async ({
  page,
}) => {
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
  const { reports, recordServerTurn } = await projectApi(page)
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

  let releaseAsk: (() => void) | undefined
  let askHold: Promise<void> = Promise.resolve()
  let latestModelTraceId = ""
  await page.route("**/spaces/space-a/trace-assistant/ask", async (route) => {
    const req = route.request()
    const payload = req.postDataJSON() as {
      total_rows: number
      rows: Array<{ ref: number; call_type?: string; tokens: number | null }>
      summary: { tokens_count: number }
    }
    const traceId = req.headers()["x-ava-trace-id"]
    const sessionId = req.headers()["x-ava-session-id"]
    const turn = Number(req.headers()["x-ava-turn"] || "6")
    latestModelTraceId = traceId
    const modelRows = payload.rows.filter((r) => r.call_type === "model")
    const reportedModels = modelRows.filter((r) => r.tokens !== null)
    const unknownTypes = payload.rows.filter(
      (r) => !r.call_type || r.call_type === "unknown"
    ).length
    recordServerTurn({
      trace_id: traceId,
      session_id: sessionId,
      turn,
      created_at: new Date().toISOString(),
      mode: "model",
      scope: "spans",
      topic: "tokens",
      state: "insufficient",
      server_state: "insufficient",
      server_summary: "available",
      display_result: null,
      verified_answer: false,
      total_rows: payload.total_rows,
      sample_rows: payload.rows.length,
      citation_count: 0,
      elapsed_ms: 40,
      attached: false,
      version: "ava-v1",
      source: "signoz",
      spans: [
        {
          span_id: "0000000000000001",
          parent_span_id: null,
          name: "assistant.turn",
          origin: "server",
          offset_ms: 0,
          duration_ms: 40,
          state: "ok",
        },
      ],
    })
    await askHold
    return route.fulfill({
      json: {
        code: 0,
        data: {
          supported: false,
          answer: "Cannot confirm actual consumption.",
          token_summary: {
            scope: "loaded",
            total_rows: payload.total_rows,
            measured_rows: payload.summary.tokens_count,
            model_calls: modelRows.length,
            reported_model_calls: reportedModels.length,
            missing_model_calls: modelRows.length - reportedModels.length,
            unknown_call_types: unknownTypes,
            reported_model_tokens: 15,
            subtotal_status: "available",
          },
        },
      },
    })
  })

  async function returnWithOnlyCardEdgeExposed() {
    latestModelTraceId = ""
    await page.goto(businessUrl)
    const drawer = page.getByTestId("native-trace-detail")
    await drawer.getByTestId("trace-assistant-open").click()
    const assistant = drawer.getByTestId("trace-assistant")
    const composer = assistant.locator("textarea")

    await assistant.getByTestId("ask-errors").click()
    await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(1)
    for (let i = 2; i <= 5; i++) {
      await composer.fill("What failed?")
      await composer.press("Enter")
      await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(i)
    }

    const connection = assistant.getByTestId("trace-assistant-model")
    await connection.selectOption(model.uuid)
    askHold = new Promise<void>((resolve) => {
      releaseAsk = resolve
    })
    await composer.fill("How many tokens did this trace actually consume?")
    await composer.press("Enter")
    await expect.poll(() => latestModelTraceId).not.toBe("")

    // Open the most recent (5th) turn's execution details while the model request is pending.
    await assistant.getByTestId("assistant-view-trace").last().click()
    await expect(assistant.getByTestId("assistant-trace-detail")).toBeVisible()
    releaseAsk?.()
    await expect(assistant.getByTestId("question-history-open")).toBeEnabled()

    // Return to chat. Position scroll so only ~5px of the card's top border/padding is exposed
    // above the scroll pane bottom while the actual "15 tokens" text Range stays completely clipped.
    await assistant.getByTestId("question-history-open").click()
    const subtotal = assistant.getByTestId("recorded-tokens")
    await expect(subtotal).toBeAttached()
    const scroller = assistant.locator('[role="log"]').locator("../..")
    const edgeGeometry = await subtotal.evaluate((card) => {
      const pane = card.closest('[role="log"]')?.parentElement?.parentElement
      if (!pane) throw new Error("missing chat scroll pane")
      const paneRect = pane.getBoundingClientRect()
      const cardRect = card.getBoundingClientRect()
      // Adjust scrollTop only if needed so exactly ~5px of the card top padding peeks above paneBottom.
      const desiredCardTop = paneRect.bottom - 5
      if (
        cardRect.top >= paneRect.bottom ||
        cardRect.top < paneRect.bottom - 8
      ) {
        pane.scrollTop += cardRect.top - desiredCardTop
      }
      const nextCardRect = card.getBoundingClientRect()
      const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT)
      let valueTop = Infinity
      let node: Node | null = walker.nextNode()
      while (node) {
        const text = node.textContent ?? ""
        const idx = text.indexOf("15 tokens")
        if (idx !== -1) {
          const range = document.createRange()
          range.setStart(node, idx)
          range.setEnd(node, idx + "15 tokens".length)
          valueTop = range.getBoundingClientRect().top
          break
        }
        node = walker.nextNode()
      }
      return {
        paneBottom: paneRect.bottom,
        cardTop: nextCardRect.top,
        valueTop,
      }
    })
    // Card edge peeks into view, while the actual "15 tokens" value stays strictly below paneBottom.
    expect(edgeGeometry.cardTop).toBeLessThan(edgeGeometry.paneBottom)
    expect(edgeGeometry.valueTop).toBeGreaterThanOrEqual(
      edgeGeometry.paneBottom
    )
    return { assistant, scroller, subtotal, modelTraceId: latestModelTraceId }
  }

  // Path 1: Only the card edge shows -> 0 confirmations before scrolling and after reload.
  const edgeOnly = await returnWithOnlyCardEdgeExposed()
  const countEdgeOnly = () =>
    reports.filter((r) => r.trace_id === edgeOnly.modelTraceId).length
  await page.waitForTimeout(150)
  expect(countEdgeOnly()).toBe(0)

  await page.reload()
  await openHistory(page)
  const afterReload = page.getByTestId("trace-assistant")
  await afterReload.getByTestId("assistant-history-traces").click()
  await afterReload
    .getByTestId("assistant-trace-state")
    .selectOption("answered")
  await afterReload
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(afterReload.getByTestId("assistant-trace-row")).toHaveCount(0)
  await afterReload.getByTestId("assistant-trace-state").selectOption("")
  await expect(
    afterReload.locator(`[data-trace-id="${edgeOnly.modelTraceId}"]`)
  ).toHaveAttribute("data-display-result", "browser_unconfirmed")

  // Path 2: 0 while only card edge shows -> 1 once "15 tokens" scrolls into view -> still 1 after repeated scrolling.
  const scrolled = await returnWithOnlyCardEdgeExposed()
  const countScrolled = () =>
    reports.filter((r) => r.trace_id === scrolled.modelTraceId).length
  await page.waitForTimeout(150)
  expect(countScrolled()).toBe(0)

  await scrolled.subtotal.scrollIntoViewIfNeeded()
  await expect.poll(countScrolled).toBe(1)

  // Scroll back above the card and down to the subtotal repeatedly -> count stays 1.
  for (let i = 0; i < 2; i++) {
    await scrolled.scroller.evaluate((el) => {
      el.scrollTop = 0
    })
    await page.waitForTimeout(50)
    await scrolled.subtotal.scrollIntoViewIfNeeded()
    await page.waitForTimeout(50)
  }
  expect(countScrolled()).toBe(1)

  await scrolled.assistant.getByTestId("question-history-open").click()
  await scrolled.assistant.getByTestId("assistant-history-traces").click()
  await scrolled.assistant
    .getByTestId("assistant-trace-state")
    .selectOption("answered")
  await scrolled.assistant
    .getByTestId("assistant-trace-verdict")
    .selectOption("insufficient")
  await expect(
    scrolled.assistant.getByTestId("assistant-trace-row")
  ).toHaveCount(1)
  await expect(
    scrolled.assistant.getByTestId("assistant-trace-counts")
  ).toContainText("Verified despite negative verdict: 1")
  expect(fixture.unexpected).toEqual([])
})

test("a wrapped numeric subtotal on a narrow screen stays unconfirmed while only the label is visible, and confirms once when the digits enter view", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 960 })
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
  // Use the five-span trace with a single model call reporting 123456 tokens so the
  // English subtotal wraps onto two visual lines at 320px width.
  await page.route(
    /\/api\/v1\/spaces\/space-a\/signoz\/trace\/labs-trace\/detail(?:\?|$)/,
    (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            ...trace,
            spans: trace.spans.map((span) =>
              span.span_id === "model"
                ? {
                    ...span,
                    attributes: {
                      ...span.attributes,
                      "gen_ai.usage.input_tokens": 100000,
                      "gen_ai.usage.output_tokens": 23456,
                      "gen_ai.usage.total_tokens": 123456,
                    },
                  }
                : span
            ),
          },
        },
      })
  )

  const { reports, recordServerTurn } = await projectApi(page)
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

  let releaseAsk: (() => void) | undefined
  let askHold: Promise<void> = Promise.resolve()
  let latestModelTraceId = ""
  await page.route("**/spaces/space-a/trace-assistant/ask", async (route) => {
    const req = route.request()
    const payload = req.postDataJSON() as {
      total_rows: number
      rows: Array<{ ref: number; call_type?: string; tokens: number | null }>
      summary: { tokens_count: number }
    }
    const traceId = req.headers()["x-ava-trace-id"]
    const sessionId = req.headers()["x-ava-session-id"]
    const turn = Number(req.headers()["x-ava-turn"] || "6")
    latestModelTraceId = traceId
    const modelRows = payload.rows.filter((r) => r.call_type === "model")
    const reportedModels = modelRows.filter((r) => r.tokens !== null)
    const unknownTypes = payload.rows.filter(
      (r) => !r.call_type || r.call_type === "unknown"
    ).length
    recordServerTurn({
      trace_id: traceId,
      session_id: sessionId,
      turn,
      created_at: new Date().toISOString(),
      mode: "model",
      scope: "spans",
      topic: "tokens",
      state: "answered",
      server_state: "answered",
      server_summary: "available",
      display_result: null,
      verified_answer: false,
      total_rows: payload.total_rows,
      sample_rows: payload.rows.length,
      citation_count: 1,
      elapsed_ms: 40,
      attached: false,
      version: "ava-v1",
      source: "signoz",
      spans: [
        {
          span_id: "0000000000000001",
          parent_span_id: null,
          name: "assistant.turn",
          origin: "server",
          offset_ms: 0,
          duration_ms: 40,
          state: "ok",
        },
      ],
    })
    await askHold
    return route.fulfill({
      json: {
        code: 0,
        data: {
          supported: true,
          answer: "Model call [3] reported 123456 tokens.",
          token_summary: {
            scope: "loaded",
            total_rows: payload.total_rows,
            measured_rows: payload.summary.tokens_count,
            model_calls: modelRows.length,
            reported_model_calls: reportedModels.length,
            missing_model_calls: modelRows.length - reportedModels.length,
            unknown_call_types: unknownTypes,
            reported_model_tokens: 123456,
            subtotal_status: "available",
          },
        },
      },
    })
  })

  async function returnWithOnlyLabelVisible() {
    latestModelTraceId = ""
    await page.goto(businessUrl)
    const drawer = page.getByTestId("native-trace-detail")
    await drawer.getByTestId("trace-assistant-open").click()
    const assistant = drawer.getByTestId("trace-assistant")
    const composer = assistant.locator("textarea")

    await assistant.getByTestId("ask-errors").click()
    await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(1)
    for (let i = 2; i <= 5; i++) {
      await composer.fill("Which ones reported errors?")
      await composer.press("Enter")
      await expect(assistant.getByTestId("assistant-view-trace")).toHaveCount(i)
    }

    const connection = assistant.getByTestId("trace-assistant-model")
    await connection.selectOption(model.uuid)
    askHold = new Promise<void>((resolve) => {
      releaseAsk = resolve
    })
    await composer.fill("How many tokens did this trace actually consume?")
    await composer.press("Enter")
    await expect.poll(() => latestModelTraceId).not.toBe("")

    // Open the fifth local turn's execution details while pending, then wait for reply.
    await assistant.getByTestId("assistant-view-trace").last().click()
    await expect(assistant.getByTestId("assistant-trace-detail")).toBeVisible()
    releaseAsk?.()
    await expect(assistant.getByTestId("question-history-open")).toBeEnabled()

    // Return to chat and position scroll so only "Recorded model subtotal ·" is visible
    // above the composer while all six digits ("123456") remain strictly below the fold.
    await assistant.getByTestId("question-history-open").click()
    const subtotal = assistant.getByTestId("recorded-tokens")
    const valueEl = assistant.getByTestId("recorded-tokens-value")
    await expect(subtotal).toBeAttached()
    await expect(valueEl).toBeAttached()
    const scroller = assistant.locator('[role="log"]').locator("../..")
    const geometry = await subtotal.evaluate((card) => {
      const pane = card.closest('[role="log"]')?.parentElement?.parentElement
      if (!pane) throw new Error("missing chat scroll pane")
      const findRange = (needle: string) => {
        const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT)
        let node: Node | null = walker.nextNode()
        while (node) {
          const text = node.textContent ?? ""
          const idx = text.indexOf(needle)
          if (idx !== -1) {
            const range = document.createRange()
            range.setStart(node, idx)
            range.setEnd(node, idx + needle.length)
            return range
          }
          node = walker.nextNode()
        }
        return null
      }
      const labelRange = findRange("Recorded model subtotal")
      const digitsRange = findRange("123456")
      const leadEl = card.firstElementChild
      if (!labelRange || !digitsRange || !leadEl) {
        return {
          labelFound: Boolean(labelRange),
          digitsFound: Boolean(digitsRange),
          wrapped: false,
          initialDigitsTop: 0,
          paneTop: 0,
          paneBottom: 0,
          labelTop: 0,
          labelBottom: 0,
          digitsTop: 0,
          leadVisibleRatio: 0,
        }
      }
      const paneRect = pane.getBoundingClientRect()
      const initialLabelRect = labelRange.getBoundingClientRect()
      const initialDigitsRect = digitsRange.getBoundingClientRect()
      const initialDigitsTop = initialDigitsRect.top
      const wrapped = initialDigitsRect.top >= initialLabelRect.bottom - 1
      if (wrapped) {
        const delta = Math.max(
          0,
          Math.floor(initialDigitsRect.top - paneRect.bottom - 0.01)
        )
        pane.scrollTop += delta
      }
      const nextPaneRect = pane.getBoundingClientRect()
      const nextLabelRect = labelRange.getBoundingClientRect()
      const nextDigitsRect = digitsRange.getBoundingClientRect()
      const nextLeadRect = leadEl.getBoundingClientRect()
      const leadVisibleHeight =
        Math.min(nextLeadRect.bottom, nextPaneRect.bottom) -
        Math.max(nextLeadRect.top, nextPaneRect.top)
      const leadVisibleRatio =
        nextLeadRect.height > 0 ? leadVisibleHeight / nextLeadRect.height : 0
      return {
        labelFound: true,
        digitsFound: true,
        wrapped,
        initialDigitsTop,
        paneTop: nextPaneRect.top,
        paneBottom: nextPaneRect.bottom,
        labelTop: nextLabelRect.top,
        labelBottom: nextLabelRect.bottom,
        digitsTop: nextDigitsRect.top,
        leadVisibleRatio,
      }
    })
    expect(geometry.labelFound).toBe(true)
    expect(geometry.digitsFound).toBe(true)
    expect(geometry.wrapped).toBe(true)
    expect(geometry.initialDigitsTop).toBeGreaterThanOrEqual(
      geometry.paneBottom
    )
    expect(geometry.labelTop).toBeGreaterThanOrEqual(geometry.paneTop)
    expect(geometry.labelBottom).toBeLessThanOrEqual(geometry.paneBottom)
    expect(geometry.digitsTop).toBeGreaterThanOrEqual(geometry.paneBottom)
    expect(geometry.digitsTop - geometry.paneBottom).toBeLessThan(1.5)
    expect(geometry.leadVisibleRatio).toBeGreaterThanOrEqual(0.5)
    return {
      assistant,
      scroller,
      subtotal,
      valueEl,
      modelTraceId: latestModelTraceId,
    }
  }

  // Path 1: Only the wrapped label shows -> 0 confirmations before and after reload;
  // model verdict stays supported while display stays unconfirmed.
  const labelOnly = await returnWithOnlyLabelVisible()
  const countLabelOnly = () =>
    reports.filter((r) => r.trace_id === labelOnly.modelTraceId).length
  await page.waitForTimeout(200)
  expect(countLabelOnly()).toBe(0)

  await page.reload()
  await openHistory(page)
  const afterReload = page.getByTestId("trace-assistant")
  await afterReload.getByTestId("assistant-history-traces").click()
  const unconfirmedRow = afterReload.locator(
    `[data-trace-id="${labelOnly.modelTraceId}"]`
  )
  await expect(unconfirmedRow).toHaveAttribute(
    "data-display-result",
    "browser_unconfirmed"
  )
  await unconfirmedRow.click()
  const unconfirmedDetail = afterReload.getByTestId("assistant-trace-detail")
  await expect(unconfirmedDetail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.browser_unconfirmed")
  )
  await expect(unconfirmedDetail).not.toContainText(
    uiText("en-US", "assistantTraces.displayDetail.verified_answer")
  )
  await expect(unconfirmedDetail).toContainText(
    uiText("en-US", "assistantTraces.verdictValue.answered")
  )
  expect(countLabelOnly()).toBe(0)

  // Path 2: 0 while only the label shows -> 1 once "123456" scrolls into view ->
  // still 1 after scrolling away and back repeatedly, and Verified answer persists across reload.
  const revealed = await returnWithOnlyLabelVisible()
  const countRevealed = () =>
    reports.filter((r) => r.trace_id === revealed.modelTraceId).length
  await page.waitForTimeout(200)
  expect(countRevealed()).toBe(0)

  await revealed.valueEl.scrollIntoViewIfNeeded()
  await expect.poll(countRevealed).toBe(1)
  expect(
    reports.find((r) => r.trace_id === revealed.modelTraceId)
  ).toMatchObject({
    mode: "model",
    state: "answered",
    display_result: "verified_answer",
  })

  for (let i = 0; i < 2; i++) {
    await revealed.scroller.evaluate((el) => {
      el.scrollTop = 0
    })
    await page.waitForTimeout(50)
    await revealed.valueEl.scrollIntoViewIfNeeded()
    await page.waitForTimeout(50)
  }
  expect(countRevealed()).toBe(1)

  await page.reload()
  await openHistory(page)
  const verifiedAfterReload = page.getByTestId("trace-assistant")
  await verifiedAfterReload.getByTestId("assistant-history-traces").click()
  const verifiedRow = verifiedAfterReload.locator(
    `[data-trace-id="${revealed.modelTraceId}"]`
  )
  await expect(verifiedRow).toHaveAttribute(
    "data-display-result",
    "verified_answer"
  )
  await verifiedRow.click()
  const verifiedDetail = verifiedAfterReload.getByTestId(
    "assistant-trace-detail"
  )
  await expect(verifiedDetail).toContainText(
    uiText("en-US", "assistantTraces.displayDetail.verified_answer")
  )
  await expect(verifiedDetail).toContainText(
    uiText("en-US", "assistantTraces.verdictValue.answered")
  )
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth)
  ).toBeLessThanOrEqual(320)
  expect(fixture.unexpected).toEqual([])
})
