import { mkdir } from "node:fs/promises"
import { expect, test, type Page, type Route } from "@playwright/test"
import type { TaskDTO } from "../../src/components/diagnose/types"
import { fixtureTime, liveTask } from "../liveTaskProgress.fixtures"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const job = {
  uuid: "job-live-evaluation",
  space_uuid: "space-a",
  agent_uuid: "eino-checkout",
  name: "Checkout quality evaluation",
  trigger_type: "schedule",
  status: "enabled",
  dataset_uuid: "dataset-checkout",
  diagnoser_uuids: [],
  spec: {},
  gmt_create: fixtureTime,
  gmt_modified: fixtureTime,
}

async function openExecution(
  page: Page,
  initial: TaskDTO,
  language = "en-US",
  response: (route: Route) => Promise<void> = (route) =>
    taskResponse(route, initial)
) {
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
  await page.clock.install({ time: new Date(fixtureTime) })
  await page.clock.setFixedTime(new Date(fixtureTime))
  await page.route("**/spaces/space-a/agents", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            {
              uuid: job.agent_uuid,
              agent_name: "Checkout agent",
              agent_product: "Eino",
              runtime_type: "eino",
              category: "framework",
            },
          ],
          agent_types: [],
        },
      },
    })
  )
  let reads = 0
  await page.route("**/diagnose/**", (route) => {
    const path = new URL(route.request().url()).pathname.split("/diagnose/")[1]
    const ok = (data: unknown) => route.fulfill({ json: { code: 0, data } })
    if (path === "jobs") return ok({ items: [job], total: 1 })
    if (path === "tasks") return ok({ items: [initial], total: 1 })
    if (path.startsWith("jobs/")) return ok(job)
    if (path === `tasks/${initial.uuid}`) {
      reads += 1
      return response(route)
    }
    return ok({ items: [], total: 0 })
  })
  await page.goto(
    "/diagnose-jobs?spaceId=space-a&agent=Eino&agent_uuid=eino-checkout"
  )
  await page
    .getByRole("row")
    .filter({ hasText: job.name })
    .locator("button")
    .filter({ has: page.locator(".lucide-history") })
    .click()
  await page
    .getByRole("dialog", {
      name: uiText(language, "diagnose.job.executionHistory"),
      exact: true,
    })
    .getByRole("row")
    .filter({ hasText: initial.uuid.slice(0, 12) })
    .click()
  const dialog = page.getByRole("dialog", {
    name: uiText(language, "diagnose.job.task.title"),
    exact: true,
  })
  await expect(dialog.getByText(job.uuid, { exact: true })).toBeVisible()
  return { dialog, reads: () => reads }
}

function taskResponse(route: Route, task: TaskDTO | null) {
  return task
    ? route.fulfill({ json: { code: 0, data: task } })
    : route.fulfill({
        status: 503,
        json: { code: 5001, message: "Unavailable" },
      })
}

function finishedTask(
  task: TaskDTO,
  status: TaskDTO["status"] = "succeeded"
): TaskDTO {
  return {
    ...task,
    status,
    finished_at: fixtureTime,
    stats: {
      source: { total: 77 },
      diagnosers: {
        "judge-1": { grounding: { total: 77, good: 77, bad: 0, failed: 0 } },
      },
    },
  }
}

for (const kind of ["retrieval", "judge"] as const) {
  test(`highlights slow ${kind} and shows both kinds of progress`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 1150 })
    const { dialog } = await openExecution(page, liveTask(kind))
    const progress = dialog.getByRole("region", {
      name: "Live evaluation progress",
    })
    await expect(
      progress.getByRole("progressbar", { name: "Samples" })
    ).toHaveAttribute("value", "40")
    await expect(
      progress.getByRole("progressbar", { name: "Checks" })
    ).toHaveAttribute("max", "300")
    await expect(
      progress.getByText("40 / 100", { exact: true }).first()
    ).toBeVisible()
    await expect(
      progress.getByText(kind === "judge" ? "122 / 300" : "120 / 300")
    ).toBeVisible()
    await expect(progress.getByText("Attempt #2")).toBeVisible()
    await expect(
      progress.getByText("Last updated", { exact: true })
    ).toBeVisible()
    await expect(
      progress.getByText("1.2 samples/s · 3.6 checks/s")
    ).toBeVisible()
    await expect(
      progress.getByText("Cumulative parallel work", { exact: true })
    ).toHaveCount(3)
    await expect(progress.getByText("Wall time", { exact: true })).toHaveCount(
      4
    )
    const slowHeader = progress
      .getByText("Slowest stage", { exact: true })
      .locator("..")
    await expect(
      slowHeader.getByRole("heading", {
        name: kind === "judge" ? "Answer grounding" : "Trace retrieval",
      })
    ).toBeVisible()
    const directory = process.env.AIVISION_PROGRESS_SCREENSHOT_DIR
    if (directory) {
      await mkdir(directory, { recursive: true })
      await dialog.screenshot({
        path: `${directory}/slow-${kind}.png`,
        animations: "disabled",
      })
    }
  })
}

test("retains its latest attempt after disconnect, flags stale progress, and uses terminal stats", async ({
  page,
}) => {
  const current = liveTask("judge")
  current.progress.updated_at = "2026-12-01T09:59:40Z"
  let payload: TaskDTO | null = current
  const { dialog, reads } = await openExecution(
    page,
    current,
    "en-US",
    (route) => taskResponse(route, payload)
  )
  await expect(
    dialog.getByRole("status").getByText("Stale update")
  ).toBeVisible()
  payload = null
  const disconnected = await page.waitForResponse(
    (res) =>
      res.url().endsWith(`/tasks/${current.uuid}`) && res.status() === 503
  )
  expect(disconnected.status()).toBe(503)
  await expect(dialog.getByText("Attempt #2")).toBeVisible()
  const older = liveTask("retrieval")
  older.attempt = older.progress.attempt = 1
  payload = older
  await page.waitForResponse(
    (res) => res.url().endsWith(`/tasks/${current.uuid}`) && res.ok()
  )
  await expect(dialog.getByText("Attempt #2")).toBeVisible()
  await expect(dialog.getByText("122 / 300")).toBeVisible()
  payload = finishedTask(current)
  await expect(dialog.getByText("Selected 77 Traces")).toBeVisible()
  await expect(
    dialog.getByRole("region", { name: "Live evaluation progress" })
  ).toHaveCount(0)
  const completedReads = reads()
  await page.clock.fastForward(5_100)
  expect(reads()).toBe(completedReads)
})

for (const failure of ["rate limit", "refresh unavailable"] as const) {
  test(`recovers in the open dialog after ${failure}`, async ({ page }) => {
    const current = liveTask("judge")
    const rateLimited = failure === "rate limit"
    const responseTimes: number[] = []
    let refreshReads = 0
    const { dialog, reads } = await openExecution(
      page,
      current,
      "en-US",
      (route) => {
        responseTimes.push(performance.now())
        if (responseTimes.length === 1) return taskResponse(route, current)
        if (responseTimes.length === 2) {
          return route.fulfill({
            status: rateLimited ? 429 : 401,
            headers: rateLimited ? { "Retry-After": "1" } : {},
            json: { code: rateLimited ? 429 : 401, message: failure },
          })
        }
        return taskResponse(route, finishedTask(current))
      }
    )
    await page.route("**/api/v1/auth/refresh", (route) => {
      refreshReads += 1
      return route.fulfill({
        status: 503,
        json: { code: 5001, message: "Unavailable" },
      })
    })
    const interrupted = await page.waitForResponse((response) =>
      rateLimited
        ? response.status() === 429 &&
          response.url().endsWith(`/tasks/${current.uuid}`)
        : response.status() === 503 && response.url().endsWith("/auth/refresh")
    )
    await interrupted.finished()
    // Let the failed fetch update the query observer before checking the rendered snapshot.
    await page.evaluate(
      () =>
        new Promise((resolve) => {
          requestAnimationFrame(() => requestAnimationFrame(resolve))
        })
    )
    expect(reads()).toBe(2)
    await expect(dialog.getByText("Attempt #2")).toBeVisible({ timeout: 650 })
    await expect(dialog.getByText("122 / 300")).toBeVisible()
    await expect(dialog.getByText("Selected 77 Traces")).toBeVisible({
      timeout: 5_000,
    })
    await expect(
      dialog.getByRole("progressbar", { name: "Checks" })
    ).toHaveCount(0)
    expect(reads()).toBe(3)
    expect(refreshReads).toBe(rateLimited ? 0 : 1)
    const retryWait = responseTimes[2] - responseTimes[1]
    expect(retryWait).toBeGreaterThanOrEqual(rateLimited ? 1_000 : 2_500)
    if (rateLimited) expect(retryWait).toBeLessThan(2_500)
    await page.clock.fastForward(5_100)
    expect(reads()).toBe(3)
  })
}

for (const status of [401, 403, 404]) {
  test(`stops polling after HTTP ${status}`, async ({ page }) => {
    const current = liveTask("judge")
    let successful = false
    const { dialog, reads } = await openExecution(
      page,
      current,
      "en-US",
      (route) => {
        if (successful)
          return route.fulfill({
            status,
            json: { code: 5001, message: "Task unavailable" },
          })
        successful = true
        return taskResponse(route, current)
      }
    )
    await page.route("**/api/v1/auth/refresh", (route) =>
      route.fulfill({
        status: 401,
        json: { code: 401, message: "Session expired" },
      })
    )
    if (status === 401) {
      await expect(page).toHaveURL(/\/login\?redirect=/)
    } else {
      await expect(
        dialog.getByText(uiText("en-US", "diagnose.job.task.loadFailed"))
      ).toBeVisible()
      await expect(dialog.getByText("Attempt #2")).toHaveCount(0)
    }
    await page.clock.fastForward(5_100)
    expect(reads()).toBe(2)
  })
}

for (const status of ["failed", "canceled"] as const) {
  test(`stops polling when a live execution becomes ${status}`, async ({
    page,
  }) => {
    const current = liveTask("judge")
    let firstRead = true
    const { dialog, reads } = await openExecution(
      page,
      current,
      "en-US",
      (route) => {
        const next = firstRead ? current : finishedTask(current, status)
        firstRead = false
        return taskResponse(route, next)
      }
    )
    await expect(
      dialog.getByText(uiText("en-US", `diagnose.job.taskStatus.${status}`), {
        exact: true,
      })
    ).toBeVisible()
    await expect(
      dialog.getByRole("progressbar", { name: "Checks" })
    ).toHaveCount(0)
    await page.clock.fastForward(5_100)
    expect(reads()).toBe(2)
  })
}

test("closing the dialog stops retrying a transient failure", async ({
  page,
}) => {
  const current = liveTask("judge")
  let firstRead = true
  const { dialog, reads } = await openExecution(
    page,
    current,
    "en-US",
    (route) => {
      const next = firstRead ? current : null
      firstRead = false
      return taskResponse(route, next)
    }
  )
  await page.waitForResponse(
    (response) =>
      response.status() === 503 &&
      response.url().endsWith(`/tasks/${current.uuid}`)
  )
  await dialog
    .getByRole("button", { name: "Close", exact: true })
    .last()
    .click()
  await expect(dialog).toHaveCount(0)
  await page.clock.fastForward(5_100)
  expect(reads()).toBe(2)
})

for (const language of ["zh-CN", "ja-JP"]) {
  test(`renders live progress at phone width in ${language}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const { dialog } = await openExecution(page, liveTask("judge"), language)
    const key = "diagnose.job.task.liveProgress"
    const progress = dialog.getByRole("region", {
      name: uiText(language, `${key}.title`),
    })
    for (const name of ["samples", "checks"]) {
      await expect(
        progress.getByRole("progressbar", {
          name: uiText(language, `${key}.${name}`),
        })
      ).toBeVisible()
    }
    await expect(
      progress.getByText(uiText(language, `${key}.slowStage`))
    ).toBeVisible()
    expect(
      await progress.evaluate(
        (element) => element.scrollWidth <= element.clientWidth
      )
    ).toBe(true)
  })
}
