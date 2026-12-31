import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const weekdayCron = "30 9 * * 1-5"

test.use({ timezoneId: "UTC" })

async function prepareJobPage(
  page: Page,
  scheduleCron: string | null = weekdayCron,
  {
    now = "2026-01-05T08:05:00Z",
    created = now,
    language = "en-US",
    status = "enabled",
  } = {}
) {
  await page.clock.setFixedTime(new Date(now))
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["diagnosis.read", "diagnosis.job.manage"],
  })
  const shared = {
    space_uuid: "space-a",
    agent_uuid: "agent",
    creator: "reviewer",
    modifier: "reviewer",
    gmt_create: created,
    gmt_modified: created,
    description: "",
    spec: {},
  }
  const dataset = {
    ...shared,
    spec: { query: { time_range: "2m" } },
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
    status,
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
      return route.fulfill({ json: { code: 0, data: job } })
    }
    if (
      path === "job-a/configuration" &&
      route.request().method() === "PATCH"
    ) {
      const { dataset_query, ...fields } = route.request().postDataJSON()
      Object.assign(job, fields)
      Object.assign(dataset.spec.query, dataset_query)
      return route.fulfill({ json: { code: 0, data: { job, dataset } } })
    }
    return route.fulfill({ json: { code: 0, data: data[path] } })
  })
  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent")
  return { job, dataset }
}

test("disabled jobs hide first-run previews and restore them when re-enabled", async ({
  page,
}, testInfo) => {
  const { job } = await prepareJobPage(page, weekdayCron, {
    language: "zh-CN",
    status: "disabled",
  })
  const row = page.getByRole("row", { name: /Weekday trace review/ })
  const latest = row.locator("td").nth(4)
  await expect(latest).toHaveText("-")
  await page.screenshot({ path: testInfo.outputPath("disabled.png") })
  await row.locator('button[aria-pressed="false"]').click()
  await expect.poll(() => job.status).toBe("enabled")
  await expect(latest).toContainText("2026/01/05 09:30:00")
  await expect(latest).toContainText(
    uiText("zh-CN", "diagnose.job.pendingStart")
  )
  await page.screenshot({ path: testInfo.outputPath("enabled.png") })
  await row.locator('button[aria-pressed="true"]').click()
  await expect.poll(() => job.status).toBe("disabled")
  await expect(latest).toHaveText("-")
})

test("disabled scheduled jobs retain execution history and lookup errors", async ({
  page,
}) => {
  await prepareJobPage(page, weekdayCron, { status: "disabled" })
  let fail = false
  await page.route("**/diagnose/tasks?*", (route) => {
    if (fail)
      return route.fulfill({ status: 503, json: { message: "Unavailable" } })
    return route.fulfill({
      json: {
        code: 0,
        data: {
          items: [
            {
              uuid: "task-a",
              job_uuid: "job-a",
              status: "failed",
              gmt_create: "2026-01-04T09:30:00Z",
              msg: "Failed",
            },
          ],
          total: 1,
        },
      },
    })
  })
  await page.reload()
  const row = page.getByRole("row", { name: /Weekday trace review/ })
  const latest = row.locator("td").nth(4)
  await expect(latest).toContainText("2026/01/04 09:30:00")
  await expect(latest).toContainText(
    uiText("en-US", "diagnose.scope.executionFailed")
  )
  fail = true
  await page.reload()
  await expect(latest).toContainText(
    uiText("en-US", "diagnose.job.latestExecutionLoadFailed")
  )
  await expect(latest).not.toContainText(
    uiText("en-US", "diagnose.job.pendingStart")
  )
})

test("enabled manual jobs with empty history show no preview", async ({
  page,
}) => {
  await prepareJobPage(page, null)
  const row = page.getByRole("row", { name: /Weekday trace review/ })
  await expect(row.locator("td").nth(4)).toHaveText("-")
})

const friday = {
  created: "2026-12-25T09:45:00Z",
  now: "2026-12-25T10:00:00Z",
}

for (const language of ["zh-CN", "en-US", "ja-JP"]) {
  test(`weekday jobs preview Monday after Friday's run in ${language}`, async ({
    page,
  }) => {
    await prepareJobPage(page, weekdayCron, { ...friday, language })
    const row = page.getByRole("row", { name: /Weekday trace review/ })
    await expect(row).toContainText(
      uiText(language, "diagnose.job.cronLabel.weekdays")
    )
    await expect(row).toContainText("2026/12/28 09:30:00")
  })
}

test("daily jobs still preview Saturday after Friday's run", async ({
  page,
}) => {
  await prepareJobPage(page, "30 9 * * *", friday)
  const row = page.getByRole("row", { name: /Weekday trace review/ })
  await expect(row).toContainText("Daily")
  await expect(row).toContainText("2026/12/26 09:30:00")
})

for (const cron of [
  "59/1 * * * *",
  "59/5 * * * *",
  "30 23/3 * * 1-5",
  "30 9 1 * *",
  "30 9 * 12 *",
  "30 9 * * MON",
  "30 9 * * * 15",
  "60 9 * * *",
]) {
  test(`unsupported schedule ${cron} shows saved cron without a preview`, async ({
    page,
  }) => {
    await prepareJobPage(page, cron, friday)
    const row = page.getByRole("row", { name: /Weekday trace review/ })
    await expect(row.getByText(cron, { exact: true })).toBeVisible()
    await expect(row).toContainText("Awaiting first run")
    if (cron === "30 9 1 * *") {
      await row.locator('button[aria-pressed="true"]').click()
      await expect(row.locator("td").nth(4)).toHaveText("-")
      await row.locator('button[aria-pressed="false"]').click()
      await expect(row.locator("td").nth(4)).toHaveText("Awaiting first run")
    }
  })
}

async function openEditor(
  page: Page,
  scheduleCron: string | null = weekdayCron
) {
  const { job } = await prepareJobPage(page, scheduleCron)
  await page.getByRole("cell", { name: job.name }).click()
  await page.getByRole("button", { name: "Edit", exact: true }).click()
  return page.getByRole("dialog", { name: "Edit Diagnosis Job" })
}

async function save(page: Page) {
  const request = page.waitForRequest(
    (request) =>
      request.method() === "PATCH" &&
      request.url().endsWith("/diagnose/jobs/job-a/configuration")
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
  expect(patch.dataset_query).toEqual({})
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

test("a failed configuration save retains edits and retries only the joint write", async ({
  page,
}) => {
  const editor = await openEditor(page)
  const range = editor.getByPlaceholder(
    uiText("en-US", "diagnose.job.drawer.durationExample30")
  )
  await expect(range).toHaveValue("2m")
  await range.fill("10m")
  const writes: string[] = []
  page.on("request", (request) => {
    if (request.method() !== "GET" && request.url().includes("/diagnose/")) {
      writes.push(new URL(request.url()).pathname)
    }
  })
  const endpoint = "/api/v1/spaces/space-a/diagnose/jobs/job-a/configuration"
  await page.route(
    "**" + endpoint,
    (route) =>
      route.fulfill({
        status: 409,
        json: { code: 4090, message: "Configuration conflict" },
      }),
    { times: 1 }
  )
  await editor.getByRole("button", { name: "Save", exact: true }).click()
  await expect(
    page.getByText("Configuration conflict", { exact: true })
  ).toBeVisible()
  await expect(range).toHaveValue("10m")
  expect(writes).toEqual([endpoint])
  expect(await save(page)).toMatchObject({
    dataset_uuid: "dataset-a",
    dataset_query: { time_range: "10m" },
  })
  expect(writes).toEqual([endpoint, endpoint])
})

test("reopening a cached job fetches current settings and a scan-only save preserves a concurrent rename", async ({
  page,
}) => {
  const { job, dataset } = await prepareJobPage(page)
  const row = page.getByRole("cell", { name: job.name })
  const edit = page.getByRole("button", { name: "Edit", exact: true })
  const editor = page.getByRole("dialog", { name: "Edit Diagnosis Job" })
  const name = editor.getByPlaceholder("For example: daily full scan")
  const range = editor.getByPlaceholder(
    uiText("en-US", "diagnose.job.drawer.durationExample30")
  )

  await row.click()
  await edit.click()
  await expect(name).toHaveValue(job.name)
  await editor.getByRole("button", { name: "Close", exact: true }).click()
  await row.click()
  await expect(edit).toBeVisible()
  job.name = "Renamed before reopening"
  dataset.spec.query.time_range = "5m"
  // Hold the fresh GET while the previous values are still cached.
  let release!: () => void
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const path = "**/diagnose/jobs/job-a"
  await page.route(
    path,
    async (route) => {
      await gate
      await route.fallback()
    },
    { times: 1 }
  )
  const freshRead = page.waitForRequest(
    (request) =>
      request.method() === "GET" &&
      request.url().endsWith("/diagnose/jobs/job-a")
  )
  try {
    await edit.click()
    await freshRead
    await expect(
      editor.getByRole("button", { name: "Save", exact: true })
    ).toBeDisabled()
  } finally {
    release()
  }
  await expect(name).toHaveValue(job.name)
  await expect(range).toHaveValue("5m")
  await range.fill("10m")
  job.name = "Renamed while editing"
  expect(await save(page)).toEqual({
    dataset_uuid: dataset.uuid,
    dataset_query: { time_range: "10m" },
  })
  expect(dataset.spec.query.time_range).toBe("10m")
  await expect(
    page.getByRole("cell", { name: "Renamed while editing" })
  ).toBeVisible()
})
