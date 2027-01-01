import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"
import { liveProgressFixture } from "../taskLiveProgressFixture"
import type {
  TaskDTO,
  TaskLiveProgress,
} from "../../src/components/diagnose/types"

// Fixture evidence: every AgentLens response below is mocked; no real service runs.
const slowJudge = liveProgressFixture()
const now = slowJudge.started_at
const job = {
  uuid: "job-live-progress",
  space_uuid: "space-a",
  agent_uuid: "agent",
  name: "Live progress review",
  description: "",
  trigger_type: "manual",
  schedule_cron: null,
  status: "enabled",
  dataset_uuid: "dataset-a",
  diagnoser_uuids: slowJudge.evaluators.map((e) => e.diagnoser_uuid),
  spec: {},
  gmt_create: now,
  gmt_modified: now,
  creator: "reviewer",
  modifier: "reviewer",
}

function task(
  progress: TaskLiveProgress | null,
  overrides: Partial<TaskDTO> = {}
): TaskDTO {
  return {
    uuid: "task-live-progress",
    job_uuid: job.uuid,
    status: "running",
    worker: "worker-1",
    scheduled_at: now,
    started_at: now,
    finished_at: null,
    attempt: progress?.attempt ?? 1,
    msg: "",
    stats: null,
    gmt_create: now,
    gmt_modified: now,
    live_progress: progress,
    live_progress_state: progress ? "available" : "not_enabled",
    server_time: progress
      ? new Date(
          Date.parse(progress.updated_at) + progress.age_ms
        ).toISOString()
      : null,
    ...overrides,
  }
}

const slowRetrieval = liveProgressFixture({
  active_stage: "trace_hydration",
  active_stage_elapsed_ms: 17500,
  samples: { scanned: 100, total: 100, hydrated: 0, completed: 0 },
  checks: {
    ...slowJudge.checks,
    completed: 0,
    evaluated: 0,
    skipped: 0,
    failed: 0,
    in_flight: 0,
  },
  throughput: { window_sec: 30, samples_per_min: null, checks_per_min: null },
  timings: {
    wall_ms: 28000,
    stages_ms: {
      prepare: 40,
      trace_discovery: 10435,
      target_selection: 0,
      pre_evaluate: 25,
      trace_hydration: 17500,
      projection: 0,
      evaluation: 0,
      record_write: 0,
      finalizing: 0,
    },
    evaluation_work_ms: 0,
    queue_wait_ms: 0,
    parallelism: 0,
  },
  evaluators: slowJudge.evaluators.map(({ diagnoser_uuid, name, mode }) => ({
    diagnoser_uuid,
    name,
    mode,
    completed: 0,
    evaluated: 0,
    pre_evaluated: 0,
    skipped: 0,
    failed: 0,
    in_flight: 0,
    in_flight_max_ms: 0,
    work_ms: 0,
    avg_ms: null,
    max_ms: 0,
    critical_count: 0,
    critical_ms: 0,
  })),
  bottleneck: {
    kind: "trace_retrieval",
    stage: "trace_hydration",
    stage_share_pct: 62.5,
    diagnoser_uuid: null,
    diagnoser_name: null,
    evaluator_share_pct: null,
  },
})

async function openTask(page: Page, responses: () => TaskDTO) {
  let hits = 0
  await prepare(page, "en-US")
  await mcpPage(page)
  await page.route("**/api/v1/spaces", (route) =>
    route.fulfill({
      json: {
        code: 0,
        message: "success",
        data: {
          items: [
            {
              space_id: "space-a",
              name: "Review space",
              type: 2,
              scope: 1,
              status: 1,
              role: 1,
              description: null,
              creator_name: "Reviewer",
              can_manage_admins: true,
              can_transfer_ownership: true,
              member_count: 1,
              agent_count: 1,
              gmt_create: now,
              collaboration_enabled: true,
              is_owner: true,
              owner_uuid: "reviewer",
              permissions: ["diagnosis.read", "diagnosis.job.manage"],
            },
          ],
        },
      },
    })
  )
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/diagnose/**", (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith("/tasks/task-live-progress")) {
      hits += 1
      return route.fulfill({ json: { code: 0, data: responses() } })
    }
    const data = path.endsWith("/jobs")
      ? { items: [job], total: 1 }
      : path.endsWith("/tasks")
        ? { items: [task(null)], total: 1 }
        : { items: [], total: 0 }
    return route.fulfill({ json: { code: 0, data } })
  })
  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent")
  await page
    .getByRole("row")
    .filter({ hasText: job.name })
    .locator("button")
    .filter({ has: page.locator(".lucide-history") })
    .click()
  await page
    .getByRole("dialog", {
      name: uiText("en-US", "diagnose.job.executionHistory"),
      exact: true,
    })
    .getByRole("row")
    .filter({ hasText: task(null).uuid.slice(0, 12) })
    .click()
  const dialog = page.getByRole("dialog", {
    name: uiText("en-US", "diagnose.job.task.title"),
    exact: true,
  })
  return { dialog, hits: () => hits }
}

for (const [name, progress, expected] of [
  [
    "slow trace retrieval",
    slowRetrieval,
    /Slow trace retrieval — Trace loading takes 62\.5% of wall time/,
  ],
  [
    "slow judge",
    slowJudge,
    /Slow evaluator — Hallucination Judge is on the critical path/,
  ],
] as const) {
  test(`identical inputs with a ${name} name the affected stage`, async ({
    page,
  }, info) => {
    const { dialog } = await openTask(page, () => task(progress))
    await expect(
      dialog.getByText(`${progress.samples.completed} / 100`, { exact: true })
    ).toBeVisible()
    await expect(
      dialog.getByText(`${progress.checks.completed} / 300`, { exact: true })
    ).toBeVisible()
    await expect(dialog.getByText(expected)).toBeVisible()
    await page.screenshot({
      path: info.outputPath(`live-progress-${name.replace(/ /g, "-")}.png`),
      animations: "disabled",
    })
  })
}

test("a stale snapshot is flagged with its update age", async ({
  page,
}, info) => {
  const stale = liveProgressFixture({ age_ms: 20000, is_stale: true })
  const { dialog } = await openTask(page, () => task(stale))
  await expect(dialog.getByText(/No progress update for 20s/)).toBeVisible()
  await page.screenshot({
    path: info.outputPath("live-progress-stale.png"),
    animations: "disabled",
  })
})

test("a legacy task shows its details without a progress panel", async ({
  page,
}, info) => {
  const { dialog } = await openTask(page, () => task(null))
  await expect(dialog.getByText(job.uuid)).toBeVisible()
  await expect(dialog.locator("[data-live-progress-attempt]")).toHaveCount(0)
  await page.screenshot({
    path: info.outputPath("live-progress-legacy.png"),
    animations: "disabled",
  })
})

test("reconnects without accepting an older attempt and stops polling at completion", async ({
  page,
}, info) => {
  const queue = [
    task(liveProgressFixture({ attempt: 1, seq: 4 })),
    task(liveProgressFixture({ attempt: 2, seq: 1 })),
    task(liveProgressFixture({ attempt: 1, seq: 30 })),
    task(
      liveProgressFixture({
        attempt: 2,
        seq: 9,
        is_final: true,
        active_stage: "finalizing",
        samples: { ...slowJudge.samples, completed: 100 },
        checks: {
          ...slowJudge.checks,
          completed: 300,
          evaluated: 292,
          in_flight: 0,
        },
        evaluators: slowJudge.evaluators.map((e) => ({
          ...e,
          completed: 100,
          evaluated: 100 - e.skipped - e.failed,
          in_flight: 0,
          in_flight_max_ms: 0,
        })),
      }),
      {
        status: "succeeded",
        finished_at: slowJudge.updated_at,
        stats: { source: { total: 100 }, diagnosers: {} },
      }
    ),
  ]
  let index = 0
  let online = true
  const { dialog, hits } = await openTask(
    page,
    () => queue[Math.min(online ? index++ : index, queue.length - 1)]
  )
  const panel = dialog.getByRole("region", {
    name: uiText("en-US", "diagnose.job.task.liveProgress.title"),
  })
  await expect(panel.getByText("Attempt #1")).toBeVisible()

  online = false
  await page.context().setOffline(true)
  await expect(dialog.getByText(/Connection lost\. Reconnecting/)).toBeVisible({
    timeout: 10_000,
  })
  online = true
  await page.context().setOffline(false)
  await expect(panel.getByText("Attempt #2")).toBeVisible({ timeout: 20_000 })
  await expect.poll(() => index).toBeGreaterThanOrEqual(3)
  await expect(panel.getByText("Attempt #1")).toHaveCount(0)
  await expect(
    dialog.getByText(uiText("en-US", "diagnose.job.taskStatus.succeeded"))
  ).toBeVisible({ timeout: 20_000 })
  await expect(panel.getByText("Attempt #2")).toBeVisible()
  await expect(panel.getByText("300 / 300")).toBeVisible()
  await expect(dialog.getByText("Selected 100 Traces")).toBeVisible()
  await dialog.getByText("Selected 100 Traces").scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("live-progress-final.png"),
    animations: "disabled",
  })

  const terminalHits = hits()
  await page.waitForTimeout(6000)
  expect(hits()).toBe(terminalHits)
})
