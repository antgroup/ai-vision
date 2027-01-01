import { expect, test, type Page } from "@playwright/test"
import { mkdirSync } from "node:fs"
import { join } from "node:path"
import { mcpPage, prepare } from "./traceLabs.fixtures"

const now = "2026-12-01T01:00:00.000Z"
const started = "2026-12-01T00:55:00.000Z"
const cancelRequested = "2026-12-01T00:56:10.000Z"
const canceledFinished = "2026-12-01T00:56:12.000Z"
const screenshotDir = process.env.E2E_SCREENSHOT_DIR || ""

function saveEvidence(page: Page, filename: string) {
  if (!screenshotDir) return Promise.resolve()
  mkdirSync(screenshotDir, { recursive: true })
  return page.screenshot({
    path: join(screenshotDir, filename),
    animations: "disabled",
  })
}

const job = {
  uuid: "job-eval-100",
  space_uuid: "space-a",
  agent_uuid: "agent",
  name: "100-Sample LLM Eval",
  description: "Synthetic evaluation batch",
  trigger_type: "manual",
  schedule_cron: null,
  status: "enabled",
  dataset_uuid: "dataset-a",
  diagnoser_uuids: ["dg-llm-1"],
  spec: {},
  gmt_create: now,
  gmt_modified: now,
  creator: "reviewer",
  modifier: "reviewer",
}

interface MockTask {
  uuid: string
  job_uuid: string
  status: string
  worker: string | null
  scheduled_at: string
  started_at: string | null
  cancel_requested_at: string | null
  finished_at: string | null
  attempt: number
  msg: string
  stats: Record<string, unknown> | null
  judge_request_summary: Record<string, unknown> | null
  judge_request_summary_state: string
  gmt_create: string
  gmt_modified: string
}

async function setupCancelPage(
  page: Page,
  { canManage }: { canManage: boolean }
) {
  await page.clock.setFixedTime(new Date(now))
  await prepare(page)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: canManage
      ? ["diagnosis.read", "diagnosis.job.manage"]
      : ["diagnosis.read"],
  })

  const tasks: MockTask[] = [
    {
      uuid: "task-run-001",
      job_uuid: job.uuid,
      status: "running",
      worker: "worker-a",
      scheduled_at: started,
      started_at: started,
      cancel_requested_at: null,
      finished_at: null,
      attempt: 1,
      msg: "",
      stats: null,
      judge_request_summary: null,
      judge_request_summary_state: "not_enabled",
      gmt_create: started,
      gmt_modified: started,
    },
    {
      uuid: "task-ok-000",
      job_uuid: job.uuid,
      status: "succeeded",
      worker: "worker-a",
      scheduled_at: "2026-12-01T00:10:00.000Z",
      started_at: "2026-12-01T00:10:01.000Z",
      cancel_requested_at: null,
      finished_at: "2026-12-01T00:10:45.000Z",
      attempt: 1,
      msg: "succeeded saved_records=4",
      stats: {
        source: { total: 4, invalid: 0, projection_failed: 0 },
        diagnosers: {},
      },
      judge_request_summary: null,
      judge_request_summary_state: "not_enabled",
      gmt_create: "2026-12-01T00:10:00.000Z",
      gmt_modified: "2026-12-01T00:10:45.000Z",
    },
  ]

  let cancelCalls = 0
  let tasksListRequests = 0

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
      tasksListRequests += 1
      return ok({ items: tasks, total: tasks.length })
    }
    if (
      route.request().method() === "POST" &&
      pathname.endsWith("/tasks/task-run-001/cancel")
    ) {
      cancelCalls += 1
      tasks[0] = {
        ...tasks[0],
        status: "canceling",
        cancel_requested_at: cancelRequested,
        finished_at: null,
        msg: "[2026-12-01T00:56:10] cancel requested",
      }
      return ok(tasks[0])
    }
    if (pathname.endsWith("/tasks/task-run-001")) {
      return ok(tasks[0])
    }
    return ok({ items: [], total: 0 })
  })

  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent")
  return {
    history: page.getByRole("dialog", {
      name: "Execution History",
      exact: true,
    }),
    openHistory: () =>
      page
        .getByRole("row")
        .filter({ hasText: job.name })
        .locator("button")
        .filter({ has: page.locator(".lucide-history") })
        .click(),
    finishWorkerCancel: () => {
      tasks[0] = {
        ...tasks[0],
        status: "canceled",
        cancel_requested_at: cancelRequested,
        finished_at: canceledFinished,
        msg: "[2026-12-01T00:56:10] cancel requested\n[2026-12-01T00:56:12] canceled",
        stats: {
          source: { total: 100, invalid: 0, projection_failed: 0 },
          diagnosers: {},
          schema_version: 3,
          score_policy_version: "lightweight-v1",
          diagnoser_definitions: {},
          skip_reasons: {},
          source_complete: false,
        },
        judge_request_summary_state: "available",
        judge_request_summary: {
          reserved_slots: 3,
          response_confirmed_attempts: 3,
          unknown_attempts: 0,
          request_error_attempts: 0,
          total_cap: null,
          per_case_cap: null,
          input_tokens: 0,
          output_tokens: null,
          total_tokens: null,
          usage_known_attempts: {
            input_tokens: 3,
            output_tokens: 1,
            total_tokens: 1,
          },
          known_token_totals: {
            input_tokens: 0,
            output_tokens: 42,
            total_tokens: 42,
          },
        },
      }
    },
    getCancelCalls: () => cancelCalls,
    getTasksListRequests: () => tasksListRequests,
  }
}

test("authorized user cancels a running task from execution history and sees canceling then canceled with usage", async ({
  page,
}) => {
  const ctx = await setupCancelPage(page, { canManage: true })
  await ctx.openHistory()
  await expect(ctx.history.getByText("task-run-001")).toBeVisible()
  await expect(
    ctx.history.getByRole("columnheader", { name: "Actions", exact: true })
  ).toBeVisible()
  await expect(
    ctx.history.locator('[data-task-status="running"]')
  ).toBeVisible()
  const cancelBtn = ctx.history.getByRole("button", { name: "Cancel Task" })
  await expect(cancelBtn).toBeVisible()
  await saveEvidence(page, "01-execution-history-running.png")

  // Click Cancel -> accepted transitional state "Canceling" (distinct from "Canceled").
  await cancelBtn.click()
  await expect.poll(() => ctx.getCancelCalls()).toBe(1)
  await expect(
    ctx.history.locator('[data-task-status="canceling"]')
  ).toHaveText("Canceling")
  await expect(
    ctx.history.getByRole("button", { name: "Cancel Task" })
  ).toHaveCount(0)
  await saveEvidence(page, "02-execution-history-canceling.png")

  // Worker drains in-flight call and automatic 2s polling converges Canceling -> Canceled.
  const pollsBeforeAutoRefresh = ctx.getTasksListRequests()
  ctx.finishWorkerCancel()
  await expect(ctx.history.locator('[data-task-status="canceled"]')).toHaveText(
    "Canceled",
    { timeout: 6000 }
  )
  const pollsAfterCanceled = ctx.getTasksListRequests()
  expect(pollsAfterCanceled).toBeGreaterThan(pollsBeforeAutoRefresh)
  await saveEvidence(page, "03-execution-history-canceled.png")

  // Once all rows are terminal (Canceled / Succeeded), automatic 2s polling stops.
  await page.waitForTimeout(2500)
  expect(ctx.getTasksListRequests()).toBe(pollsAfterCanceled)

  // Open Task Detail Dialog -> displays Cancel Requested timestamp + retained usage (0 vs Unknown).
  await ctx.history.getByRole("button", { name: /task-run-001/ }).click()
  const detail = page.getByRole("dialog", { name: "Task Detail" })
  await expect(detail).toBeVisible()
  await expect(detail.getByText("Cancel Requested")).toBeVisible()
  await expect(detail.getByText("Canceled")).toBeVisible()
  await expect(detail.getByText("Unknown")).toHaveCount(2)
  await saveEvidence(page, "04-task-detail-canceled-usage.png")
})

test("read-only user cannot see cancel actions in execution history", async ({
  page,
}) => {
  const ctx = await setupCancelPage(page, { canManage: false })
  await ctx.openHistory()
  await expect(ctx.history.getByText("task-run-001")).toBeVisible()
  await expect(
    ctx.history.getByRole("button", { name: "Cancel Task" })
  ).toHaveCount(0)
})
