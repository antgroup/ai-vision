import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

type RunState =
  | "running"
  | "cancel_requested"
  | "canceling"
  | "canceled"
  | "succeeded"

async function openHistory(page: Page, language: string, manage = true) {
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: manage
      ? ["diagnosis.read", "diagnosis.job.manage"]
      : ["diagnosis.read"],
  })
  const text = (key: string) => uiText(language, "diagnose.job." + key)
  const started = "2026-12-31T08:30:00Z"
  const now = "2026-12-31T08:31:00Z"
  await page.clock.setFixedTime(new Date(now))
  const job = {
    uuid: "j-review",
    name: "Response quality · 100 synthetic samples",
    space_uuid: "space-a",
    agent_uuid: "agent",
    trigger_type: "manual",
    status: "enabled",
    dataset_uuid: "ds-review",
    diagnoser_uuids: [],
    spec: {},
    gmt_create: started,
    gmt_modified: started,
  }
  let status: RunState = "running"
  let requests = 0
  let conflict = false
  const task = () => ({
    uuid: "t-review",
    job_uuid: job.uuid,
    status,
    scheduled_at: started,
    started_at: started,
    finished_at: status === "canceled" || status === "succeeded" ? now : null,
    worker: "worker-1",
    attempt: 1,
    msg: "",
    stats: null,
    gmt_create: started,
    gmt_modified: started,
    judge_request_summary_state:
      status === "running" ? "not_enabled" : "available",
    judge_request_summary:
      status === "running"
        ? null
        : {
            reserved_slots: 2,
            response_confirmed_attempts: status === "canceled" ? 2 : 1,
            unknown_attempts: status === "canceled" ? 0 : 1,
            request_error_attempts: 0,
            total_cap: null,
            per_case_cap: null,
            input_tokens: null,
            output_tokens: status === "canceled" ? 0 : null,
            total_tokens: null,
            usage_known_attempts: {
              input_tokens: 1,
              output_tokens: status === "canceled" ? 2 : 1,
              total_tokens: 0,
            },
            known_token_totals: {
              input_tokens: 7,
              output_tokens: 0,
              total_tokens: 0,
            },
          },
  })
  await page.route("**/spaces/space-a/members", (route) =>
    route.fulfill({ json: { code: 0, data: { items: [] } } })
  )
  await page.route("**/spaces/space-a/diagnose/**", (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const ok = (data: unknown, code = 200) =>
      route.fulfill({
        status: code,
        json: { code: 0, message: "success", data },
      })
    if (path.endsWith("/jobs")) return ok({ items: [job], total: 1 })
    if (path.endsWith("/tasks")) return ok({ items: [task()], total: 1 })
    if (path.endsWith("/tasks/t-review")) return ok(task())
    if (path.endsWith("/tasks/t-review/cancel")) {
      expect(request.method()).toBe("POST")
      expect(request.headers()["x-csrftoken"]).toBe("fixture-csrf")
      requests++
      if (conflict) {
        status = "succeeded"
        return route.fulfill({
          status: 409,
          json: { code: 4090, message: "Conflict" },
        })
      }
      status = "cancel_requested"
      return ok(task(), 202)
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
    name: text("executionHistory"),
    exact: true,
  })
  await history.getByRole("row").filter({ hasText: "t-review" }).click()
  const dialog = page.getByRole("dialog", {
    name: text("task.title"),
    exact: true,
  })
  await expect(
    dialog.getByText(text("taskStatus.running"), { exact: true })
  ).toBeVisible()
  return {
    dialog,
    history,
    text,
    cancel: dialog.getByRole("button", {
      name: text("task.cancel"),
      exact: true,
    }),
    remove: dialog.getByRole("button", {
      name: text("task.delete"),
      exact: true,
    }),
    transition: (next: RunState) => {
      status = next
    },
    completeFirst: () => {
      conflict = true
    },
    requests: () => requests,
  }
}

for (const language of ["en-US", "zh-CN", "ja-JP"]) {
  test(`${language}: history distinguishes acceptance, draining and final cancellation`, async ({
    page,
  }, info) => {
    if (language === "zh-CN") {
      await page.addInitScript(() => localStorage.setItem("theme", "dark"))
    }
    const run = await openHistory(page, language)
    const { dialog, history, text, cancel, remove } = run
    await expect(cancel).toBeVisible()
    await page.screenshot({
      path: info.outputPath("running.png"),
      animations: "disabled",
    })
    await cancel.focus()
    await page.keyboard.press("Enter")
    await expect(
      dialog.getByText(text("taskStatus.cancel_requested"), { exact: true })
    ).toBeVisible()
    await expect(
      page.getByText(text("task.cancelSuccess"), { exact: true })
    ).toHaveCount(0)
    await expect(cancel).toHaveCount(0)
    await expect(remove).toHaveCount(0)
    await page.screenshot({
      path: info.outputPath("accepted.png"),
      animations: "disabled",
    })
    await page.keyboard.press("Escape")
    const accepted = history.getByText(text("taskStatus.cancel_requested"), {
      exact: true,
    })
    await expect(accepted).toBeVisible()
    await page.screenshot({
      path: info.outputPath("history.png"),
      animations: "disabled",
    })
    await accepted.click()
    await expect(
      dialog.getByText(text("task.stopHint.cancel_requested"))
    ).toBeVisible()
    await expect(cancel).toHaveCount(0)
    run.transition("canceling")
    await expect(
      dialog.getByText(text("task.stopHint.canceling"))
    ).toBeVisible()
    await expect(remove).toHaveCount(0)
    if (language === "ja-JP") {
      await page.setViewportSize({ width: 390, height: 640 })
      expect(
        await dialog.evaluate(
          (node) => node.scrollWidth <= node.clientWidth + 1
        )
      ).toBe(true)
    }
    await page.screenshot({
      path: info.outputPath("draining.png"),
      animations: "disabled",
    })
    run.transition("canceled")
    await expect(
      dialog.getByText(text("taskStatus.canceled"), { exact: true })
    ).toBeVisible()
    await expect(remove).toBeVisible()
    await expect(
      dialog.locator('[data-budget-field="response_confirmed_attempts"]')
    ).toHaveText("2")
    const usage = (field: string) =>
      dialog
        .getByText(uiText(language, "diagnose.quick.budget." + field), {
          exact: true,
        })
        .locator("..")
        .locator("dd")
    await expect(usage("input_tokens")).toContainText("7 (1/2)")
    await expect(usage("output_tokens")).toHaveText("0")
    await expect(usage("total_tokens")).toHaveText(
      uiText(language, "diagnose.quick.budget.unknown")
    )
    await usage("total_tokens").scrollIntoViewIfNeeded()
    await expect(usage("total_tokens")).toBeInViewport()
    await page.screenshot({
      path: info.outputPath("canceled.png"),
      animations: "disabled",
    })
    await page.keyboard.press("Escape")
    await expect(
      history.getByText(text("taskStatus.canceled"), { exact: true })
    ).toBeVisible()
    expect(run.requests()).toBe(1)
  })
}

test("read-only history cannot request cancellation", async ({ page }) => {
  const run = await openHistory(page, "en-US", false)
  await expect(run.cancel).toHaveCount(0)
  expect(run.requests()).toBe(0)
})

test("when completion wins, refresh the terminal task and report the conflict", async ({
  page,
}) => {
  const run = await openHistory(page, "en-US")
  run.completeFirst()
  await run.cancel.click()
  await expect(page.getByText(run.text("task.cancelConflict"))).toBeVisible()
  await expect(
    run.dialog.getByText(run.text("taskStatus.succeeded"), { exact: true })
  ).toBeVisible()
  await expect(run.cancel).toHaveCount(0)
  expect(run.requests()).toBe(1)
})
