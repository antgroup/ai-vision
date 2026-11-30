import { expect, test, type Page } from "@playwright/test"
import type { JobDTO } from "../../src/components/diagnose/types"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

async function openJob(page: Page, locale: string, manual = false) {
  await prepare(page, locale)
  await mcpPage(page, { navigate: false })
  const job: JobDTO = {
    uuid: "job-sample",
    space_uuid: "space-a",
    agent_uuid: "agent",
    name: "Trace sample",
    description: "Inspect checkout traces",
    trigger_type: manual ? "manual" : "schedule",
    schedule_cron: manual ? null : "0 * * * *",
    dataset_uuid: "sample",
    diagnoser_uuids: ["latency"],
    spec: manual ? { managed_by: "aivision.personal_diagnosis" } : {},
    status: "enabled",
    creator: "Avery",
    modifier: "Morgan",
    gmt_create: "2026-10-01T09:00:00Z",
    gmt_modified: "2026-10-02T10:00:00Z",
  }
  const rule = {
    uuid: "latency",
    space_uuid: job.space_uuid,
    type: "custom",
    mode: "rule",
    name: "Checkout latency",
    spec: {},
  }
  const query = manual
    ? {
        time_range: "3d",
        time_offset: "legacy offset",
        where: "name = 'checkout'",
      }
    : { time_range: "2m", time_offset: "1h", where: "" }
  const responses: Record<string, unknown> = {
    jobs: { items: [job], total: 1 },
    "jobs/job-sample": job,
    tasks: { items: [], total: 0 },
    diagnosers: { items: [rule], total: 1 },
    "diagnosers/latency": rule,
    datasets: { items: [], total: 0 },
    "datasets/sample": { uuid: "sample", spec: { query } },
  }
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/diagnose/**", (route) => {
    const key = new URL(route.request().url()).pathname.split("/diagnose/")[1]
    expect(route.request().method()).toBe("GET")
    expect(responses).toHaveProperty(key)
    return route.fulfill({ json: { code: 0, data: responses[key] } })
  })
  await page.goto("/diagnose-jobs?spaceId=space-a&agent=Codex&agent_uuid=agent")
  await page.getByText(job.name, { exact: true }).click()
  const drawer = page.getByRole("dialog", {
    name: uiText(locale, "diagnose.job.drawer.titleView"),
  })
  await expect(drawer.getByText(rule.name)).toBeVisible()
  return drawer
}

const hourly = {
  "en-US": [
    "Creator",
    "Scheduled · Hourly",
    "2 minutes",
    "1 hour",
    "All traces",
    "Selected diagnosers (1)",
    "Rule",
  ],
  "ja-JP": [
    "作成者",
    "定期実行 · 1 時間ごと",
    "2 分",
    "1 時間",
    "すべてのトレース",
    "選択した診断器（1）",
    "ルール",
  ],
  "zh-CN": [
    "创建者",
    "定时触发 · 每小时",
    "2分钟",
    "1小时",
    "全量",
    "已选诊断器（1）",
    "规则",
  ],
}

for (const [locale, expected] of Object.entries(hourly)) {
  test(`hourly job details follow ${locale}`, async ({ page }, info) => {
    const drawer = await openJob(page, locale)
    await expect(drawer.getByText("Inspect checkout traces")).toBeVisible()
    await expect(drawer.getByText("Avery")).toBeVisible()
    await expect(drawer.getByText("Morgan")).toBeVisible()
    await drawer.screenshot({
      path: info.outputPath("hourly.png"),
      animations: "disabled",
    })
    for (const value of expected)
      await expect(drawer.getByText(value, { exact: true })).toBeVisible()
    for (const key of [
      "detail.createdAt",
      "detail.modifiedBy",
      "detail.modifiedAt",
      "detail.description",
      "detail.trigger",
      "drawer.maxTrace",
      "drawer.range",
      "drawer.delay",
      "drawer.filter",
    ]) {
      const label = uiText(locale, `diagnose.job.${key}`)
      await expect(drawer.getByText(label, { exact: true })).toBeVisible()
    }
    await drawer
      .getByRole("button", {
        name: uiText(locale, "diagnose.job.drawer.close"),
      })
      .click()
    await expect(drawer).toHaveCount(0)
  })
}

test("manual job details preserve the platform actor, saved filter and unknown duration", async ({
  page,
}) => {
  const drawer = await openJob(page, "en-US", true)
  await expect(drawer.getByText("AI Vision", { exact: true })).toHaveCount(2)
  for (const value of [
    "Manual",
    "3 days",
    "legacy offset",
    "name = 'checkout'",
  ])
    await expect(drawer.getByText(value, { exact: true })).toBeVisible()
  await expect(drawer.getByText(/Hourly|Daily/)).toHaveCount(0)
})
