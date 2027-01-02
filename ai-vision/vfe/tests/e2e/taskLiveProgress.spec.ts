import { mkdirSync } from "node:fs"
import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare } from "./traceLabs.fixtures"

const SCREENSHOT_DIR = "/tmp/ai-vision-674"
const NOW = "2026-12-01T01:00:00.000Z"

test.use({ timezoneId: "America/Los_Angeles" })

const job = {
  uuid: "job-eval-674",
  space_uuid: "space-a",
  agent_uuid: "agent",
  name: "Nightly Trace Quality Eval",
  description: "100-trace evaluation across 3 diagnosers",
  trigger_type: "manual",
  schedule_cron: null,
  status: "enabled",
  dataset_uuid: "dataset-a",
  diagnoser_uuids: ["dg-rule", "dg-llm-fast", "dg-llm-slow"],
  spec: {},
  gmt_create: NOW,
  gmt_modified: NOW,
  creator: "reviewer",
  modifier: "reviewer",
}

function baseTask(overrides: Record<string, unknown> = {}) {
  return {
    uuid: "task-674-live",
    job_uuid: job.uuid,
    status: "running",
    worker: "worker-01/10.0.0.11",
    scheduled_at: "2026-12-01T00:58:00.000Z",
    started_at: "2026-12-01T00:58:05.000Z",
    finished_at: null,
    attempt: 1,
    msg: "",
    stats: null,
    progress: null,
    gmt_create: "2026-12-01T00:58:00.000Z",
    gmt_modified: NOW,
    ...overrides,
  }
}

function slowTraceRetrievalProgress(attempt = 1, sequence = 3) {
  return {
    attempt,
    sequence,
    phase: "hydrating_traces",
    started_at: "2026-12-01T00:58:05.000Z",
    updated_at: "2026-12-01T00:59:58.000Z",
    stale: false,
    stale_after_sec: 60,
    samples: { total: 100, completed: 42, in_progress: 10, failed: 0 },
    checks: {
      total: 300,
      completed: 126,
      evaluated: 120,
      skipped: 6,
      failed: 0,
      in_progress: 0,
    },
    timing: {
      wall_elapsed_ms: 48_200,
      cumulative_work_ms: 51_400,
      parallelism_ratio: 1.07,
    },
    throughput: {
      window_sec: 30,
      samples_per_sec: 0.88,
      checks_per_sec: 2.64,
    },
    stages: [
      {
        stage: "trace_retrieval",
        wall_ms: 41_800,
        cumulative_ms: 41_800,
        count: 6,
        avg_ms: 6_966.7,
        max_ms: 9_400,
        share_pct: 86.7,
        active: true,
      },
      {
        stage: "pre_evaluation",
        wall_ms: 140,
        cumulative_ms: 140,
        count: 42,
        avg_ms: 3.3,
        max_ms: 9,
        share_pct: 0.3,
        active: false,
      },
      {
        stage: "trace_projection",
        wall_ms: 460,
        cumulative_ms: 460,
        count: 42,
        avg_ms: 11.0,
        max_ms: 28,
        share_pct: 1.0,
        active: false,
      },
      {
        stage: "evaluator_execution",
        wall_ms: 5_400,
        cumulative_ms: 8_600,
        count: 120,
        avg_ms: 71.7,
        max_ms: 260,
        share_pct: 11.2,
        active: false,
      },
      {
        stage: "record_persistence",
        wall_ms: 400,
        cumulative_ms: 400,
        count: 120,
        avg_ms: 3.3,
        max_ms: 18,
        share_pct: 0.8,
        active: false,
      },
    ],
    evaluators: [
      {
        diagnoser_uuid: "dg-rule",
        name: "Tool Success",
        mode: "rule",
        model_name: null,
        completed: 42,
        skipped: 0,
        failed: 0,
        in_progress: 0,
        cumulative_ms: 220,
        avg_ms: 5.2,
        max_ms: 15,
        share_pct: 2.6,
      },
      {
        diagnoser_uuid: "dg-llm-fast",
        name: "Fast LLM Judge",
        mode: "llm",
        model_name: "fast-judge-v1",
        completed: 42,
        skipped: 6,
        failed: 0,
        in_progress: 0,
        cumulative_ms: 4_120,
        avg_ms: 98.1,
        max_ms: 240,
        share_pct: 47.9,
      },
      {
        diagnoser_uuid: "dg-llm-slow",
        name: "Deep Reasoning Judge",
        mode: "llm",
        model_name: "deep-reasoner-70b",
        completed: 42,
        skipped: 0,
        failed: 0,
        in_progress: 0,
        cumulative_ms: 4_260,
        avg_ms: 101.4,
        max_ms: 260,
        share_pct: 49.5,
      },
    ],
    bottleneck: {
      kind: "stage",
      stage: "trace_retrieval",
      diagnoser_uuid: null,
      label: "trace_retrieval",
      mode: null,
      model_name: null,
      elapsed_ms: 41_800,
      share_pct: 86.7,
      stage_share_pct: 86.7,
    },
  }
}

function slowLlmJudgeProgress(attempt = 1, sequence = 5) {
  return {
    attempt,
    sequence,
    phase: "evaluating",
    started_at: "2026-12-01T00:58:05.000Z",
    updated_at: "2026-12-01T00:59:59.000Z",
    stale: false,
    stale_after_sec: 60,
    samples: { total: 100, completed: 42, in_progress: 1, failed: 0 },
    checks: {
      total: 300,
      completed: 126,
      evaluated: 118,
      skipped: 6,
      failed: 2,
      in_progress: 2,
    },
    timing: {
      wall_elapsed_ms: 36_400,
      cumulative_work_ms: 78_900,
      parallelism_ratio: 2.17,
    },
    throughput: {
      window_sec: 30,
      samples_per_sec: 1.15,
      checks_per_sec: 3.45,
    },
    stages: [
      {
        stage: "trace_retrieval",
        wall_ms: 1_800,
        cumulative_ms: 1_800,
        count: 6,
        avg_ms: 300.0,
        max_ms: 410,
        share_pct: 4.9,
        active: false,
      },
      {
        stage: "pre_evaluation",
        wall_ms: 130,
        cumulative_ms: 130,
        count: 42,
        avg_ms: 3.1,
        max_ms: 8,
        share_pct: 0.4,
        active: false,
      },
      {
        stage: "trace_projection",
        wall_ms: 420,
        cumulative_ms: 420,
        count: 42,
        avg_ms: 10.0,
        max_ms: 24,
        share_pct: 1.2,
        active: false,
      },
      {
        stage: "evaluator_execution",
        wall_ms: 33_650,
        cumulative_ms: 76_150,
        count: 126,
        avg_ms: 604.4,
        max_ms: 3_420,
        share_pct: 92.4,
        active: true,
      },
      {
        stage: "record_persistence",
        wall_ms: 400,
        cumulative_ms: 400,
        count: 120,
        avg_ms: 3.3,
        max_ms: 15,
        share_pct: 1.1,
        active: false,
      },
    ],
    evaluators: [
      {
        diagnoser_uuid: "dg-rule",
        name: "Tool Success",
        mode: "rule",
        model_name: null,
        completed: 42,
        skipped: 0,
        failed: 0,
        in_progress: 0,
        cumulative_ms: 210,
        avg_ms: 5.0,
        max_ms: 14,
        share_pct: 0.3,
      },
      {
        diagnoser_uuid: "dg-llm-fast",
        name: "Fast LLM Judge",
        mode: "llm",
        model_name: "fast-judge-v1",
        completed: 42,
        skipped: 6,
        failed: 0,
        in_progress: 1,
        cumulative_ms: 5_240,
        avg_ms: 124.8,
        max_ms: 310,
        share_pct: 6.9,
      },
      {
        diagnoser_uuid: "dg-llm-slow",
        name: "Deep Reasoning Judge",
        mode: "llm",
        model_name: "deep-reasoner-70b",
        completed: 42,
        skipped: 0,
        failed: 2,
        in_progress: 1,
        cumulative_ms: 70_700,
        avg_ms: 1_683.3,
        max_ms: 3_420,
        share_pct: 92.8,
      },
    ],
    bottleneck: {
      kind: "evaluator",
      stage: "evaluator_execution",
      diagnoser_uuid: "dg-llm-slow",
      label: "Deep Reasoning Judge",
      mode: "llm",
      model_name: "deep-reasoner-70b",
      elapsed_ms: 70_700,
      share_pct: 92.8,
      stage_share_pct: 92.4,
    },
  }
}

async function mountJobsPage(
  page: Page,
  {
    tasks,
    onGetTask,
    locale = "en-US",
  }: {
    tasks: Array<ReturnType<typeof baseTask>>
    onGetTask?: (
      uuid: string
    ) => { status?: number; body: Record<string, unknown> } | undefined
    locale?: "en-US" | "zh-CN" | "ja-JP"
  }
) {
  await page.clock.setFixedTime(new Date(NOW))
  await prepare(page)
  await page.addInitScript((lang) => {
    window.localStorage.setItem("language", lang)
  }, locale)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/spaces/space-a/diagnose/**", async (route) => {
    const { pathname } = new URL(route.request().url())
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (pathname.endsWith("/jobs")) {
      return ok({ items: [job], total: 1 })
    }
    if (pathname.endsWith("/tasks")) {
      return ok({ items: tasks, total: tasks.length })
    }
    const match = tasks.find((task) => pathname.endsWith("/tasks/" + task.uuid))
    if (match) {
      const override = onGetTask?.(match.uuid)
      if (override) {
        if (override.status && override.status >= 400) {
          return route.fulfill({
            status: override.status,
            json: override.body,
          })
        }
        return ok(override.body)
      }
      return ok(match)
    }
    return ok({ items: [], total: 0 })
  })
  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent")
  await page
    .getByRole("row")
    .filter({ hasText: job.name })
    .locator("button")
    .filter({ has: page.locator(".lucide-history") })
    .click()
}

test("captures before, slow trace retrieval, slow LLM judge, and stale progress states", async ({
  page,
}) => {
  mkdirSync(SCREENSHOT_DIR, { recursive: true })

  const tasks = [
    baseTask({
      uuid: "t-before",
      status: "running",
      progress: null,
    }),
    baseTask({
      uuid: "t-slow-trace",
      status: "running",
      progress: slowTraceRetrievalProgress(),
    }),
    baseTask({
      uuid: "t-slow-llm",
      status: "running",
      progress: slowLlmJudgeProgress(),
    }),
    baseTask({
      uuid: "t-stale",
      status: "running",
      attempt: 2,
      scheduled_at: "2026-12-01T00:54:00.000Z",
      started_at: "2026-12-01T00:54:05.000Z",
      gmt_create: "2026-12-01T00:54:00.000Z",
      progress: {
        ...slowLlmJudgeProgress(2, 4),
        started_at: "2026-12-01T00:54:05.000Z",
        updated_at: "2026-12-01T00:57:30.000Z",
        stale: true,
      },
    }),
  ]

  await mountJobsPage(page, { tasks, locale: "en-US" })
  const history = page.getByRole("dialog", {
    name: "Execution History",
    exact: true,
  })
  await expect(history.getByText("t-before", { exact: true })).toBeVisible()
  await expect(history.getByText("42/100").first()).toBeVisible()

  // 1. Before screenshot: running task without live progress.
  await history.getByText("t-before", { exact: true }).click()
  const detail = page.getByRole("dialog", { name: "Task Detail", exact: true })
  await expect(detail.getByText("worker-01/10.0.0.11")).toBeVisible()
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/before.png`,
    animations: "disabled",
  })
  await detail
    .getByRole("button", { name: "Close", exact: true })
    .first()
    .click()

  // 2. Slow Trace retrieval screenshot & assertions.
  await history.getByText("t-slow-trace", { exact: true }).click()
  await expect(
    detail.locator('[data-progress-bottleneck="stage"]')
  ).toBeVisible()
  await expect(
    detail.locator('[data-bottleneck-stage="trace_retrieval"]')
  ).toBeVisible()
  await expect(detail.getByText("42 / 100")).toBeVisible()
  await expect(detail.getByText("126 / 300")).toBeVisible()
  await expect(detail.getByText("Wall: 48.2 s")).toBeVisible()
  await expect(detail.getByText("Work: 51.4 s")).toBeVisible()
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/slow-trace-retrieval.png`,
    animations: "disabled",
  })
  await detail
    .getByRole("button", { name: "Close", exact: true })
    .first()
    .click()

  // 3. Slow LLM judge screenshot & assertions (identical 100 samples / 300 checks).
  await history.getByText("t-slow-llm", { exact: true }).click()
  await expect(
    detail.locator('[data-progress-bottleneck="evaluator"]')
  ).toBeVisible()
  await expect(
    detail.locator('[data-bottleneck-evaluator="dg-llm-slow"]')
  ).toBeVisible()
  await expect(detail.locator("[data-evaluator-row]").first()).toHaveAttribute(
    "data-evaluator-row",
    "dg-llm-slow"
  )
  await expect(detail.getByText("Wall: 36.4 s")).toBeVisible()
  await expect(detail.getByText("Work: 1m 19s")).toBeVisible()
  await expect(detail.getByText("deep-reasoner-70b").first()).toBeVisible()
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/slow-llm-judge.png`,
    animations: "disabled",
  })
  await detail
    .getByRole("button", { name: "Close", exact: true })
    .first()
    .click()

  // 4. Stale progress screenshot & assertions.
  await history.getByText("t-stale", { exact: true }).click()
  await expect(detail.locator('[data-progress-stale="true"]')).toBeVisible()
  await expect(detail.getByText("Attempt #2")).toBeVisible()
  await expect(
    detail.getByText(/No progress update has been received/)
  ).toBeVisible()
  await page.screenshot({
    path: `${SCREENSHOT_DIR}/stale-progress.png`,
    animations: "disabled",
  })
})

test("handles reconnection, ignores stale attempts, and finishes with final stats", async ({
  page,
}) => {
  const taskId = "t-reconnect"
  let pollCount = 0
  const initialTask = baseTask({
    uuid: taskId,
    attempt: 2,
    progress: slowLlmJudgeProgress(2, 3),
  })
  const responses: Array<{ status?: number; body: Record<string, unknown> }> = [
    { body: initialTask },
    { status: 503, body: { code: 5000, message: "Temporary outage" } },
    // Stale attempt 1 arriving after reconnect MUST be ignored.
    {
      body: baseTask({
        uuid: taskId,
        attempt: 1,
        progress: slowTraceRetrievalProgress(1, 99),
      }),
    },
    // Fresh attempt 2 terminal completion arrives and settles cleanly.
    {
      body: baseTask({
        uuid: taskId,
        status: "succeeded",
        attempt: 2,
        finished_at: "2026-12-01T01:00:05.000Z",
        progress: {
          ...slowLlmJudgeProgress(2, 8),
          phase: "completed",
          samples: { total: 100, completed: 100, in_progress: 0, failed: 0 },
          checks: {
            total: 300,
            completed: 300,
            evaluated: 294,
            skipped: 6,
            failed: 0,
            in_progress: 0,
          },
        },
        stats: {
          source: { total: 100, invalid: 0, projection_failed: 0 },
          diagnosers: {},
        },
      }),
    },
  ]

  await mountJobsPage(page, {
    tasks: [initialTask],
    onGetTask: () => {
      const idx = Math.min(pollCount, responses.length - 1)
      pollCount += 1
      return responses[idx]
    },
  })

  const history = page.getByRole("dialog", {
    name: "Execution History",
    exact: true,
  })
  await history.getByText(taskId, { exact: true }).click()
  const detail = page.getByRole("dialog", { name: "Task Detail", exact: true })
  await expect(detail.getByText("Attempt #2")).toBeVisible()
  await expect(
    detail.locator(
      '[data-live-progress-attempt="2"][data-live-progress-sequence="3"]'
    )
  ).toBeVisible()

  // Trigger poll 2 (503 error) -> reconnecting notice shown while preserving snapshot.
  await page.clock.fastForward(2_100)
  await expect(
    detail.getByText(/Connection interrupted while polling live progress/)
  ).toBeVisible()
  await expect(detail.getByText("Attempt #2")).toBeVisible()

  // Click Retry -> receives stale attempt 1 response, which MUST be ignored.
  await detail.getByRole("button", { name: "Retry", exact: true }).click()
  await expect(detail.getByText("Attempt #2")).toBeVisible()
  await expect(
    detail.locator(
      '[data-live-progress-attempt="2"][data-live-progress-sequence="3"]'
    )
  ).toBeVisible()
  await expect(detail.getByText("Attempt #1")).toHaveCount(0)

  // Next poll receives attempt 2 terminal completion -> shows final timing + stats.
  await page.clock.fastForward(2_100)
  await expect(detail.getByText("Execution Timing Breakdown")).toBeVisible()
  await expect(detail.getByText("100 / 100")).toBeVisible()
  await expect(detail.getByText("300 / 300")).toBeVisible()
})

for (const [locale, expectedHeading, expectedStale] of [
  ["zh-CN", "实时执行进度", "进度停滞"],
  ["ja-JP", "リアルタイム実行進捗", "進捗停滞"],
] as const) {
  test(`renders localized live progress UI cleanly in ${locale}`, async ({
    page,
  }) => {
    const localizedTask = baseTask({
      uuid: `task-${locale}`,
      attempt: 2,
      progress: {
        ...slowLlmJudgeProgress(2, 4),
        stale: true,
      },
    })
    await mountJobsPage(page, { tasks: [localizedTask], locale })
    await page.getByText(`task-${locale}`, { exact: true }).click()
    await expect(page.getByText(expectedHeading)).toBeVisible()
    await expect(page.getByText(expectedStale).first()).toBeVisible()
    await expect(page.getByText("deep-reasoner-70b").first()).toBeVisible()
  })
}
