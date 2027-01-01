import { expect, test, type Page } from "@playwright/test"
import type { TaskDTO, TaskProgress } from "../../src/components/diagnose/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const started = "2026-12-31T18:00:00+08:00"
const updated = "2026-12-31T18:00:40+08:00"
const job = {
  uuid: "job-support-quality",
  space_uuid: "space-a",
  agent_uuid: "agent",
  name: "Support response quality",
  status: "enabled",
  trigger_type: "manual",
  dataset_uuid: "ds-support",
  diagnoser_uuids: ["dg-relevance", "dg-accuracy", "dg-clarity"],
  spec: {},
  gmt_create: started,
  gmt_modified: started,
}
const progress: TaskProgress = {
  attempt: 1,
  sequence: 20,
  updated_at: updated,
  completed_samples: 42,
  total_samples: 100,
  completed_checks: 128,
  total_checks: 300,
  recent_window_ms: 30000,
  samples_per_second: 1.2,
  checks_per_second: 3.6,
  elapsed_ms: 40000,
  stage: "evaluation",
  stage_ms: {
    preparing: 50,
    trace_query: 1200,
    selection: 70,
    pre_evaluate: 60,
    hydration: 2000,
    projection: 140,
    evaluation: 36200,
    recording: 280,
  },
  cumulative_work_ms: 61900,
  evaluators: [
    {
      diagnoser_uuid: "dg-relevance",
      mode: "llm",
      work_ms: 15300,
      active_ms: null,
    },
    {
      diagnoser_uuid: "dg-accuracy",
      mode: "llm",
      work_ms: 34100,
      active_ms: 6800,
    },
    {
      diagnoser_uuid: "dg-clarity",
      mode: "llm",
      work_ms: 12500,
      active_ms: null,
    },
  ],
}

function running(): TaskDTO {
  return {
    uuid: "task-quality-evaluation",
    job_uuid: job.uuid,
    status: "running",
    worker: "worker-01",
    scheduled_at: started,
    started_at: started,
    finished_at: null,
    attempt: 1,
    msg: "",
    stats: null,
    definition_source: "task_snapshot",
    diagnoser_definitions: Object.fromEntries(
      job.diagnoser_uuids.map((uuid, index) => [
        uuid,
        {
          uuid,
          name: ["Response relevance", "Factual accuracy", "Clarity"][index],
          weight: 1,
        },
      ])
    ),
    gmt_create: started,
    gmt_modified: started,
    progress,
  }
}

test.use({
  timezoneId: "Asia/Shanghai",
  viewport: { width: 1440, height: 1000 },
})

async function openTask(page: Page, task = running(), language = "en-US") {
  await page.clock.install({ time: new Date(started) })
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
  const state = { task, status: 200, reads: 0, upstreamError: false }
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/spaces/space-a/diagnose/**", (route) => {
    const path = new URL(route.request().url()).pathname
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    if (path.endsWith("/jobs")) return ok({ items: [job], total: 1 })
    if (path.endsWith("/tasks")) return ok({ items: [task], total: 1 })
    if (path.endsWith("/tasks/" + task.uuid)) {
      state.reads++
      if (state.status !== 200) {
        return route.fulfill({
          status: state.status,
          headers: state.status === 429 ? { "Retry-After": "30" } : {},
          json: {
            code: state.status === 400 ? 5001 : state.status,
            message: "AgentLens request failed",
            data: state.upstreamError
              ? { agentlens_code: "invalid_request", http_status: 400 }
              : null,
          },
        })
      }
      return ok(state.task)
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
  const history = page.getByRole("dialog", {
    name: uiText(language, "diagnose.job.executionHistory"),
    exact: true,
  })
  await page.clock.setSystemTime(new Date(updated))
  await history
    .getByRole("row")
    .filter({ hasText: task.uuid.slice(0, 12) })
    .getByRole("button")
    .click()
  const dialog = page.getByRole("dialog", {
    name: uiText(language, "diagnose.job.task.title"),
    exact: true,
  })
  await expect(dialog.getByText("worker-01")).toBeVisible()
  await page.mouse.move(5, 5)
  const panel = dialog.getByRole("region", {
    name: uiText(language, "diagnose.job.task.progress.title"),
  })
  const poll = async (delay = 3000) => {
    const response = page.waitForResponse("**/diagnose/tasks/" + task.uuid)
    await page.clock.fastForward(delay)
    await (await response).finished()
  }
  return { dialog, panel, state, poll }
}

test("progress ages offline, reconnects to a new attempt and yields to final statistics", async ({
  page,
}, info) => {
  const { panel, dialog, state, poll } = await openTask(page)
  const samples = panel.getByRole("progressbar", { name: "Completed samples" })
  await expect(samples).toHaveJSProperty("value", 42)
  await expect(samples).toHaveJSProperty("max", 100)
  await expect(panel).toContainText("128 / 300")
  await expect(panel).toContainText("1.2 samples/s")
  await expect(panel).toContainText("3.6 checks/s")
  await expect(panel.locator("time")).toHaveAttribute("datetime", updated)
  await expect(panel.locator('[aria-current="step"]')).toContainText(
    "Evaluation"
  )
  await expect(
    panel.getByRole("listitem").filter({ hasText: "Factual accuracy" })
  ).toContainText("In progress for 6.8 s")
  await expect(panel).toContainText("40.0 s")
  await expect(panel).toContainText("1.0 min")
  const capture = (name: string) =>
    page.screenshot({ path: info.outputPath(name), animations: "disabled" })
  await capture("after.png")
  await page.clock.fastForward(1000)
  expect(state.reads).toBe(1)
  await page.context().setOffline(true)
  await expect.poll(() => page.evaluate(() => navigator.onLine)).toBe(false)
  await page.clock.fastForward(9500)
  await expect(dialog).toContainText("Retrying automatically")
  await expect(panel).toContainText("Progress may be stale")
  await expect(samples).toHaveJSProperty("value", 42)
  await capture("offline-stale.png")

  state.task = {
    ...running(),
    attempt: 2,
    worker: "worker-02",
    started_at: "2026-12-31T18:00:48+08:00",
    progress: null,
  }
  await page.context().setOffline(false)
  await expect(dialog.getByText("worker-02")).toBeVisible()
  await expect(panel).toContainText("Waiting for the first progress update")
  await expect(samples).toHaveCount(0)
  const restarted = {
    ...state.task,
    progress: {
      ...progress,
      attempt: 2,
      sequence: 2,
      updated_at: "2026-12-31T18:00:54+08:00",
      completed_samples: 0,
      completed_checks: 0,
      elapsed_ms: 6000,
      stage: "hydration" as const,
      stage_ms: { trace_query: 200, hydration: 5800 },
      cumulative_work_ms: 0,
      samples_per_second: 0,
      checks_per_second: 0,
      recent_window_ms: 6000,
      evaluators: progress.evaluators.map((e) => ({
        ...e,
        work_ms: 0,
        active_ms: null,
      })),
    },
  }
  state.task = restarted
  await poll()
  await expect(samples).toHaveJSProperty("value", 0)
  await expect(panel.locator('[aria-current="step"]')).toContainText(
    "Full Trace retrieval"
  )
  await expect(panel).not.toContainText("Progress may be stale")
  await capture("retry-retrieval.png")
  state.task = { ...running(), status: "succeeded" }
  await poll()
  await expect(dialog.getByText("worker-02")).toBeVisible()
  state.task = {
    ...restarted,
    progress: { ...progress, attempt: 2, sequence: 1 },
  }
  await poll()
  await expect(samples).toHaveJSProperty("value", 0)
  state.task = { ...restarted, progress }
  await poll()
  await expect(samples).toHaveJSProperty("value", 0)
  state.task = {
    ...restarted,
    status: "succeeded",
    finished_at: "2026-12-31T18:01:03+08:00",
    stats: {
      schema_version: 3,
      source: { total: 100 },
      diagnosers: Object.fromEntries(
        job.diagnoser_uuids.map((uuid) => [
          uuid,
          { quality: { total: 100, good: 95, bad: 5, failed: 0 } },
        ])
      ),
    },
  }
  await poll()
  await expect(panel).toHaveCount(0)
  await expect(dialog).toContainText("Selected 100 Traces")
  await expect(dialog).toContainText("Evaluated 300 / 300 checks")
  await capture("final.png")
  const reads = state.reads
  await page.clock.fastForward(30_000)
  expect(state.reads).toBe(reads)
})

test("missing totals, transient proxy errors and loss of authorization", async ({
  page,
}) => {
  const task = running()
  task.progress = {
    ...progress,
    stage: "trace_query",
    stage_ms: { trace_query: 40000 },
    completed_samples: 0,
    completed_checks: 0,
    total_samples: null,
    total_checks: null,
    samples_per_second: 0,
    checks_per_second: 0,
    cumulative_work_ms: 0,
    evaluators: [],
  }
  const { state, panel, dialog, poll } = await openTask(page, task)
  await expect(panel).toContainText("0 / —")
  await expect(panel.getByRole("progressbar")).toHaveCount(0)
  state.status = 400
  await poll()
  await expect(dialog).toContainText("Retrying automatically")
  await expect(panel).toContainText("Trace query")
  state.status = 200
  state.task = { ...running(), progress: { ...progress, sequence: 21 } }
  await poll()
  await expect(panel).toContainText("42 / 100")
  state.status = 403
  await poll()
  await expect(dialog.getByRole("button", { name: "Retry" })).toBeVisible()
  await expect(panel).toHaveCount(0)
  await expect(dialog.getByText("worker-01")).toHaveCount(0)
  const reads = state.reads
  await page.clock.fastForward(10000)
  expect(state.reads).toBe(reads)
  state.status = 503
  await dialog.getByRole("button", { name: "Retry" }).click()
  await expect(dialog).toContainText("Retrying automatically")
  await expect(panel).toHaveCount(0)
  state.status = 200
  await poll()
  await expect(panel).toContainText("42 / 100")
  await page.keyboard.press("Escape")
  await expect(dialog).toHaveCount(0)
  await page.clock.fastForward(10000)
  expect(state.reads).toBe(reads + 2)
})

test("polling respects Retry-After and backs off across a temporary session refresh outage", async ({
  page,
}) => {
  const { state, panel, dialog, poll } = await openTask(page)
  let refreshes = 0
  await page.route("**/api/v1/auth/refresh", (route) => {
    refreshes++
    return route.fulfill({ status: 503, json: { message: "Unavailable" } })
  })
  state.status = 429
  await poll()
  await expect(dialog).toContainText("Retrying automatically")
  await expect(panel).toContainText("42 / 100")
  const reads = state.reads
  state.status = 401
  // Server hints can exceed the dialog's 24-second local backoff cap.
  await page.clock.fastForward(27_000)
  expect(state.reads).toBe(reads)
  await expect(panel).toContainText("Progress may be stale")
  await poll(3100)
  await expect.poll(() => refreshes).toBe(1)
  await expect(panel).toContainText("42 / 100")
  state.status = 200
  state.task = {
    ...running(),
    status: "succeeded",
    stats: { source: { total: 100 }, diagnosers: {} },
  }
  await page.clock.fastForward(3500)
  expect(state.reads).toBe(reads + 1)
  await poll(2700)
  await expect(dialog).toContainText("Selected 100 Traces")
  await expect(panel).toHaveCount(0)
  await expect(dialog).not.toContainText("Retrying automatically")
})

test("a validation response with upstream details stops polling even with code 5001", async ({
  page,
}) => {
  const { state, panel, dialog, poll } = await openTask(page)
  state.status = 400
  state.upstreamError = true
  await poll()
  await expect(dialog.getByRole("button", { name: "Retry" })).toBeVisible()
  await expect(panel).toHaveCount(0)
  const reads = state.reads
  await page.clock.fastForward(20_000)
  expect(state.reads).toBe(reads)
})

test("a queued retry cannot resurrect the previous running attempt", async ({
  page,
}) => {
  const { panel, dialog, state, poll } = await openTask(page)
  await expect(panel).toContainText("42 / 100")
  state.task = { ...running(), status: "pending", worker: null, progress: null }
  await poll()
  await expect(dialog.getByText("Queued", { exact: true })).toBeVisible()
  await expect(panel).toHaveCount(0)
  state.task = running()
  await poll()
  await expect(panel).toHaveCount(0)
  state.task = {
    ...running(),
    attempt: 2,
    progress: {
      ...progress,
      attempt: 2,
      sequence: 1,
      completed_samples: 1,
      completed_checks: 3,
    },
  }
  await poll()
  await expect(panel).toContainText("1 / 100")
  state.task = {
    ...state.task,
    status: "failed",
    msg: "Upstream timeout",
    stats: null,
  }
  await poll()
  await expect(panel).toHaveCount(0)
  await expect(dialog).toContainText("Upstream timeout")
  const reads = state.reads
  await page.clock.fastForward(30_000)
  expect(state.reads).toBe(reads)
})

for (const locale of ["en-US", "zh-CN", "ja-JP"]) {
  test(`${locale} keeps running checks readable in a narrow dialog`, async ({
    page,
  }, info) => {
    await page.setViewportSize({ width: 390, height: 844 })
    await page.emulateMedia({ colorScheme: "dark" })
    const task = running()
    task.diagnoser_definitions!["dg-accuracy"].name =
      "Accuracy-" + "a".repeat(75)
    const { panel, dialog } = await openTask(page, task, locale)
    await expect(
      panel.getByText(uiText(locale, "diagnose.job.task.progress.checks"))
    ).toBeVisible()
    await expect(panel).not.toContainText("diagnose.job.")
    await panel.scrollIntoViewIfNeeded()
    expect(
      await panel.evaluate((section) =>
        [section, ...section.querySelectorAll("*")]
          .filter(
            (node) =>
              node.clientWidth > 0 && node.scrollWidth > node.clientWidth + 1
          )
          .map((node) => node.tagName)
      )
    ).toEqual([])
    await page.screenshot({
      path: info.outputPath(locale + "-dark.png"),
      animations: "disabled",
    })
    await dialog
      .getByRole("button", {
        name: uiText(locale, "common.close"),
        exact: true,
      })
      .last()
      .click()
    await expect(dialog).toHaveCount(0)
  })
}
