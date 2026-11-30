import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare } from "./traceLabs.fixtures"

const weekdayCron = "30 9 * * 1-5"

test.use({ timezoneId: "UTC" })

async function openEditor(
  page: Page,
  scheduleCron: string | null = weekdayCron
) {
  const now = "2026-01-05T08:05:00Z"
  await page.clock.setFixedTime(new Date(now))
  await prepare(page)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
  const shared = {
    space_uuid: "space-a",
    agent_uuid: "agent",
    creator: "reviewer",
    modifier: "reviewer",
    gmt_create: now,
    gmt_modified: now,
    description: "",
    spec: {},
  }
  const dataset = {
    ...shared,
    uuid: "dataset-a",
    type: "signoz",
    name: "Review traces",
  }
  const diagnoser = {
    ...shared,
    uuid: "rule-a",
    type: "builtin",
    mode: "rule",
    name: "Trace duration",
    version: "1",
  }
  const job = {
    ...shared,
    uuid: "job-a",
    name: "Weekday trace review",
    trigger_type: scheduleCron ? "schedule" : "manual",
    schedule_cron: scheduleCron,
    status: "enabled",
    dataset_uuid: dataset.uuid,
    diagnoser_uuids: [diagnoser.uuid],
  }
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/spaces/space-a/diagnose/**", (route) => {
    const path = new URL(route.request().url()).pathname
      .split("/")
      .slice(-2)
      .join("/")
    const data: Record<string, unknown> = {
      "diagnose/jobs": { items: [job], total: 1 },
      "jobs/job-a": job,
      "diagnose/datasets": { items: [dataset], total: 1 },
      "datasets/dataset-a": dataset,
      "diagnose/diagnosers": { items: [diagnoser], total: 1 },
      "diagnosers/rule-a": diagnoser,
      "diagnose/tasks": { items: [], total: 0 },
    }
    if (path === "jobs/job-a" && route.request().method() === "PATCH") {
      Object.assign(job, route.request().postDataJSON())
    }
    return route.fulfill({ json: { code: 0, data: data[path] } })
  })
  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent")
  await page.getByRole("cell", { name: job.name }).click()
  await page.getByRole("button", { name: "Edit", exact: true }).click()
  return page.getByRole("dialog", { name: "Edit Diagnosis Job" })
}

async function save(page: Page) {
  const request = page.waitForRequest(
    (request) =>
      request.method() === "PATCH" &&
      request.url().endsWith("/diagnose/jobs/job-a")
  )
  await page.getByRole("button", { name: "Save", exact: true }).click()
  const payload = (await request).postDataJSON()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  return payload
}

test("renaming a job preserves the saved weekday cron", async ({
  page,
}, info) => {
  const editor = await openEditor(page)
  await editor
    .getByPlaceholder("For example: daily full scan")
    .fill("Renamed weekday review")
  await editor.getByText("Frequency", { exact: true }).scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("job-schedule.png"),
    animations: "disabled",
  })
  const patch = await save(page)
  expect(patch.name).toBe("Renamed weekday review")
  expect(patch).not.toHaveProperty("schedule_cron")
  await page.getByRole("cell", { name: patch.name }).click()
  await page.getByRole("button", { name: "Edit", exact: true }).click()
  await expect(editor.getByText(weekdayCron, { exact: true })).toBeVisible()
})

test("selecting Daily explicitly replaces a custom schedule", async ({
  page,
}) => {
  const editor = await openEditor(page)
  await expect(editor.getByText(weekdayCron, { exact: true })).toBeVisible()
  await expect(editor.getByText("First Execution Time")).toHaveCount(0)
  await editor.getByRole("combobox", { name: "Frequency" }).click()
  await page.getByRole("option", { name: "Daily", exact: true }).click()
  await expect(editor.getByText("First Execution Time")).toBeVisible()
  expect(await save(page)).toHaveProperty("schedule_cron", "0 9 * * *")
})

test("a preset first execution time remains editable", async ({ page }) => {
  const editor = await openEditor(page, "0 10 * * *")
  await expect(editor.getByText("Daily", { exact: true })).toBeVisible()
  await editor
    .locator("button")
    .filter({ has: page.locator(".lucide-chevron-up") })
    .click()
  expect(await save(page)).toHaveProperty("schedule_cron", "0 11 * * *")
})

test("enabling scheduling for a manual job sends its first cron", async ({
  page,
}) => {
  const editor = await openEditor(page, null)
  await editor.getByRole("radio", { name: "Scheduled", exact: true }).check()
  expect(await save(page)).toMatchObject({
    trigger_type: "schedule",
    schedule_cron: "0 9 * * *",
  })
})
