import { mkdir } from "node:fs/promises"
import { expect, test, type Page } from "@playwright/test"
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
  response: () => TaskDTO | null = () => initial
) {
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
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
      const next = response()
      return next
        ? ok(next)
        : route.fulfill({
            status: 503,
            json: { code: 5001, message: "Unavailable" },
          })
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
    () => payload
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
  payload = {
    ...current,
    status: "succeeded",
    finished_at: fixtureTime,
    stats: {
      source: { total: 77 },
      diagnosers: {
        "judge-1": { grounding: { total: 77, good: 77, bad: 0, failed: 0 } },
      },
    },
  }
  await expect(dialog.getByText("Selected 77 Traces")).toBeVisible()
  await expect(
    dialog.getByRole("region", { name: "Live evaluation progress" })
  ).toHaveCount(0)
  const completedReads = reads()
  await page.clock.install({ time: new Date(fixtureTime) })
  await page.clock.fastForward(5_100)
  expect(reads()).toBe(completedReads)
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
