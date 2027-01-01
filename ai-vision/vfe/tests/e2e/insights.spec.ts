import { readdirSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { expect, test, type Page } from "@playwright/test"
import type {
  AnalysisRun,
  Config,
  Investigation,
  Report,
  Trace,
} from "../../src/features/insights/api"
import { analysisRun } from "./insightRuns.fixtures"
import {
  guideAgent,
  guideFixture,
  guideSpace,
  guideTraceId,
  guideTrace,
  type FixtureState,
} from "./productGuide.fixtures"
import { prepare, uiText } from "./traceLabs.fixtures"

interface ReplayPack {
  key: string
  title: string
  negative: Report
  positive: Report
  continuous: Report
  positive_continuous: Report
  batch_runs: AnalysisRun[]
  runs: AnalysisRun[]
  details: Record<string, AnalysisRun["trace"]>
}

interface HistoryPack {
  key: string
  title: string
  details: ReplayPack["details"]
  periods: Record<
    "yesterday" | "previous_week",
    {
      negative: Report
      positive: Report
      runs: AnalysisRun[]
    }
  >
}

interface AgentReplay {
  title: string
  detail: Report
  details: ReplayPack["details"]
  runs: AnalysisRun[]
}

// Fixed-time form tests use Shanghai dates. The replay below reads the actual
// stored windows and sample times from the generated reports.
const testWindows = {
  yesterday: {
    window_start_ms: Date.parse("2026-11-11T00:00:00+08:00"),
    window_end_ms: Date.parse("2026-11-12T00:00:00+08:00"),
  },
  previous_week: {
    window_start_ms: Date.parse("2026-11-02T00:00:00+08:00"),
    window_end_ms: Date.parse("2026-11-09T00:00:00+08:00"),
  },
}

// Synthetic reports exercise the product UI without contacting a model or a Trace store.
const model = "33333333-3333-4333-8333-333333333333"
const light = "88888888-8888-4888-8888-888888888888"
const reasoning = "99999999-9999-4999-8999-999999999999"
const uuid = "44444444-4444-4444-8444-444444444444"
const now = "2026-11-12T00:00:00.000Z"
const base = `/api/v1/spaces/${guideSpace}`
const scenarios = JSON.parse(
  readFileSync(
    new URL("../../../docs/fixtures/insight-scenarios.json", import.meta.url),
    "utf8"
  )
) as {
  initial: (Trace & { input: string; output: string })[]
  negative: Pick<Report, "question" | "summary" | "categories">
  positive: Pick<Report, "question" | "summary" | "categories">
}

// Strip raw I/O and keep evidence for all outcomes. Only the chosen outcome
// carries a topic and a comparison link in the report API.
function example(direction: Config["direction"]) {
  const rows = scenarios.initial.map((row) => ({
    ...row,
    input: undefined,
    output: undefined,
  }))
  if (direction === "usage") {
    const category = "客户调研"
    const subcategory = "技术需求检索"
    return {
      summary: "销售团队通过助手查询客户会议中提到的技术要求。",
      categories: [
        {
          name: category,
          description: "查询客户资料",
          subcategories: [{ name: subcategory }],
        },
      ],
      traces: rows.slice(0, 2).map((row) => ({
        ...row,
        outcome: "",
        reason: "",
        comparison_id: "",
        category,
        subcategory,
      })),
    }
  }
  const target = direction === "negative" ? "problem" : "success"
  return {
    ...scenarios[direction],
    traces: rows.map((row) =>
      row.outcome === target
        ? row
        : { ...row, category: "", subcategory: "", comparison_id: "" }
    ),
  }
}

async function checkProductCopy(page: Page) {
  const internal = /signoz|agentlens|antcollector|seekdb|oceanbase|langgraph/i
  expect(page.url()).not.toMatch(internal)
  expect(await page.locator("body").innerText()).not.toMatch(internal)
  const labels = await page
    .locator("a[href], [aria-label], [title]")
    .evaluateAll((nodes) =>
      nodes
        .flatMap((node) =>
          ["href", "title", "aria-label"].map((key) => node.getAttribute(key))
        )
        .join(" ")
    )
  expect(labels).not.toMatch(internal)
}

async function checkCharts(page: Page, aboveFold = false) {
  for (const id of ["insight-distribution", "insight-trend"]) {
    const chart = page.getByTestId(id)
    const canvas = chart.locator("canvas:visible").first()
    await expect(canvas).toBeVisible()
    // G2 creates its canvas before the marks have been painted.
    await expect
      .poll(() =>
        canvas.evaluate((node: HTMLCanvasElement) => {
          const pixels = node
            .getContext("2d")!
            .getImageData(0, 0, node.width, node.height).data
          for (let i = 0; i < pixels.length; i += 4) {
            if (pixels[i + 3] > 150 && Math.abs(pixels[i] - pixels[i + 2]) > 40)
              return true
          }
          return false
        })
      )
      .toBe(true)
    if (aboveFold) await expect(canvas).toBeInViewport({ ratio: 0.9 })
  }
}

async function checkCalendarChart(
  page: Page,
  period: keyof typeof testWindows,
  timeZone: string,
  start: number,
  samples: number[]
) {
  const week = period === "previous_week"
  const title = (week ? "每日" : "每小时") + "归类数量（" + timeZone + "）"
  await expect(page.getByRole("heading", { name: title })).toBeVisible()
  await checkCharts(page)
  const buckets = page.getByTestId("insight-trend").locator("tbody tr")
  const date = new Intl.DateTimeFormat("en-US", {
    timeZone,
    month: "2-digit",
    day: "2-digit",
  })
  const hour = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hour: "2-digit",
    hourCycle: "h23",
  })
  const labels = Array.from({ length: week ? 7 : 24 }, (_, i) =>
    week
      ? date.format(start + i * 86_400_000)
      : String(i).padStart(2, "0") + ":00"
  )
  const counts = new Map<string, number>()
  for (const ms of samples) {
    const key = week ? date.format(ms) : hour.format(ms) + ":00"
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  await expect(buckets.locator("th")).toHaveText(labels)
  await expect(buckets.locator("td")).toHaveText(
    labels.map((key) => String(counts.get(key) ?? 0))
  )
}

async function checkReportLayout(
  page: Page,
  review: Investigation,
  locale = "zh-CN"
) {
  const name = uiText(locale, "insights.review.title")
  const desktop = page.viewportSize()!.width >= 1200
  await expect(page.getByRole("button", { name })).toBeInViewport()
  await expect(page.getByRole("dialog", { name })).toHaveCount(0)
  await expect(page.getByText(review.finding)).toHaveCount(0)
  await expect(
    page.locator('a[href^="/trace?"][href*="traceId="]')
  ).toHaveCount(0)
  await checkCharts(page, desktop)
  await checkReportWidth(page)
  await checkProductCopy(page)
}

async function checkReportWidth(page: Page) {
  await expect
    .poll(() =>
      page
        .locator(
          "html, body, main, h1, [data-testid=insight-trend], [data-testid=insight-distribution]"
        )
        .evaluateAll((nodes) =>
          nodes
            .filter((node) => node.scrollWidth > node.clientWidth + 1)
            .map((node) => node.getAttribute("data-testid") || node.tagName)
        )
    )
    .toEqual([])
}

async function openReview(page: Page, locale = "zh-CN") {
  const name = uiText(locale, "insights.review.title")
  await page.getByRole("button", { name }).click()
  const panel = page.getByRole("dialog", { name })
  await expect(panel).toBeVisible()
  return panel
}

async function openInsights(
  page: Page,
  language = "zh-CN",
  variant?:
    | "noProblems"
    | "unsupported_source"
    | "source_unavailable"
    | "running"
    | "legacy"
    | "model_unavailable"
    | ReplayPack
    | HistoryPack
    | AgentReplay,
  investigation?: Report["investigation"]
) {
  await prepare(page, language)
  const replay = typeof variant === "object" ? variant : undefined
  const anchor =
    replay &&
    ("periods" in replay
      ? replay.periods.yesterday.negative
      : "detail" in replay
        ? replay.detail
        : replay.negative)
  await page.clock.setFixedTime(new Date(anchor?.gmt_create ?? now))
  const fixture: FixtureState = {
    runs: 0,
    unexpected: [],
    agentName: replay?.title,
  }
  const creates: Config[] = []
  const saved: Partial<Pick<Config, "node_model_connections" | "sample_size">> =
    {}
  const connections = [
    {
      uuid: "55555555-5555-4555-8555-555555555555",
      name: "不可用模型",
      model_name: "disabled",
      status: "unavailable",
    },
    { uuid: model, name: "团队分析模型", model_name: "fixture-model" },
    { uuid: light, name: "轻量模型", model_name: "fixture-mini" },
    { uuid: reasoning, name: "推理模型", model_name: "fixture-pro" },
  ].map((item) => ({
    status: "available",
    endpoint: "https://example.invalid/v1",
    api_key_configured: true,
    gmt_modified: now,
    ...item,
  }))
  const details: URL[] = []
  const history = {
    pages: [] as number[],
    items: [] as AnalysisRun[],
    status: 200,
  }
  let result = example("usage")
  const actions: string[] = []
  let state = "queued"
  function report() {
    const period = creates[0]?.period
    const bounds =
      period && period !== "rolling" ? testWindows[period] : undefined
    const ready =
      state !== "queued" && state !== "failed" && state !== "running"
    return {
      ...creates[0],
      ...saved,
      ...bounds,
      record_execution:
        variant === "legacy" ? undefined : creates[0]?.record_execution,
      uuid,
      state,
      error: state === "failed" ? variant : "",
      gmt_create: now,
      due_at: state === "active" ? "2026-11-12T01:00:00.000Z" : null,
      through_ms: ready ? (bounds?.window_end_ms ?? Date.parse(now)) : null,
      summary_at: ready ? now : null,
      matched: ready ? result.traces.length : 0,
      sampled: ready ? result.traces.length : 0,
      analyzed: ready ? result.traces.length : 0,
      summary: ready ? result.summary : "",
    }
  }
  await page.context().route("**/api/**", (route) => {
    const req = route.request()
    const url = new URL(req.url())
    const path = url.pathname
    const body = req.postData() ? req.postDataJSON() : null
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (
      path === `${base}/diagnose/model-connections` &&
      req.method() === "GET"
    ) {
      return ok({ items: connections, total: connections.length })
    }
    // A deep link must open the original source even with another default.
    if (path.endsWith("/datasource-config"))
      return ok({
        traceSources: ["langfuse", "signoz"],
        defaultSource: "langfuse",
      })
    // Replays serve the saved Django responses, never the static example above.
    if (replay && path.startsWith(`${base}/signoz/trace/`)) {
      const id = path.split("/").at(-2)!
      expect(path).toBe(`${base}/signoz/trace/${id}/detail`)
      expect(replay.details[id]?.traceId).toBe(id)
      details.push(url)
      return ok(replay.details[id])
    }
    if (path === `${base}/signoz/trace/${guideTraceId}/detail`) {
      details.push(url)
      const { input, output } = scenarios.initial[0]
      return ok({
        ...guideTrace,
        semantics: { ...guideTrace.semantics, input, output },
      })
    }
    if (path.startsWith(`${base}/insights`)) {
      expect(url.searchParams.get("agent_uuid")).toBe(guideAgent)
      if (replay) {
        expect(req.method()).toBe("GET")
        const jobs =
          "detail" in replay
            ? [replay.detail]
            : "periods" in replay
              ? Object.values(replay.periods).flatMap((entry) => [
                  entry.negative,
                  entry.positive,
                ])
              : [
                  replay.positive_continuous,
                  replay.continuous,
                  replay.positive,
                  replay.negative,
                ]
        if (path === `${base}/insights`) {
          return ok({
            items: jobs.map((job) => ({
              ...job,
              investigation: undefined,
              categories: undefined,
              traces: undefined,
            })),
            total: jobs.length,
          })
        }
        const recorded = jobs.find(
          (job) =>
            job.record_execution && path === `${base}/insights/${job.uuid}/runs`
        )
        if (recorded) {
          const number = Number(url.searchParams.get("page"))
          const runs =
            "periods" in replay
              ? replay.periods[recorded.period as keyof HistoryPack["periods"]]
                  .runs
              : "detail" in replay || recorded.interval_minutes
                ? replay.runs
                : replay.batch_runs
          history.pages.push(number)
          return ok({
            items: runs.slice((number - 1) * 10, number * 10),
            total: runs.length,
          })
        }
        const job = jobs.find(
          (entry) => path === `${base}/insights/${entry.uuid}`
        )
        expect(job, `Missing replay for ${path}`).toBeDefined()
        return ok(job)
      }
      if (path === `${base}/insights/${uuid}/runs`) {
        expect(req.method()).toBe("GET")
        const pageNumber = Number(url.searchParams.get("page"))
        history.pages.push(pageNumber)
        if (history.status !== 200)
          return route.fulfill({
            status: history.status,
            json: { code: history.status, message: "internal failure" },
          })
        return ok({
          items: history.items.slice((pageNumber - 1) * 10, pageNumber * 10),
          total: history.items.length,
        })
      }
      if (path === `${base}/insights`) {
        if (req.method() === "POST") {
          creates.push(body)
          result = example(body.direction)
          if (body.period === "yesterday" || body.period === "previous_week") {
            const bounds = testWindows[body.period as keyof typeof testWindows]
            result = {
              ...result,
              traces: result.traces.map((row, i) => {
                // Just after midnight locally but the preceding date in UTC.
                const start =
                  bounds.window_start_ms +
                  (i % body.days) * 86_400_000 +
                  (i + 1) * 60_000
                return {
                  ...row,
                  start_ms: start,
                  end_ms: start + row.end_ms - row.start_ms,
                }
              }),
            }
          }
          if (variant === "noProblems") {
            result = {
              ...result,
              summary: "本批样本中未发现明确问题。",
              categories: [],
              traces: result.traces.filter((row) => row.outcome !== "problem"),
            }
          }
          const queued = report()
          state =
            variant === "running"
              ? "running"
              : variant && variant !== "noProblems" && variant !== "legacy"
                ? "failed"
                : body.interval_minutes === null
                  ? "complete"
                  : "active"
          return ok(queued)
        }
        if (req.method() === "GET")
          return ok({
            items: creates.length ? [report()] : [],
            total: creates.length,
          })
      }
      if (path === `${base}/insights/${uuid}`) {
        if (req.method() === "GET")
          return ok({
            ...report(),
            investigation: creates[0]?.investigate
              ? (investigation ?? {})
              : undefined,
            categories: state === "failed" ? [] : result.categories,
            traces: state === "failed" ? [] : result.traces,
          })
        if (
          req.method() === "PATCH" &&
          ["pause", "resume"].includes(body.action)
        ) {
          actions.push(body.action)
          state = body.action === "pause" ? "paused" : "active"
          return ok(
            body.action === "pause"
              ? report()
              : { ...report(), state: "queued", due_at: null }
          )
        }
      }
    }
    const fallback = guideFixture(
      path,
      req.method(),
      body,
      fixture,
      url.searchParams
    )
    if (path === "/api/v1/spaces") {
      const { data } = fallback.body as {
        data: { items: { permissions: string[] }[] }
      }
      data.items[0].permissions.push(
        "telemetry.trace.read",
        "telemetry.trace.read_sensitive",
        "model_connection.read"
      )
    }
    return route.fulfill({ status: fallback.status, json: fallback.body })
  })
  await page.goto(
    `/insights/topics?spaceId=${guideSpace}&agent=langfuse&agent_uuid=${guideAgent}`
  )
  return {
    creates,
    connections,
    saved,
    report,
    actions,
    details,
    history,
    unexpected: fixture.unexpected,
    samples: () => result.traces,
  }
}

for (const direction of ["negative", "positive"] as const) {
  test(`Insights · ${direction} · inspect outcomes, findings and source evidence`, async ({
    page,
  }, info) => {
    const { creates, actions, details, unexpected } = await openInsights(page)
    const button = (name: string) =>
      page.getByRole("button", { name, exact: true })
    const capture = (name: string) =>
      page.screenshot({
        path: info.outputPath(`${name}.png`),
        animations: "disabled",
      })
    const negative = direction === "negative"
    const { question, summary, categories } = scenarios[direction]
    const [topic] = categories
    const [child] = topic.subcategories
    const current = scenarios.initial[negative ? 0 : 1]
    const comparison = scenarios.initial[negative ? 1 : 0]
    await button("新建分析").click()
    await expect(page.getByRole("radio", { name: "问题归因" })).toBeChecked()
    if (!negative) {
      await page
        .getByRole("dialog")
        .getByText("成功经验", { exact: true })
        .click()
      await expect(page.getByRole("radio", { name: "成功经验" })).toBeChecked()
    }
    await page
      .getByRole("radio", { name: negative ? "批量报告" : "持续分析" })
      .check()
    await page.getByRole("textbox", { name: "分析问题" }).fill(question)
    await expect(
      page.getByRole("checkbox", { name: "记录分析轨迹" })
    ).not.toBeChecked()
    await expect(button("开始分析")).toBeEnabled()
    await checkProductCopy(page)
    if (negative) await capture("create")
    await button("开始分析").click()
    await expect(page.getByRole("heading", { name: question })).toBeVisible()
    expect(creates).toEqual([
      {
        direction,
        question,
        model_connection_uuid: model,
        interval_minutes: negative ? null : 60,
        days: 7,
        sample_size: 20,
        errors_only: false,
        record_execution: false,
      },
    ])
    await expect(page.getByText(summary)).toBeVisible()
    await expect(button("分析轨迹")).toHaveCount(0)
    await expect(button("智能体深入复核")).toHaveCount(0)
    await checkCharts(page)
    const problems = page.getByRole("button", { name: /^问题样本/ })
    const successes = page.getByRole("button", { name: /^成功样本/ })
    const unknown = page.getByRole("button", { name: /^证据不足/ })
    const unusual = page.getByRole("button", {
      name: negative ? /^未报错的问题/ : /^报错后成功/,
    })
    await expect(problems).toContainText("8")
    await expect(successes).toContainText("7")
    await expect(unknown).toContainText("3")
    const topicButton = page.getByRole("button", {
      name: new RegExp("^" + topic.name),
    })
    await expect(topicButton).toBeVisible()
    await checkProductCopy(page)
    await capture(negative ? "report" : "continuous")
    if (negative) {
      await expect(button("暂停")).toHaveCount(0)
      const focus = button(
        uiText("zh-CN", "insights.focus").replace("{{name}}", topic.name)
      )
      await focus.click()
      await expect(topicButton).toHaveAttribute("aria-expanded", "true")
      await expect(focus).toHaveAttribute("aria-pressed", "true")
      await focus.click()
      await expect(topicButton).toHaveAttribute("aria-expanded", "false")
    } else {
      await button("暂停").click()
      await button("恢复").click()
      await expect(button("暂停")).toBeVisible()
      expect(actions).toEqual(["pause", "resume"])
    }
    await topicButton.click()
    const group = page.getByRole("button", { name: child.name })
    await expect(group).toContainText(child.action!)
    await group.click()
    const traceLink = (row: Trace) =>
      page.locator(`a[href^="/trace?"][href*="traceId=${row.trace_id}"]`)
    const evidence = traceLink(current)
    await expect(evidence).toBeVisible()
    await expect(page.getByText(current.reason)).toBeVisible()
    if (negative)
      await expect(page.getByText("相同输入的成功对照")).toBeVisible()
    for (const row of [current, comparison]) {
      const link = traceLink(row)
      await expect(link).toBeVisible()
      const url = new URL(await link.evaluate((a: HTMLAnchorElement) => a.href))
      expect(Object.fromEntries(url.searchParams)).toMatchObject({
        agent: "langfuse",
        agent_uuid: guideAgent,
        spaceId: guideSpace,
        source_system: "native",
        traceId: row.trace_id,
        trace_from: new Date(row.start_ms - 600_000).toISOString(),
        trace_to: new Date(row.end_ms + 600_000).toISOString(),
      })
    }
    await evidence.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(traceLink(comparison)).toBeInViewport()
    await checkProductCopy(page)
    await capture(negative ? "evidence" : "positive-evidence")
    if (negative) {
      const [original] = await Promise.all([
        page.waitForEvent("popup"),
        evidence.click(),
      ])
      try {
        await expect(
          original.getByTestId("native-trace-detail")
        ).toHaveAttribute("data-guide-state", "ready")
        expect(details[0].searchParams.get("agent_uuid")).toBe(guideAgent)
        expect(details[0].searchParams.get("from")).toBe(
          "2026-11-11T00:50:00.000Z"
        )
        expect(details[0].searchParams.get("to")).toBe(
          "2026-11-11T01:10:04.800Z"
        )
        await checkProductCopy(original)
      } finally {
        await original.close()
      }
    }
    await unusual.click()
    const examples = scenarios.initial.filter(
      (row) => row.outcome === current.outcome && row.is_error === !negative
    )
    await expect(unusual).toContainText(String(examples.length))
    await topicButton.click()
    await page.getByRole("button", { name: examples[0].subcategory }).click()
    await expect(page.getByText(examples[0].reason)).toBeVisible()
    await traceLink(examples[0]).evaluate((el) =>
      el.scrollIntoView({ block: "center" })
    )
    await capture(negative ? "unreported-problem" : "recovered-error")
    await unknown.click()
    const uncertain = scenarios.initial.find(
      (row) => row.outcome === "unknown"
    )!
    await expect(page.getByText(uncertain.reason)).toBeVisible()
    await expect(evidence).toHaveCount(0)
    await (negative ? successes : problems).click()
    await expect(page.getByText(comparison.reason)).toBeVisible()
    if (!negative) {
      await successes.click()
      await page.setViewportSize({ width: 390, height: 844 })
      await expect(topicButton).toBeVisible()
      await capture("continuous-mobile")
    }
    await button("返回列表").click()
    await expect(button("新建分析")).toBeVisible()
    await expect(page.getByText(question, { exact: true })).toBeVisible()
    expect(unexpected).toEqual([])
  })
}

test("Insights models · choose one assessment model and opt into review separately", async ({
  page,
}) => {
  const { creates, unexpected } = await openInsights(page)
  const dialog = page.getByRole("dialog")
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true })
  const extra = dialog.getByRole("combobox", { name: "判断模型", exact: true })
  const review = dialog.getByRole("checkbox", { name: "智能体深入复核" })
  const record = dialog.getByRole("checkbox", { name: "记录分析轨迹" })
  await button("新建分析").click()
  await expect(button("单独选择判断模型")).toBeVisible()
  await expect(dialog.getByRole("combobox")).toHaveCount(3)
  await button("单独选择判断模型").click()
  await expect(extra).toHaveAccessibleDescription(/判断任务是否完成.*复核证据/)
  await expect(extra.getByRole("option", { name: /不可用模型/ })).toHaveCount(0)
  await extra.selectOption(reasoning)
  await expect(review).not.toBeChecked()
  await expect(record).not.toBeChecked()
  await expect(dialog.getByRole("combobox")).toHaveCount(4)
  await review.check()
  await record.check()
  await expect(dialog.getByRole("combobox")).toHaveCount(4)
  await button("开始分析").click()
  await expect(dialog).toHaveCount(0)
  expect(creates[0].model_connection_uuid).toBe(model)
  expect(creates[0].node_model_connections).toEqual({
    assess: reasoning,
    review: reasoning,
  })
  await button("重新分析").click()
  await expect(extra).toHaveValue(reasoning)
  await expect(record).not.toBeChecked()
  await expect(review).not.toBeChecked()
  await review.check()
  await expect(dialog.getByRole("checkbox", { name: /确认/ })).toHaveCount(0)
  await expect(button("开始分析")).toBeEnabled()
  await review.uncheck()
  await button("开始分析").click()
  await expect.poll(() => creates.length).toBe(2)
  expect(creates[1].node_model_connections).toEqual({ assess: reasoning })
  expect(creates[1]).not.toHaveProperty("investigate")
  expect(unexpected).toEqual([])
})

for (const source of ["explicit", "default"] as const) {
  test(`Insights models · confirm a change to the ${source} reviewer when copying`, async ({
    page,
  }, info) => {
    const { saved, creates } = await openInsights(page)
    saved.node_model_connections = {
      assess: reasoning,
      ...(source === "explicit" ? { review: model } : {}),
    }
    const dialog = page.getByRole("dialog")
    const run = dialog.getByRole("button", { name: "开始分析" })
    const review = dialog.getByRole("checkbox", { name: "智能体深入复核" })
    const confirm = dialog.getByRole("checkbox", {
      name: "确认按当前选择重设模型",
    })
    await page.getByRole("button", { name: "新建分析" }).click()
    await review.check()
    await run.click()
    await expect(dialog).toHaveCount(0)
    await page.getByRole("button", { name: "重新分析" }).click()
    await expect(review).not.toBeChecked()
    const judge = dialog.getByRole("combobox", { name: "判断模型" })
    await expect(judge).toHaveValue(reasoning)
    await expect(run).toBeEnabled()
    await expect(confirm).toHaveCount(0)
    await review.check()
    await expect(run).toBeDisabled()
    await expect(confirm).toHaveAccessibleDescription(/推理模型.*复核/)
    await page.screenshot({
      path: info.outputPath("review-change-" + source + ".png"),
      animations: "disabled",
    })
    await confirm.check()
    await expect(run).toBeEnabled()
    await review.uncheck()
    await expect(confirm).toHaveCount(0)
    await review.check()
    await expect(confirm).not.toBeChecked()
    await confirm.check()
    await judge.selectOption(light)
    await expect(confirm).not.toBeChecked()
    await expect(run).toBeDisabled()
    await judge.selectOption(reasoning)
    await confirm.check()
    await run.click()
    await expect.poll(() => creates.length).toBe(2)
    expect(creates[1].node_model_connections).toEqual({
      assess: reasoning,
      review: reasoning,
    })
    expect(creates[1].investigate).toBe(true)
  })
}

test("Insights · a copied non-preset sample size matches the estimate and request", async ({
  page,
}, info) => {
  const { saved, creates } = await openInsights(page)
  saved.sample_size = 499
  const dialog = page.getByRole("dialog")
  const run = dialog.getByRole("button", { name: "开始分析" })
  await page.getByRole("button", { name: "新建分析" }).click()
  await run.click()
  await page.getByRole("button", { name: "重新分析" }).click()
  const limit = dialog.getByRole("combobox", { name: "采样上限" })
  await expect(limit).toHaveValue("499")
  await expect(limit.locator("option:checked")).toHaveText("499")
  await expect(dialog).toContainText("判定和归类各最多 13 次")
  await expect(dialog).toContainText("最多发起 26 次模型请求")
  await expect(dialog).toContainText("只取最新的 499 条")
  await page.screenshot({
    path: info.outputPath("copied-sample-499.png"),
    animations: "disabled",
  })
  await limit.selectOption("20")
  await expect(dialog).toContainText("最多发起 2 次模型请求")
  await limit.selectOption("499")
  await run.click()
  await expect.poll(() => creates[1]?.sample_size).toBe(499)
})

for (const count of [21, 22]) {
  test(`Insights · deleting report 21 of ${count} keeps the nearest valid page`, async ({
    page,
  }, info) => {
    const { report } = await openInsights(page)
    const button = (name: string) =>
      page.getByRole("button", { name, exact: true })
    await button("新建分析").click()
    await button("开始分析").click()
    await expect(button("返回列表")).toBeVisible()
    const items = Array.from({ length: count }, (_, index) => ({
      ...report(),
      uuid: index === 20 ? uuid : "other-" + index,
      question: "分析报告 " + (index + 1),
    }))
    await page.route("**/insights**", (route) => {
      const request = route.request()
      const url = new URL(request.url())
      if (url.pathname === base + "/insights") {
        const offset = (Number(url.searchParams.get("page")) - 1) * 20
        const data = {
          items: items.slice(offset, offset + 20),
          total: items.length,
        }
        return route.fulfill({ json: { code: 0, message: "success", data } })
      }
      if (
        url.pathname === base + "/insights/" + uuid &&
        request.method() === "DELETE"
      ) {
        items.splice(20, 1)
        return route.fulfill({
          json: { code: 0, message: "success", data: null },
        })
      }
      return route.fallback()
    })
    await button("返回列表").click()
    await button("下一页").click()
    await page.getByText("分析报告 21", { exact: true }).click()
    await button("删除").click()
    await page
      .getByRole("alertdialog")
      .getByRole("button", { name: "删除" })
      .click()
    await expect(
      page.getByText(count === 21 ? "分析报告 1" : "分析报告 22", {
        exact: true,
      })
    ).toBeVisible()
    await expect(page.getByText("分析报告 21", { exact: true })).toHaveCount(0)
    await expect(button("上一页")).toHaveCount(count === 21 ? 0 : 1)
    await page.screenshot({
      path: info.outputPath("after-delete-" + count + ".png"),
      animations: "disabled",
    })
  })
}

test("Insights models · deleted and unavailable connections require replacement or explicit reset", async ({
  page,
}, info) => {
  const { creates, connections } = await openInsights(page)
  const dialog = page.getByRole("dialog")
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true })
  const run = button("开始分析")
  const main = dialog.getByRole("combobox", { name: "分析模型" })
  const extra = dialog.getByRole("combobox", { name: "判断模型" })
  await button("新建分析").click()
  await button("单独选择判断模型").click()
  await extra.selectOption(light)
  await run.click()
  await expect(dialog).toHaveCount(0)
  connections.splice(
    connections.findIndex((item) => item.uuid === model),
    1
  )
  connections.find((item) => item.uuid === light)!.api_key_configured = false
  await button("重新分析").click()
  await expect(main).toHaveValue(model)
  await expect(run).toBeDisabled()
  await expect(dialog).toContainText(/分析模型不可用.*请更换/)
  await main.selectOption(reasoning)
  await expect(run).toBeDisabled()
  await expect(extra).toHaveValue(light)
  await expect(extra).toHaveAttribute("aria-invalid", "true")
  await expect(dialog).toContainText(/判断模型不可用.*恢复/)
  await page.screenshot({
    path: info.outputPath("connection-unavailable.png"),
    animations: "disabled",
  })
  await button("恢复单模型").click()
  await expect(extra).toHaveCount(0)
  await expect(button("单独选择判断模型")).toHaveCount(0)
  await run.click()
  await expect.poll(() => creates.length).toBe(2)
  expect(creates[1].model_connection_uuid).toBe(reasoning)
  expect(creates[1]).not.toHaveProperty("node_model_connections")
})

for (const legacy of ["same", "different", "unavailable"] as const) {
  test(`Insights models · ${legacy} previous settings on a copied report`, async ({
    page,
  }, info) => {
    const { saved, creates, connections } = await openInsights(page)
    saved.node_model_connections =
      legacy === "same"
        ? {
            assess: model,
            discover: model,
            classify: model,
            plan: model,
            review: model,
          }
        : {
            assess: light,
            discover: reasoning,
            classify: model,
            plan: reasoning,
            review: reasoning,
          }
    const button = (name: string) =>
      page.getByRole("button", { name, exact: true })
    const dialog = page.getByRole("dialog")
    const run = button("开始分析")
    await button("新建分析").click()
    await run.click()
    await expect(dialog).toHaveCount(0)
    if (legacy === "unavailable")
      connections.find((item) => item.uuid === reasoning)!.status =
        "unavailable"
    await button("重新分析").click()
    const confirm = dialog.getByRole("checkbox", {
      name: "确认按当前选择重设模型",
    })
    if (legacy === "same") {
      await expect(run).toBeEnabled()
      await expect(confirm).toHaveCount(0)
      await expect(
        dialog.getByRole("combobox", { name: "判断模型" })
      ).toHaveCount(0)
    } else {
      await expect(confirm).not.toBeChecked()
      await expect(run).toBeDisabled()
      await expect(dialog).toContainText(
        legacy === "unavailable"
          ? "部分模型已不可用"
          : "无法沿用原报告的模型组合"
      )
      await page.screenshot({
        path: info.outputPath("legacy-" + legacy + ".png"),
        animations: "disabled",
      })
      await confirm.check()
      await expect(run).toBeEnabled()
    }
    await run.click()
    await expect.poll(() => creates.length).toBe(2)
    if (legacy === "same")
      expect(creates[1]).not.toHaveProperty("node_model_connections")
    else expect(creates[1].node_model_connections).toEqual({ assess: light })
  })
}

for (const locale of ["zh-CN", "en-US", "ja-JP"]) {
  test(`Insights models · ${locale} · simple model choice on desktop and mobile`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width: 1440, height: 1060 })
    if (locale === "ja-JP")
      await page.addInitScript(() => localStorage.setItem("theme", "dark"))
    const { creates, connections } = await openInsights(page, locale)
    if (locale !== "zh-CN") {
      connections.find((item) => item.uuid === model)!.name = "Team"
      connections.find((item) => item.uuid === reasoning)!.name = "Reasoning"
    }
    const label = (key: string) => uiText(locale, "insights." + key)
    await page.getByRole("button", { name: label("create") }).click()
    const dialog = page.getByRole("dialog")
    const choose = dialog.getByRole("button", {
      name: label("judgment.choose"),
    })
    const reset = dialog.getByRole("button", { name: label("judgment.reset") })
    const main = dialog.getByRole("combobox", {
      name: label("model"),
      exact: true,
    })
    const extra = dialog.getByRole("combobox", {
      name: label("judgment.title"),
      exact: true,
    })
    const capture = async (name: string) => {
      expect(
        await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)
      ).toBe(true)
      await expect(main).toBeInViewport()
      await checkProductCopy(page)
      await page.screenshot({
        path: info.outputPath(name + "-" + locale + ".png"),
        animations: "disabled",
      })
    }
    await expect(main).toHaveValue(model)
    await expect(choose).toBeVisible()
    await expect(extra).toHaveCount(0)
    await capture("single")
    await choose.click()
    await extra.selectOption(reasoning)
    await expect(reset).toBeVisible()
    await capture("dual")
    await page.setViewportSize({ width: 390, height: 760 })
    await main.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(extra).toBeInViewport()
    await capture("dual-mobile")
    await reset.click()
    await expect(extra).toHaveCount(0)
    await capture("single-mobile")
    await choose.click()
    await extra.selectOption(reasoning)
    await dialog.getByRole("checkbox", { name: label("review.title") }).check()
    await dialog.getByRole("radio", { name: label("directions.usage") }).check()
    for (const control of [extra, choose, reset])
      await expect(control).toHaveCount(0)
    await dialog.getByRole("button", { name: label("run") }).click()
    await expect(dialog).toHaveCount(0)
    expect(creates[0].direction).toBe("usage")
    expect(creates[0]).not.toHaveProperty("node_model_connections")
    expect(creates[0]).not.toHaveProperty("investigate")
  })
}

test("An empty problem group still allows review of the evidence", async ({
  page,
}) => {
  await openInsights(page, "zh-CN", "noProblems")
  await page.getByRole("button", { name: "新建分析" }).click()
  await page.getByRole("button", { name: "开始分析" }).click()
  await expect(
    page.getByText(uiText("zh-CN", "insights.noOutcome"))
  ).toBeVisible()
  await expect(page.getByRole("heading", { name: "问题分布" })).toHaveCount(0)
  await page.getByRole("button", { name: /^成功样本/ }).click()
  await expect(page.getByText(scenarios.initial[1].reason)).toBeVisible()
})

for (const locale of ["zh-CN", "ja-JP", "en-US"]) {
  test(`Trace source errors are safe in ${locale}`, async ({ page }) => {
    const error =
      locale === "en-US" ? "source_unavailable" : "unsupported_source"
    await openInsights(page, locale, error)
    const label = (key: string) => uiText(locale, "insights." + key)
    await page.getByRole("button", { name: label("create") }).click()
    await page.getByRole("button", { name: label("run") }).click()
    await expect(page.getByRole("alert")).toHaveText(label("failures." + error))
    await checkProductCopy(page)
  })
}

for (const locale of ["ja-JP", "en-US"]) {
  test(`Insights · ${locale} · narrow dialog and dark report`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width: 390, height: 680 })
    await page.addInitScript(() => localStorage.setItem("theme", "dark"))
    const { creates } = await openInsights(page, locale)
    const label = (key: string) => uiText(locale, "insights." + key)
    const button = (key: string) =>
      page.getByRole("button", { name: label(key), exact: true })
    await button("create").click()
    await page.getByRole("radio", { name: label("continuous") }).check()
    const dialog = page.getByRole("dialog")
    await expect(dialog).toBeVisible()
    expect(
      await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)
    ).toBe(true)
    await checkProductCopy(page)
    await page.keyboard.press("Escape")
    await expect(dialog).toBeHidden()
    await expect(button("create")).toBeFocused()
    await page.getByRole("button", { name: label("usage") }).click()
    await expect(page.getByRole("textbox")).toHaveValue(label("usage"))
    await button("run").click()
    await expect(
      page.getByRole("heading", { name: label("usage") })
    ).toBeVisible()
    expect(creates[0].question).toBe(label("usage"))
    expect(creates[0].direction).toBe("usage")
    expect(creates[0]).not.toHaveProperty("investigate")
    await page.setViewportSize({ width: 1280, height: 920 })
    await expect(
      page.getByRole("heading", { name: label("breakdown") })
    ).toBeVisible()
    await checkCharts(page)
    await checkProductCopy(page)
    await page.screenshot({
      path: info.outputPath(locale + ".png"),
      animations: "disabled",
    })
  })
}

test("Analysis traces · opt in, inspect separate runs, switch views and revoke access", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 960 })
  const { creates, history, details, unexpected } = await openInsights(page)
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true })
  const capture = (name: string) =>
    page.screenshot({
      path: info.outputPath(name + ".png"),
      animations: "disabled",
    })
  const record = page.getByRole("checkbox", { name: "记录分析轨迹" })
  const requests: string[] = []
  page.on("request", (request) => {
    if (/\/(signoz|lf)\/|\/shares?\b/.test(new URL(request.url()).pathname))
      requests.push(request.url())
  })
  history.items = Array.from({ length: 11 }, (_, index) =>
    analysisRun(
      model,
      index,
      index === 1 ? "failed" : index === 2 ? "interrupted" : "succeeded"
    )
  )
  await button("新建分析").click()
  await page.getByRole("radio", { name: "持续分析" }).check()
  await expect(record).not.toBeChecked()
  await record.check()
  await expect(record).toHaveAccessibleDescription(/后续每一批/)
  await capture("run-consent")
  await button("开始分析").click()
  await expect(button("分析轨迹")).toBeVisible()
  expect(creates[0].record_execution).toBe(true)
  expect(history.pages).toEqual([])
  await capture("run-entry")
  await button("重新分析").click()
  await expect(record).not.toBeChecked()
  await button("取消").click()
  await button("分析轨迹").click()
  const panel = page.getByRole("dialog", { name: "分析轨迹" })
  const rows = panel.getByRole("listitem")
  await expect(rows).toHaveCount(10)
  await expect(rows.first()).toContainText("模型调用耗时 4.20s")
  await expect(rows.nth(1)).toContainText("执行失败")
  await expect(rows.nth(2)).toContainText("已中断")
  await expect(rows.nth(2)).not.toContainText("模型调用耗时")
  await checkProductCopy(page)
  await capture("run-history")
  await rows.first().getByRole("button").click()
  const step = panel.getByRole("combobox", { name: "执行步骤" })
  await expect(step).toHaveValue("model")
  await expect(step.getByRole("option", { name: "匹配对照样本" })).toHaveCount(
    0
  )
  await expect(panel.getByTestId("native-chain-span")).toHaveCount(6)
  await expect(panel.getByText(model, { exact: true })).toBeVisible()
  await expect(panel.getByText("200", { exact: true })).toBeVisible()
  await expect(panel).not.toContainText(
    /fixture-model|输入 Token|输出 Token|内部重试|分享|insight\./
  )
  await checkProductCopy(page)
  await capture("run-model")
  await button("时间线").click()
  const timeline = panel.getByTestId("native-timeline-span")
  await expect(timeline).toHaveCount(6)
  await capture("run-timeline")
  await panel
    .locator('[data-testid="native-timeline-span"][data-span-id="validate"]')
    .click()
  await expect(step).toHaveValue("validate")
  await expect(panel.getByText("命中主题数")).toBeVisible()
  await step.selectOption("sample")
  await expect(panel.getByText("时间范围")).toBeVisible()
  await button("返回执行记录").click()
  await rows.nth(2).getByRole("button").click()
  await expect(panel.getByText("截至中断的时长")).toBeVisible()
  await button("返回执行记录").click()
  await button("下一页").click()
  await expect(rows).toHaveCount(1)
  await expect(button("下一页")).toBeDisabled()
  await rows.first().getByRole("button").click()
  await expect(
    panel.getByTestId("native-chain-span").filter({ hasText: "发现主题" })
  ).toHaveCount(1)
  await button("返回执行记录").click()
  await button("上一页").click()
  await expect(rows).toHaveCount(10)
  expect(history.pages).toEqual([1, 2, 1])
  await rows.first().getByRole("button").click()
  await expect(step).toBeVisible()
  history.status = 403
  await button("刷新").click()
  await expect(panel.getByRole("alert")).toContainText(
    uiText("zh-CN", "insights.denied")
  )
  await expect(panel.getByText(model)).toHaveCount(0)
  await expect(step).toHaveCount(0)
  await expect(rows).toHaveCount(0)
  await button("关闭").click()
  await expect(button("分析轨迹")).toBeFocused()
  expect(requests).toEqual([])
  expect(details).toEqual([])
  expect(unexpected).toEqual([])
})

for (const [locale, stratify, aggregate] of [
  ["zh-CN", "对目标样本分批", "核验并汇总全时段结果"],
  ["en-US", "Batch target samples", "Check and aggregate the full window"],
  ["ja-JP", "対象サンプルをバッチに分割", "対象期間全体の結果を検証・集計"],
]) {
  test(`Analysis traces · window counts in ${locale}`, async ({
    page,
  }, info) => {
    const { history, unexpected } = await openInsights(page, locale)
    history.items = [analysisRun(model, 10)]
    const label = (key: string) => uiText(locale, "insights." + key)
    const button = (key: string) =>
      page.getByRole("button", { name: label(key), exact: true })
    await button("create").click()
    await page.getByRole("radio", { name: label("continuous") }).check()
    await page.getByRole("checkbox", { name: label("runs.record") }).check()
    await button("run").click()
    await button("runs.title").click()
    const sheet = page.getByRole("dialog", { name: label("runs.title") })
    await sheet.getByRole("listitem").getByRole("button").click()
    const step = sheet.getByRole("combobox", { name: label("runs.step") })
    const fields = sheet.locator("dl")
    for (const id of ["reuse", "assess", "focus"]) {
      await step.selectOption(id)
      await expect(step.locator("option:checked")).not.toHaveText(
        label("runs.step")
      )
      await expect(step.locator("option:checked")).toHaveText(
        label("runs.steps." + id)
      )
      if (id === "reuse")
        await expect(fields).toContainText(label("runs.reusedCount") + "11")
      if (id === "assess") {
        await step.selectOption("assessment-call")
        await expect(fields).toContainText(label("runs.samples") + "7")
        await expect(fields).toContainText(model)
      }
      if (id === "focus")
        await expect(fields).toContainText(label("runs.targetCount") + "8")
      await page.screenshot({
        path: info.outputPath(id + "-" + locale + ".png"),
        animations: "disabled",
      })
    }
    await step.selectOption("stratify")
    await expect(step.locator("option:checked")).toHaveText(stratify)
    await expect(fields).toContainText(label("runs.batchCount") + "1")
    await expect(fields).toContainText(label("runs.contrastCount") + "5")
    await expect(fields).not.toContainText(label("outcomes.unknown"))
    await page.screenshot({
      path: info.outputPath("stratify-" + locale + ".png"),
      animations: "disabled",
    })
    await step.selectOption("aggregate")
    await expect(step.locator("option:checked")).toHaveText(aggregate)
    await expect(fields).toContainText(label("analyzed") + "18")
    await expect(fields).toContainText(label("other") + "0")
    await expect(fields).toContainText(label("outcomes.unknown") + "3")
    await expect(fields).not.toContainText(label("runs.contrastCount"))
    await checkProductCopy(page)
    await page.screenshot({
      path: info.outputPath("aggregate-" + locale + ".png"),
      animations: "disabled",
    })
    expect(unexpected).toEqual([])
  })
}

test("Analysis traces · running execution, polling and no invented end time on mobile", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { history } = await openInsights(page, "zh-CN", "running")
  await page.getByRole("button", { name: "新建分析" }).click()
  await page.getByRole("checkbox", { name: "记录分析轨迹" }).check()
  await page.getByRole("button", { name: "开始分析" }).click()
  await page.getByRole("button", { name: "分析轨迹", exact: true }).click()
  const panel = page.getByRole("dialog", { name: "分析轨迹" })
  await expect(panel.getByText("暂无执行记录。")).toBeVisible()
  history.items = [analysisRun(model, 0, "running")]
  const row = panel.getByRole("listitem")
  await expect(row).toContainText("执行中", { timeout: 8000 })
  await expect(row).not.toContainText("耗时")
  await row.getByRole("button").click()
  await expect(panel.getByText(model)).toBeVisible()
  await expect(panel.getByText("耗时", { exact: true })).toHaveCount(0)
  await expect(panel.getByText("HTTP 状态码")).toHaveCount(0)
  expect(
    await panel.evaluate(
      (element) => element.scrollWidth <= element.clientWidth
    )
  ).toBe(true)
  await page.screenshot({
    path: info.outputPath("run-mobile.png"),
    animations: "disabled",
  })
  history.items = [analysisRun(model, 0)]
  await expect(panel.getByText("HTTP 状态码")).toBeVisible({ timeout: 8000 })
  await expect(panel.getByText("模型调用耗时 4.20s")).toBeVisible()
  await checkProductCopy(page)
})

test("Analysis traces · failed report, safe error and retry", async ({
  page,
}) => {
  const { history } = await openInsights(page, "zh-CN", "model_unavailable")
  history.status = 503
  history.items = [analysisRun(model, 0, "failed")]
  await page.getByRole("button", { name: "新建分析" }).click()
  await page.getByRole("checkbox", { name: "记录分析轨迹" }).check()
  await page.getByRole("button", { name: "开始分析" }).click()
  await page.getByRole("button", { name: "分析轨迹", exact: true }).click()
  const panel = page.getByRole("dialog", { name: "分析轨迹" })
  await expect(panel.getByRole("alert")).toContainText(
    uiText("zh-CN", "insights.runs.loadFailed")
  )
  history.status = 200
  await panel.getByRole("button", { name: "重试" }).click()
  await panel.getByRole("listitem").getByRole("button").click()
  await expect(panel.getByText(model)).toBeVisible()
  await expect(panel).toContainText(
    uiText("zh-CN", "insights.failures.model_unavailable")
  )
  await expect(panel.getByText("HTTP 状态码")).toHaveCount(0)
  await checkProductCopy(page)
})

test("Analysis traces · an older response without the flag never enables recording", async ({
  page,
}) => {
  const { history } = await openInsights(page, "zh-CN", "legacy")
  await page.getByRole("button", { name: "新建分析" }).click()
  await page.getByRole("checkbox", { name: "记录分析轨迹" }).check()
  await page.getByRole("button", { name: "开始分析" }).click()
  await expect(page.getByText(scenarios.negative.summary)).toBeVisible()
  await expect(page.getByRole("button", { name: "分析轨迹" })).toHaveCount(0)
  expect(history.pages).toEqual([])
})

// Discover cases from the source fixtures, so a missing export can't silently
// drop its test. Only decode each large Django export once per worker.
function savedPacks<T extends { key: string; title: string }>(
  directory?: string
) {
  if (!directory) return []
  const source = new URL(
    "../../../docs/fixtures/insight-packs/",
    import.meta.url
  )
  const keys = readdirSync(source)
    .filter((name) => name.endsWith(".json"))
    .map((name) => name.slice(0, -5))
    .sort()
  if (!keys.length) throw new Error("No Insights source packs found")
  let reports: Map<string, T> | undefined
  return keys.map((key) => {
    const { title, focus } = JSON.parse(
      readFileSync(new URL(key + ".json", source), "utf8")
    ) as { title: string; focus: string }
    return {
      key,
      title,
      focus,
      load() {
        if (!reports) {
          const items: T[] = JSON.parse(
            readFileSync(join(directory, "reports.json"), "utf8")
          )
          expect(items.map((item) => item.key).sort()).toEqual(keys)
          reports = new Map(items.map((item) => [item.key, item]))
        }
        const pack = reports.get(key)!
        expect(pack.title).toBe(title)
        return pack
      },
    }
  })
}

const replayDir = process.env.AIVISION_INSIGHT_REPLAY
if (replayDir) {
  for (const { key, title, focus, load } of savedPacks<ReplayPack>(replayDir)) {
    test(`Insights replay · ${key} · ${title}`, async ({ page }, info) => {
      test.setTimeout(60000)
      const pack = load()
      expect(pack.key).toMatch(/^[a-z0-9_-]+$/i)
      const { history, details, unexpected } = await openInsights(
        page,
        "zh-CN",
        pack
      )
      const button = (name: string) =>
        page.getByRole("button", { name, exact: true })
      const label = (key: string) => uiText("zh-CN", "insights." + key)
      const capture = (name: string, target = page) =>
        target.screenshot({
          path: info.outputPath(pack.key + "-" + name + ".png"),
          animations: "disabled",
        })
      const row = (name: string) =>
        page
          .locator("button[aria-expanded]")
          .filter({ has: page.getByText(name, { exact: true }) })
      const link = (id: string) =>
        page.locator(`a[href^="/trace?"][href*="traceId=${id}"]`)
      const heading = page.getByRole("heading", { name: focus, exact: true })
      async function openReport(report: Report) {
        // Batch and continuous analyses can use the same question.
        await page
          .getByRole("button")
          .filter({ has: page.getByText(report.question, { exact: true }) })
          .filter({
            has: page.getByText(label("directions." + report.direction), {
              exact: true,
            }),
          })
          .filter({
            has: page.getByText(
              label(report.interval_minutes ? "continuous" : "batch"),
              { exact: true }
            ),
          })
          .click()
        await expect(heading).toBeVisible()
        await expect(page.getByText(title, { exact: true })).toBeVisible()
        await expect(
          page.getByText(report.summary, { exact: true })
        ).toBeVisible()
        await expect(button(label("runs.title"))).toHaveCount(
          report.record_execution ? 1 : 0
        )
        await checkCharts(page)
        await checkProductCopy(page)
      }
      async function inspect(report: Report, item: Trace) {
        const topic = report.categories.find(
          (entry) => entry.name === item.category
        )
        const factor = topic?.subcategories.find(
          (entry) => entry.name === item.subcategory
        )
        await row(item.category).click()
        const subtopic = row(
          label(
            report.direction === "negative" ? "cause" : "practiceName"
          ).replace("{{name}}", item.subcategory)
        )
        await expect(subtopic).toContainText(factor!.action!)
        await subtopic.click()
        const evidence = link(item.trace_id)
        await expect(evidence).toBeVisible()
        const pair = evidence.locator("xpath=ancestor::li[1]")
        await expect(pair).toContainText(item.reason)
        const opposite = report.traces.find(
          (entry) => entry.trace_id === item.comparison_id
        )!
        expect(opposite.outcome).toBe(
          item.outcome === "problem" ? "success" : "problem"
        )
        await expect(pair).toContainText(opposite.reason)
        await expect(pair).toContainText(
          label("comparison." + opposite.outcome)
        )
        await expect(link(opposite.trace_id)).toHaveAttribute(
          "href",
          /source_system=native/
        )
        await evidence.evaluate((el) => el.scrollIntoView({ block: "center" }))
        await expect(link(opposite.trace_id)).toBeInViewport()
        await checkProductCopy(page)
      }
      expect(
        [pack.negative, pack.positive, pack.continuous].map(
          (item) => item.record_execution
        )
      ).toEqual([true, false, true])
      // Open on a phone-sized viewport so the charts mount at mobile width.
      const desktop = page.viewportSize()!
      await page.setViewportSize({ width: 390, height: 844 })
      await openReport(pack.negative)
      await expect(heading).toBeInViewport({ ratio: 0.95 })
      await checkReportWidth(page)
      await capture("mobile")
      await button(label("back")).click()
      await expect(heading).toBeHidden()
      await page.setViewportSize(desktop)

      for (const direction of ["negative", "positive"] as const) {
        const report = pack[direction]
        const outcome = direction === "negative" ? "problem" : "success"
        expect(report.direction).toBe(direction)
        expect(report.days).toBe(7)
        expect(report.interval_minutes).toBeNull()
        await openReport(report)
        const items = report.traces.filter((entry) => entry.outcome === outcome)
        await expect(
          page.getByRole("button", {
            name: new RegExp("^" + label("outcomes." + outcome)),
          })
        ).toContainText(String(items.length))
        await capture(direction)
        const sample =
          items.find((entry) => entry.comparison_id && entry.is_error) ??
          items.find((entry) => entry.comparison_id)!
        await inspect(report, sample)
        await capture(direction + "-evidence")
        const [source] = await Promise.all([
          page.waitForEvent("popup"),
          link(sample.trace_id).click(),
        ])
        try {
          const detail = source.getByTestId("native-trace-detail")
          await expect(detail).toHaveAttribute("data-guide-state", "ready")
          await expect(detail).toHaveAttribute(
            "data-guide-trace",
            sample.trace_id
          )
          const spans = pack.details[sample.trace_id].spans
          await expect(detail.getByTestId("native-chain-span")).toHaveCount(
            spans.length
          )
          const root = spans.find((span) => !span.parent_span_id)!
          for (const key of [
            "gen_ai.input.messages",
            "gen_ai.output.messages",
          ]) {
            const [{ content }] = JSON.parse(String(root.attributes?.[key]))
            await expect(detail).toContainText(content)
          }
          const request = details.find((url) =>
            url.pathname.endsWith("/" + sample.trace_id + "/detail")
          )!
          expect(request.searchParams.get("agent_uuid")).toBe(guideAgent)
          expect(request.searchParams.get("from")).toBe(
            new Date(sample.start_ms - 600_000).toISOString()
          )
          expect(request.searchParams.get("to")).toBe(
            new Date(sample.end_ms + 600_000).toISOString()
          )
          await checkProductCopy(source)
          if (direction === "negative") await capture("original", source)
        } finally {
          await source.close()
        }
        await button(label("back")).click()
      }

      await openReport(pack.positive_continuous)
      const newPractice = pack.positive_continuous.traces.filter(
        (entry) => entry.category === "__unmatched__"
      )
      expect(newPractice).toHaveLength(1)
      expect(newPractice[0].outcome).toBe("success")
      await row(label("other")).click()
      await row(label("other")).last().click()
      await expect(link(newPractice[0].trace_id)).toBeVisible()
      await button(label("back")).click()

      const live = pack.continuous
      await openReport(live)
      expect(live.direction).toBe("negative")
      expect(live.interval_minutes).toBeGreaterThan(0)
      const problems = live.traces.filter(
        (entry) => entry.outcome === "problem"
      )
      const unmatched = problems.filter(
        (entry) => entry.category === "__unmatched__"
      )
      expect(unmatched).toHaveLength(1)
      const repeated = problems.find(
        (entry) =>
          entry.category !== "__unmatched__" &&
          entry.comparison_id &&
          problems.some(
            (peer) =>
              peer.trace_id !== entry.trace_id &&
              peer.category === entry.category &&
              peer.subcategory === entry.subcategory
          )
      )!
      await inspect(live, repeated)
      await row(label("other")).click()
      await row(label("other")).last().click()
      const unassigned = link(unmatched[0].trace_id)
      await expect(unassigned).toBeVisible()
      await expect(
        page.getByText(unmatched[0].reason, { exact: true })
      ).toBeVisible()
      await unassigned.evaluate((el) => el.scrollIntoView({ block: "center" }))
      await capture("continuous")
      expect(history.pages).toEqual([])
      await button(label("runs.title")).click()
      const panel = page.getByRole("dialog", { name: label("runs.title") })
      const runs = panel.getByRole("listitem")
      await expect(runs).toHaveCount(Math.min(pack.runs.length, 10))
      expect(history.pages).toEqual([1])
      await runs.first().getByRole("button").click()
      const latest = pack.runs[0]
      await expect(panel).toContainText(latest.trace_id)
      await expect(panel.getByTestId("native-chain-span")).toHaveCount(
        latest.trace.spans.length
      )
      const call = latest.trace.spans.find(
        (span) => span.name === "insight.model"
      )
      expect(call).toBeDefined()
      await expect(
        panel.getByRole("combobox", { name: label("runs.step") })
      ).toHaveValue(call!.span_id)
      await expect(panel).toContainText(
        String(call!.attributes?.["insight.model_connection_id"])
      )
      await button(uiText("zh-CN", "traceLabels.timeline")).click()
      await expect(panel.getByTestId("native-timeline-span")).toHaveCount(
        latest.trace.spans.length
      )
      await checkProductCopy(page)
      await capture("execution")
      expect(unexpected).toEqual([])
    })
  }
}

test.describe("Insights calendar", () => {
  test.use({ timezoneId: "Asia/Shanghai" })

  for (const period of ["yesterday", "previous_week"] as const) {
    test(`creates a complete ${period} window in the browser time zone`, async ({
      page,
    }, info) => {
      const { creates, samples } = await openInsights(page)
      const week = period === "previous_week"
      const label = week
        ? "2026年11月2日 – 2026年11月8日 · Asia/Shanghai"
        : "2026年11月11日 · Asia/Shanghai"
      const button = (name: string) =>
        page.getByRole("button", { name, exact: true })
      await button("新建分析").click()
      const dialog = page.getByRole("dialog")
      const range = dialog.getByRole("combobox", { name: "时间范围" })
      const limit = dialog.getByRole("combobox", { name: "采样上限" })
      await expect(range).toHaveValue("7")
      await expect(limit).toHaveValue("20")
      await range.selectOption(period)
      await expect(limit).toHaveValue(week ? "500" : "100")
      await expect(dialog.getByText(label)).toBeVisible()
      await expect(dialog).toContainText(
        week ? "判定和归类各最多 13 次" : "判定和归类各最多 3 次"
      )
      await expect(dialog).toContainText(
        week ? "最多发起 26 次模型请求" : "最多发起 6 次模型请求"
      )
      await expect(dialog).toContainText("复用")
      await checkProductCopy(page)
      await page.screenshot({
        path: info.outputPath(period + "-create.png"),
        animations: "disabled",
      })
      await button("开始分析").click()
      await expect(dialog).toBeHidden()
      await expect(page.getByText(label, { exact: true })).toBeVisible()
      expect(creates[0]).toMatchObject({
        period,
        interval_minutes: null,
        days: week ? 7 : 1,
        sample_size: week ? 500 : 100,
        time_zone: "Asia/Shanghai",
      })
      await checkCalendarChart(
        page,
        period,
        "Asia/Shanghai",
        testWindows[period].window_start_ms,
        samples()
          .filter((item) => item.outcome === "problem")
          .map((item) => item.start_ms)
      )
      await checkProductCopy(page)
      await page.screenshot({
        path: info.outputPath(period + "-report.png"),
        animations: "disabled",
      })
      await button("返回列表").click()
      await expect(page.getByText(label, { exact: true })).toBeVisible()
    })
  }

  test("keeps a manually chosen limit and resets the period for continuous runs", async ({
    page,
  }, info) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const { creates } = await openInsights(page)
    await page.getByRole("button", { name: "新建分析" }).click()
    const dialog = page.getByRole("dialog")
    const range = dialog.getByRole("combobox", { name: "时间范围" })
    const limit = dialog.getByRole("combobox", { name: "采样上限" })
    await range.selectOption("yesterday")
    await limit.selectOption("50")
    await range.selectOption("previous_week")
    await expect(limit).toHaveValue("50")
    await expect(dialog).toContainText("判定和归类各最多 2 次")
    await expect(dialog).toContainText("最多发起 4 次模型请求")
    await expect(dialog).toContainText("Asia/Shanghai")
    expect(
      await dialog.evaluate((el) => el.scrollWidth <= el.clientWidth)
    ).toBe(true)
    await page.screenshot({
      path: info.outputPath("week-mobile.png"),
      animations: "disabled",
    })
    await dialog.getByRole("radio", { name: "持续分析" }).check()
    await expect(
      dialog.getByRole("combobox", { name: "首次分析范围" })
    ).toHaveValue("7")
    await expect(dialog.getByRole("option", { name: "昨天" })).toHaveCount(0)
    await expect(dialog).not.toContainText("Asia/Shanghai")
    await expect(limit).toHaveValue("50")
    await dialog.getByRole("button", { name: "开始分析" }).click()
    await expect(page.getByRole("button", { name: "暂停" })).toBeVisible()
    expect(creates[0]).toMatchObject({
      interval_minutes: 60,
      days: 7,
      sample_size: 50,
    })
    expect(creates[0]).not.toHaveProperty("period")
    expect(creates[0]).not.toHaveProperty("time_zone")
  })
})

const historyDir = process.env.AIVISION_INSIGHT_HISTORY
for (const { key, title, focus, load } of savedPacks<HistoryPack>(historyDir)) {
  test(`Insights history · ${key} yesterday and last week saved reports`, async ({
    page,
  }, info) => {
    test.setTimeout(60000)
    const pack = load()
    const { history, unexpected } = await openInsights(page, "zh-CN", pack)
    const button = (name: string) =>
      page.getByRole("button", { name, exact: true })
    const capture = (name: string) =>
      page.screenshot({
        path: info.outputPath(pack.key + "-" + name + ".png"),
        animations: "disabled",
      })
    for (const period of ["yesterday", "previous_week"] as const) {
      const entry = pack.periods[period]
      const week = period === "previous_week"
      for (const direction of ["negative", "positive"] as const) {
        const report = entry[direction]
        const negative = direction === "negative"
        expect(report.period).toBe(period)
        expect(report.analyzed).toBeGreaterThan(week ? 300 : 40)
        expect(report.summary).toBe("")
        expect(report.traces).toHaveLength(report.analyzed)
        const date = new Intl.DateTimeFormat("zh-CN", {
          dateStyle: "medium",
          timeZone: report.time_zone,
        })
        const label =
          date.format(report.window_start_ms!) +
          (week ? " – " + date.format(report.window_end_ms! - 1) : "") +
          " · " +
          report.time_zone
        await page
          .getByRole("button")
          .filter({ has: page.getByText(label, { exact: true }) })
          .filter({
            has: page.getByText(negative ? "问题归因" : "成功经验", {
              exact: true,
            }),
          })
          .click()
        await expect(
          page.getByRole("heading", { name: focus, exact: true })
        ).toBeVisible()
        await expect(page.getByText(title, { exact: true })).toBeVisible()
        await expect(page.getByText(label, { exact: true })).toBeVisible()
        await expect(
          page.getByRole("heading", {
            name: "已分析样本概览 · " + report.analyzed + " 条",
          })
        ).toBeVisible()
        const target = report.traces.filter(
          (item) => item.outcome === (negative ? "problem" : "success")
        )
        const groups = new Map<string, number>()
        for (const item of target)
          groups.set(item.category, (groups.get(item.category) ?? 0) + 1)
        const top = Math.max(...groups.values())
        await expect(
          page.getByText("共 " + top + " 条，占", { exact: false })
        ).toBeVisible()
        await checkCalendarChart(
          page,
          period,
          report.time_zone!,
          report.window_start_ms!,
          target.map((item) => item.start_ms)
        )
        await expect(button("分析轨迹")).toHaveCount(negative ? 1 : 0)
        await checkProductCopy(page)
        await capture(period + "-" + direction)
        if (negative) {
          const latest = entry.runs[0]
          const { spans } = latest.trace
          const calls = spans.filter((span) => span.name === "insight.model")
          const reuse = spans.find((span) => span.name === "insight.reuse")
          if (reuse) {
            const reused = Number(reuse.attributes?.["insight.reused_count"])
            const assessmentIds = new Set(
              spans
                .filter((span) => span.name === "insight.assess")
                .map((span) => span.span_id)
            )
            const assessments = calls.filter((span) =>
              assessmentIds.has(span.parent_span_id ?? "")
            )
            expect(assessments).toHaveLength(
              Math.ceil((report.analyzed - reused) / 40)
            )
            expect(calls.length - assessments.length).toBe(
              Math.ceil(target.length / 40)
            )
          } else {
            // Historical exports grouped every sample in the same model call.
            expect(calls).toHaveLength(Math.ceil(report.analyzed / 40))
          }
          await button("分析轨迹").click()
          const panel = page.getByRole("dialog", { name: "分析轨迹" })
          await panel.getByRole("listitem").first().getByRole("button").click()
          if (calls.length > 1) {
            await expect(panel).toContainText(
              "模型调用 " + calls.length + " 次"
            )
            await expect(panel).toContainText("模型累计耗时")
          } else {
            await expect(panel).toContainText("模型调用耗时")
          }
          const step = panel.getByRole("combobox", { name: "执行步骤" })
          const last = calls[calls.length - 1]
          await step.selectOption(last.span_id)
          await expect(step.locator("option:checked")).toHaveText(
            calls.length === 1
              ? "模型调用"
              : "模型调用 · " + calls.length + "/" + calls.length
          )
          await expect(panel.locator("dl")).toContainText(
            String(last.attributes?.["insight.sample_count"])
          )
          await button("时间线").click()
          await expect(
            panel.getByTestId("native-timeline-span").last()
          ).toBeAttached()
          await checkProductCopy(page)
          await capture(period + "-calls")
          await button("关闭").click()
        }
        await button("返回列表").click()
      }
    }
    expect(history.pages).toEqual([1, 1])
    expect(unexpected).toEqual([])
  })
}

test("Insights agent · explicit consent, cited span and recorded review stages", async ({
  page,
}, info) => {
  await page.setViewportSize({ width: 1440, height: 1000 })
  const sample = scenarios.initial[0]
  const span = guideTrace.spans[2].span_id
  const review: Investigation = {
    verdict: "supported",
    category: sample.category,
    subcategory: sample.subcategory,
    finding:
      "客户资料查询超时后，工具没有返回档案，助手也没有拿到可用于答复的技术要求。",
    next_step: "复现这次超时，确认能否从备用资料库读到相同客户的档案。",
    evidence: [
      { trace_id: sample.trace_id, span_id: span, operation: "execute_tool" },
    ],
  }
  const { creates, details, history, unexpected } = await openInsights(
    page,
    "zh-CN",
    undefined,
    review
  )
  history.items = [analysisRun(model, 0, "succeeded", true)]
  const button = (name: string) =>
    page.getByRole("button", { name, exact: true })
  const capture = (name: string, target = page) =>
    target.screenshot({
      path: info.outputPath("agent-" + name + ".png"),
      animations: "disabled",
    })
  const optIn = page.getByRole("checkbox", { name: "智能体深入复核" })
  const record = page.getByRole("checkbox", { name: "记录分析轨迹" })
  await button("新建分析").click()
  await expect(optIn).not.toBeChecked()
  const estimate = page
    .getByRole("dialog")
    .locator('[aria-live="polite"]')
    .filter({ hasText: "模型" })
  await expect(estimate).toContainText("每轮最多发起 2 次模型请求")
  const limit = page.getByRole("combobox", { name: "采样上限" })
  await limit.selectOption("500")
  await optIn.check()
  await expect(estimate).toContainText("每轮最多发起 29 次模型请求")
  await expect(record).not.toBeChecked()
  await expect(optIn).toHaveAccessibleDescription(
    /最多 2 条原始 Trace.*最多额外发起 3 次模型请求，底层重试可能额外计费/
  )
  await page.getByRole("radio", { name: "成功经验" }).check()
  await expect(optIn).not.toBeChecked()
  await optIn.check()
  await page.getByRole("radio", { name: "使用主题" }).check()
  await expect(optIn).toHaveCount(0)
  await expect(estimate).toContainText("最多向模型提交 13 批")
  await expect(estimate).not.toContainText("判定")
  await limit.selectOption("20")
  await page.getByRole("radio", { name: "问题归因" }).check()
  await expect(optIn).not.toBeChecked()
  await record.check()
  await expect(optIn).not.toBeChecked()
  await optIn.check()
  await expect(page.getByRole("dialog")).toContainText(
    "每轮最多发起 5 次模型请求"
  )
  await checkProductCopy(page)
  await capture("consent")
  await button("开始分析").click()
  await checkReportLayout(page, review)
  await capture("report")
  const panel = await openReview(page)
  await expect(panel).toContainText("证据支持")
  expect(creates[0]).toMatchObject({
    direction: "negative",
    investigate: true,
    record_execution: true,
  })
  await expect(panel).toContainText(review.finding)
  await expect(panel).toContainText(review.next_step)
  const evidence = panel.getByRole("link")
  await expect(evidence).toContainText("问题样本 · 工具调用")
  await expect(evidence).toHaveAttribute(
    "title",
    "Trace ID · " + sample.trace_id + " / Span ID · " + span
  )
  await expect(evidence).toContainText(span)
  const url = new URL(await evidence.evaluate((a: HTMLAnchorElement) => a.href))
  expect(Object.fromEntries(url.searchParams)).toMatchObject({
    agent_uuid: guideAgent,
    spaceId: guideSpace,
    source_system: "native",
    traceId: sample.trace_id,
    focus_span: span,
    trace_from: new Date(sample.start_ms - 600000).toISOString(),
    trace_to: new Date(sample.end_ms + 600000).toISOString(),
  })
  await checkProductCopy(page)
  await capture("result")
  const [source] = await Promise.all([
    page.waitForEvent("popup"),
    evidence.click(),
  ])
  try {
    const detail = source.getByTestId("native-trace-detail")
    await expect(detail).toHaveAttribute("data-guide-state", "ready")
    await expect(detail).toHaveAttribute("data-guide-selected", span)
    expect(details[0].searchParams.get("agent_uuid")).toBe(guideAgent)
    await checkProductCopy(source)
    await capture("source", source)
  } finally {
    await source.close()
  }
  await page.keyboard.press("Escape")
  await expect(panel).toBeHidden()
  await expect(button("智能体深入复核")).toBeVisible()
  await button("分析轨迹").click()
  const sheet = page.getByRole("dialog", { name: "分析轨迹" })
  await sheet.getByRole("listitem").getByRole("button").click()
  await expect(sheet).toContainText("模型调用 4 次")
  await expect(sheet).toContainText("模型累计耗时 6.70s")
  const step = sheet.getByRole("combobox", { name: "执行步骤" })
  await step.selectOption("reuse")
  await expect(sheet.locator("dl")).toContainText("已复用判定0")
  for (const name of [
    "匹配对照样本",
    "制定复核计划",
    "查阅原始轨迹",
    "复核证据",
  ])
    await expect(step.getByRole("option", { name })).toHaveCount(1)
  await step.selectOption("pair")
  await expect(sheet.locator("dl")).toContainText("配对数量5")
  await step.selectOption("inspect")
  await expect(sheet.locator("dl")).toContainText("复核轮次1")
  await expect(sheet.locator("dl")).toContainText("读取的 Span 数2")
  await checkProductCopy(page)
  await capture("inspection")
  await button("关闭").click()
  await button("重新分析").click()
  await expect(optIn).not.toBeChecked()
  await expect(record).not.toBeChecked()
  expect(unexpected).toEqual([])
})

for (const [locale, verdict] of [
  ["en-US", "contradicted"],
  ["ja-JP", "inconclusive"],
] as const) {
  test(`Insights agent · ${locale} continuous review without recording`, async ({
    page,
  }, info) => {
    const sample = scenarios.initial[1]
    const review: Investigation = {
      verdict,
      category: sample.category,
      subcategory: sample.subcategory,
      finding:
        verdict === "contradicted"
          ? "The trace shows a retry against the same source. It does not show a switch to a backup."
          : "検索結果だけでは、別の情報源に切り替えたかどうかを確認できません。",
      next_step:
        verdict === "contradicted"
          ? "Compare the source names in both requests."
          : "両方のリクエストで参照した情報源を確認してください。",
      evidence: [
        {
          trace_id: sample.trace_id,
          span_id: "aaaaaaaaaaaaaaaa",
          operation: locale === "en-US" ? "future_operation" : undefined,
        },
      ],
    }
    const { creates, history } = await openInsights(
      page,
      locale,
      undefined,
      review
    )
    const label = (key: string) => uiText(locale, "insights." + key)
    await page.getByRole("button", { name: label("create") }).click()
    await page
      .getByRole("radio", { name: label("directions.positive") })
      .check()
    await page.getByRole("radio", { name: label("continuous") }).check()
    const opt = page.getByRole("checkbox", { name: label("review.title") })
    await expect(opt).not.toBeChecked()
    await opt.check()
    await expect(
      page.getByText(label("review.recurring"), { exact: false })
    ).toBeVisible()
    await page.getByRole("button", { name: label("run") }).click()
    await page.setViewportSize({ width: 390, height: 844 })
    await checkReportLayout(page, review, locale)
    await expect(
      page.getByRole("button", { name: label("runs.title") })
    ).toHaveCount(0)
    const panel = await openReview(page, locale)
    await expect(panel).toContainText(label("review." + verdict))
    await expect(panel).toContainText(label("review.latest"))
    await expect(panel.getByRole("link")).toContainText(
      label("outcomes.success") + " · " + label("runs.step")
    )
    expect(creates[0]).toMatchObject({
      direction: "positive",
      investigate: true,
      record_execution: false,
      interval_minutes: 60,
    })
    expect(history.pages).toEqual([])
    expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(
      true
    )
    await checkProductCopy(page)
    await page.screenshot({
      path: info.outputPath("agent-mobile-" + locale + ".png"),
      animations: "disabled",
    })
    await page.keyboard.press("Escape")
    await expect(panel).toBeHidden()
    await expect(
      page.getByRole("button", { name: label("review.title") })
    ).toBeVisible()
  })
}

test("Insights agent · missing review keeps the ordinary report usable", async ({
  page,
}) => {
  const { creates } = await openInsights(page)
  await page.getByRole("button", { name: "新建分析" }).click()
  await page.getByRole("checkbox", { name: "智能体深入复核" }).check()
  await page.getByRole("button", { name: "开始分析" }).click()
  const empty = page.getByText(uiText("zh-CN", "insights.review.empty"))
  await expect(empty).toBeVisible()
  expect(creates[0].investigate).toBe(true)
  await expect(
    page.getByRole("button", { name: "智能体深入复核" })
  ).toHaveCount(0)
  await checkCharts(page)
  const lastTopic = page.locator("button[aria-expanded]").filter({
    has: page.getByText(scenarios.negative.categories.at(-1)!.name, {
      exact: true,
    }),
  })
  await expect(lastTopic).toBeVisible()
  expect((await empty.boundingBox())!.y).toBeGreaterThan(
    (await lastTopic.boundingBox())!.y
  )
  await page.getByRole("button", { name: /^证据不足/ }).click()
  await expect(
    page.getByText(
      scenarios.initial.find((row) => row.outcome === "unknown")!.reason
    )
  ).toBeVisible()
})

const agentDir = process.env.AIVISION_INSIGHT_AGENT
if (agentDir) {
  const openSavedReport = async (page: Page) => {
    const saved = JSON.parse(
      readFileSync(join(agentDir, "agent.json"), "utf8")
    ) as {
      detail: { data: Report }
      run: { data: { items: AnalysisRun[] } }
    }
    const detail = saved.detail.data
    const runs = saved.run.data.items
    const review = detail.investigation
    if (!review?.verdict) throw new Error("Missing saved investigation")
    const { history, unexpected } = await openInsights(page, "zh-CN", {
      title: "洞察复核示例",
      detail,
      details: {},
      runs,
    })
    await page
      .getByRole("button")
      .filter({ has: page.getByText(detail.question, { exact: true }) })
      .click()
    await checkReportLayout(page, review)
    return { detail, runs, review, history, unexpected }
  }

  test("Insights agent · selecting a G2 segment focuses the trend and report rows", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1366, height: 768 })
    const { detail } = await openSavedReport(page)
    const problems = detail.traces.filter((row) => row.outcome === "problem")
    const distribution = page.getByTestId("insight-distribution")
    const canvas = distribution.locator("canvas:visible").first()
    const { width, height } = (await canvas.boundingBox())!
    // The saved report's largest group occupies the right side of the ring.
    const position = { x: Math.round(width * 0.9), y: Math.round(height * 0.5) }
    await canvas.hover({ position })
    const tooltip = distribution.getByRole("tooltip")
    const topic = "退款金额有误"
    await expect(tooltip).toContainText(topic)
    const legend = distribution.getByRole("button", {
      name: uiText("zh-CN", "insights.focus").replace("{{name}}", topic),
    })
    const row = page.getByRole("button", { name: new RegExp("^" + topic) })
    const total = () =>
      page
        .getByTestId("insight-trend")
        .locator("tbody td")
        .evaluateAll((cells) =>
          cells.reduce((sum, cell) => sum + Number(cell.textContent), 0)
        )
    expect(await total()).toBe(problems.length)
    await canvas.click({ position })
    await expect(legend).toHaveAttribute("aria-pressed", "true")
    await expect(row).toHaveAttribute("aria-expanded", "true")
    expect(await total()).toBe(
      problems.filter((row) => row.category === topic).length
    )
    await page.mouse.move(0, 0)
    await expect(
      page.getByTestId("insight-trend").getByRole("heading")
    ).toContainText(topic)
    await checkCharts(page, true)
    await page.screenshot({
      path: join(agentDir, "agent-focus.png"),
      animations: "disabled",
    })
    await legend.click()
    await expect(row).toHaveAttribute("aria-expanded", "false")
    expect(await total()).toBe(problems.length)
  })

  for (const [name, theme, width, height] of [
    ["dark", "dark", 1440, 960],
    ["mobile", "light", 390, 844],
  ] as const) {
    test(`Insights agent · ${name} report shows charts before opening review`, async ({
      page,
    }) => {
      await page.setViewportSize({ width, height })
      await page.addInitScript(
        (value) => localStorage.setItem("theme", value),
        theme
      )
      const { history, unexpected } = await openSavedReport(page)
      await expect(page.locator("html")).toHaveClass(new RegExp(theme))
      await page.screenshot({
        path: join(agentDir, "agent-report-" + name + ".png"),
        animations: "disabled",
      })
      expect(history.pages).toEqual([])
      expect(unexpected).toEqual([])
    })
  }

  test("Insights agent · replay the Django comparison and two review rounds", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 1050 })
    const { detail, runs, review, history, unexpected } =
      await openSavedReport(page)
    const referenced = new Set(review.evidence.map((item) => item.trace_id))
    expect(referenced.size).toBe(2)
    const target = detail.traces.find(
      (item) =>
        item.category === review.category &&
        item.subcategory === review.subcategory &&
        referenced.has(item.trace_id) &&
        referenced.has(item.comparison_id)
    )!
    const opposite = detail.traces.find(
      (row) => row.trace_id === target.comparison_id
    )!
    const capture = async (name: string) => {
      await checkProductCopy(page)
      await page.screenshot({
        path: join(agentDir, "agent-" + name + ".png"),
        animations: "disabled",
      })
    }
    const label = (key: string) => uiText("zh-CN", "insights." + key)
    await capture("report")
    const panel = await openReview(page)
    await expect(panel).toContainText(label("review." + review.verdict))
    await expect(panel).toContainText(review.finding)
    await expect(panel).toContainText(review.next_step)
    for (const { trace_id, span_id, operation } of review.evidence) {
      const link = panel.locator(
        'a[href*="traceId=' +
          trace_id +
          '"][href*="focus_span=' +
          span_id +
          '"]'
      )
      await expect(link).toContainText(span_id)
      const outcome =
        trace_id === target.trace_id ? target.outcome : opposite.outcome
      await expect(link).toContainText(label("outcomes." + outcome))
      if (operation === "execute_tool")
        await expect(link).toContainText("工具调用")
      if (operation === "chat") await expect(link).toContainText("模型答复")
      if (operation === "invoke_agent")
        await expect(link).toContainText("智能体调用")
      await expect(link).toHaveAttribute(
        "title",
        "Trace ID · " + trace_id + " / Span ID · " + span_id
      )
      await expect(link).toHaveAttribute("href", /source_system=native/)
    }
    await capture("review")
    await page.keyboard.press("Escape")
    await expect(panel).toBeHidden()
    await checkReportLayout(page, review)
    const row = (name: string) =>
      page.locator("button[aria-expanded]").filter({
        has: page.getByText(name, { exact: true }),
      })
    await row(target.category).click()
    await row(
      label(detail.direction === "negative" ? "cause" : "practiceName").replace(
        "{{name}}",
        target.subcategory
      )
    ).click()
    const pair = page
      .getByRole("listitem")
      .filter({ hasText: target.reason })
      .filter({ hasText: opposite.reason })
    await expect(pair).toContainText(label("comparison." + opposite.outcome))
    await pair.evaluate((el) => el.scrollIntoView({ block: "center" }))
    await expect(pair).toBeInViewport()
    await capture("comparison")
    await page.getByRole("button", { name: "分析轨迹", exact: true }).click()
    const sheet = page.getByRole("dialog", { name: "分析轨迹" })
    await sheet.getByRole("listitem").first().getByRole("button").click()
    const spans = runs[0].trace.spans
    const calls = spans.filter((item) => item.name === "insight.model")
    expect(calls.length).toBeGreaterThanOrEqual(4)
    await expect(sheet).toContainText("模型调用 " + calls.length + " 次")
    const steps = sheet.getByRole("combobox", { name: "执行步骤" })
    for (const [name, count] of [
      ["匹配对照样本", 1],
      ["制定复核计划", 1],
      ["查阅原始轨迹", 2],
      ["复核证据", 2],
    ] as const)
      await expect(steps.getByRole("option", { name })).toHaveCount(count)
    const pairing = spans.find((item) => item.name === "insight.pair")!
    await steps.selectOption(pairing.span_id)
    const pairs = pairing.attributes?.["insight.pair_count"]
    expect(pairs).toBeGreaterThan(0)
    await expect(sheet.locator("dl")).toContainText("配对数量" + pairs)
    await expect(
      sheet.locator(`[data-span-id="${pairing.span_id}"]`)
    ).toBeInViewport({ ratio: 0.9 })
    await capture("pair")
    const second = spans.find(
      (item) =>
        item.name === "insight.inspect" &&
        item.attributes?.["insight.round"] === 2
    )!
    await steps.selectOption(second.span_id)
    await expect(sheet.locator("dl")).toContainText("复核轮次2")
    await expect(sheet.locator("dl")).toContainText(
      "读取的 Span 数" + second.attributes?.["insight.span_count"]
    )
    const selected = sheet.locator(`[data-span-id="${second.span_id}"]`)
    await expect(selected).toBeInViewport({ ratio: 0.9 })
    await capture("workflow")
    await sheet.getByRole("button", { name: "时间线" }).click()
    await expect(
      sheet.getByTestId("native-timeline-span").last()
    ).toBeAttached()
    await expect(selected).toBeInViewport({ ratio: 0.9 })
    await capture("timeline")
    expect(history.pages).toEqual([1])
    expect(unexpected).toEqual([])
  })
}
