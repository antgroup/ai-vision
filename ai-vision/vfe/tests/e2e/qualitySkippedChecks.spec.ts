import { expect, test } from "@playwright/test"
import { qualityPage } from "./qualityOverview.fixtures"
import { uiText } from "./traceLabs.fixtures"

import type { DiagnosisStatsResponse } from "../../src/components/diagnose/types"

const skippedTrace = "a1111111111111111111111111111111"
const scoredTrace = "b2222222222222222222222222222222"
const statsFixture = (mixed = false): DiagnosisStatsResponse => {
  const good = Number(mixed)
  const categories = ["outcome", "process", "safety", "system"].map((id) => ({
    id,
    name: id,
    score: null,
    diagnosers:
      id === "outcome"
        ? [
            {
              uuid: "delivery",
              name: "Actual Delivery Check",
              weight: 1,
              score: null,
              score_role: "quality" as const,
              metrics: [
                {
                  id: "task_completion",
                  name: "Delivery",
                  total: good,
                  good,
                  bad: 0,
                  failed: 0,
                  skipped: 1,
                  score: null,
                },
              ],
            },
          ]
        : [],
  }))
  return {
    categories: categories.map(({ id, name }) => ({ id, name })),
    tasks: [
      {
        task_uuid: "batch",
        time: "2026-10-28T10:00:00",
        target_type: "trace",
        target_count: 1 + good,
        schema_version: 3,
        score_policy_version: "lightweight-v1",
        source_complete: true,
        definition_source: "task_snapshot",
        skip_reasons: { delivery: { missing_required_evidence: 1 } },
        check_examples: {
          skipped: [
            {
              trace_id: skippedTrace,
              diagnoser_uuid: "delivery",
              reason: "missing_required_evidence",
              phase: "applicability",
              evidence: ["executed_artifact"],
            },
          ],
          evaluated: mixed
            ? [
                {
                  trace_id: scoredTrace,
                  diagnoser_uuid: "delivery",
                  good: 1,
                  bad: 0,
                },
              ]
            : [],
        },
        global: { score: null, categories },
      },
    ],
  }
}

test.use({
  timezoneId: "UTC",
  permissions: ["clipboard-read", "clipboard-write"],
})

for (const [scenario, language] of [
  ["all-skipped", "en-US"],
  ["mixed", "en-US"],
  ["historical", "en-US"],
  ["all-skipped", "zh-CN"],
  ["all-skipped", "ja-JP"],
]) {
  test(`${scenario} · ${language}`, async ({ page }, testInfo) => {
    const stats = statsFixture(scenario === "mixed")
    if (scenario === "historical") delete stats.tasks[0].check_examples
    const fixture = await qualityPage(page, language, "overview", {
      stats,
      taskUuid:
        scenario === "historical" ? stats.tasks[0].task_uuid : undefined,
      timeRange: { range: "7d" },
      triggerName: uiText(language, "timeFilter.presets.7d"),
    })
    const section = page.getByRole("region", {
      name: uiText(language, "diagnose.skippedChecks.title"),
    })
    await expect(section).toBeVisible()
    const scoreCard = page.locator("article[data-quality-guide=scores]")
    await expect(scoreCard.locator("strong")).toHaveText("—")
    expect((await section.boundingBox())!.y).toBeLessThan(
      (await scoreCard.boundingBox())!.y
    )
    if (scenario === "historical") {
      expect(
        fixture.statsRequests.some(
          (url) =>
            url.searchParams.get("job_uuid") === "job" &&
            url.searchParams.get("task_uuid") === stats.tasks[0].task_uuid
        )
      ).toBe(true)
      await expect(section).toContainText(
        uiText(language, "diagnose.skippedChecks.historical")
      )
      await expect(section).not.toContainText(skippedTrace)
      await expect(section).not.toContainText("Text Response Check")
    } else {
      await expect(section).toContainText(
        uiText(language, "diagnose.skippedChecks.help.executed_artifact")
      )
      const skipped = section
        .getByRole("listitem")
        .filter({ hasText: skippedTrace })
      await expect(skipped).toContainText("Actual Delivery Check")
      await skipped.getByRole("button").click()
      expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
        skippedTrace
      )
      if (scenario === "mixed") {
        const judged = section
          .getByRole("listitem")
          .filter({ hasText: scoredTrace })
        await expect(judged).toContainText("100.0 / 100")
        await expect(judged).not.toContainText("Delivery evidence is missing")
      } else await expect(section).not.toContainText(scoredTrace)
    }
    await page.screenshot({
      path: testInfo.outputPath(`after-${scenario}-${language}.png`),
      animations: "disabled",
    })
    expect(fixture.unexpected).toEqual([])
  })
}

test("expands retained examples and distinguishes omitted checks", async ({
  page,
}) => {
  const stats = statsFixture()
  const task = stats.tasks[0]
  task.target_count = 25
  task.skip_reasons!.delivery.missing_required_evidence = 25
  task.global.categories[0].diagnosers[0].metrics[0].skipped = 25
  const examples = task.check_examples!
  const example = examples.skipped[0]
  examples.skipped = Array.from({ length: 20 }, (_, i) => ({
    ...example,
    trace_id: `trace-${i + 1}`,
  }))
  await qualityPage(page, "en-US", "overview", {
    stats,
    timeRange: { range: "7d" },
    triggerName: "Last 7 days",
  })
  const section = page.getByRole("region", { name: "Skipped checks" })
  await expect(section).toContainText("20 of 25")
  const more = section.getByText("Show 17 more")
  const last = section.getByText("Trace trace-20", { exact: true })
  await expect(last).toBeHidden()
  await more.focus()
  await page.keyboard.press("Enter")
  await expect(last).toBeVisible()
  await page.keyboard.press("Enter")
  await expect(last).toBeHidden()
})
