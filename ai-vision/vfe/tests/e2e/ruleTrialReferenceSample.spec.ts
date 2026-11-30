import { expect, test, type Page } from "@playwright/test"
import type { TrialResponse } from "../../src/components/diagnose/types"
import { mcpPage, prepare } from "./traceLabs.fixtures"

const recentTrace = "a".repeat(32)
const manualTrace = "b".repeat(32)
const lookupError = "Reference trace unavailable"
const diagnosisPath = "/api/v1/spaces/space-a/diagnose"

function sample(traceId: string, spanName: string) {
  return {
    trace_id: traceId,
    test_input: {
      trace_id: traceId,
      spans: [{ name: spanName }],
    },
  }
}

async function openRuleForm(
  page: Page,
  lookup: () => Promise<boolean>,
  {
    sandbox = false,
    firstTrial,
  }: { sandbox?: boolean; firstTrial?: Promise<void> } = {}
) {
  await prepare(page)
  await mcpPage(page, { navigate: false })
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
              description: null,
              creator_name: "Reviewer",
              owner_uuid: "reviewer",
              is_owner: true,
              can_manage_admins: true,
              can_transfer_ownership: true,
              member_count: 1,
              agent_count: 1,
              status: 1,
              gmt_create: "2026-11-17T02:00:00Z",
              role: 1,
              collaboration_enabled: true,
              permissions: [
                "diagnosis.read",
                "diagnosis.manage",
                "diagnosis.execute",
              ],
            },
          ],
        },
      },
    })
  )

  const binding = {
    connection_uuid: sandbox ? "sandbox-a" : null,
    require_sandbox: sandbox,
  }
  const connections = sandbox
    ? [
        {
          uuid: "sandbox-a",
          name: "Fixture sandbox",
          status: "ready",
          config_revision: 1,
        },
      ]
    : []
  await page.route("**/api/v1/spaces/space-a/integrations/sandbox-*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        message: "success",
        data: route.request().url().endsWith("/sandbox-binding")
          ? binding
          : { items: connections },
      },
    })
  )
  await page.route(
    "**/integrations/sandbox-connection/sandbox-a/runtime",
    (route) =>
      route.fulfill({
        json: { code: 0, message: "success", data: { ready: false } },
      })
  )

  const previews: unknown[] = []
  const trials: unknown[] = []
  await page.route(`**${diagnosisPath}/**`, async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const ok = (data: unknown) =>
      route.fulfill({ json: { code: 0, message: "success", data } })
    switch (url.pathname) {
      case `${diagnosisPath}/diagnoser/trace-sample`: {
        expect(url.searchParams.get("agent_uuid")).toBe("agent")
        const id = url.searchParams.get("trace_id")
        if (!id) return ok({ samples: [sample(recentTrace, "Recent span A")] })
        expect(id).toBe(manualTrace)
        if (await lookup())
          return ok({ samples: [sample(id, "Manual span B")] })
        return route.fulfill({
          status: 404,
          json: { code: 404, message: lookupError },
        })
      }
      case `${diagnosisPath}/diagnosers/rule/input-preview`:
        previews.push(request.postDataJSON().test_input.trace_id)
        return ok({ valid: true })
      case `${diagnosisPath}/diagnosers/rule/trial`: {
        const input = request.postDataJSON().test_input
        expect(request.headers()["x-csrftoken"]).toBe("fixture-csrf")
        trials.push(input)
        if (trials.length === 1) await firstTrial
        return ok({
          summary: "",
          verdict: "good",
          metrics: [
            {
              name: "quality",
              verdict: "good",
              reason: `Trial for ${input.trace_id}`,
              evidence: {},
            },
          ],
          execution: { status: "succeeded", code: "", msg: "", evidence: {} },
        } satisfies TrialResponse)
      }
      default:
        return ok({ items: [], total: 0 })
    }
  })

  await page.goto("/diagnosers?spaceId=space-a&agent=Codex&agent_uuid=agent")
  await page.getByRole("button", { name: "New Diagnoser", exact: true }).click()
  const form = page.getByRole("dialog", { name: "New Diagnoser" })
  await form.getByRole("tab", { name: "Rule Diagnoser" }).click()
  const traceId = form.getByRole("combobox", { name: "Trace ID" })
  const debug = form.locator("section").filter({
    has: page.getByRole("heading", { name: "Test and Validate" }),
  })
  const run = debug.getByRole("button", { name: "Run Diagnosis" })
  const requestTrace = async () => {
    await traceId.fill(manualTrace)
    await traceId.press("Enter")
  }
  await expect(traceId).toHaveValue(recentTrace)
  await expect(run).toBeEnabled()
  return { form, traceId, run, debug, requestTrace, previews, trials }
}

test("a delayed manual Trace owns the picker, preview and trial request", async ({
  page,
}, info) => {
  const pendingLookup = Promise.withResolvers<boolean>()
  const pendingTrial = Promise.withResolvers<void>()
  const { form, traceId, run, debug, requestTrace, previews, trials } =
    await openRuleForm(page, () => pendingLookup.promise, {
      sandbox: true,
      firstTrial: pendingTrial.promise,
    })
  await debug.scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("recent-trace.png"),
    animations: "disabled",
  })
  await run.click()
  await expect.poll(() => trials.length).toBe(1)
  const lookup = page.waitForRequest(
    (request) =>
      new URL(request.url()).searchParams.get("trace_id") === manualTrace
  )
  await requestTrace()
  await lookup
  await debug.scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("pending-trace.png"),
    animations: "disabled",
  })
  await expect.soft(traceId).toHaveValue(manualTrace, { timeout: 1500 })
  await expect.soft(run).toBeDisabled({ timeout: 1500 })
  await expect
    .soft(form.getByText("Loading traces", { exact: true }))
    .toBeVisible({ timeout: 1500 })
  await form.getByRole("button", { name: "View Trace Structure" }).click()
  const picker = page.getByRole("dialog", { name: "Explore trace structure" })
  await expect
    .soft(picker.getByRole("combobox", { name: "Trace ID" }))
    .toHaveValue(manualTrace, { timeout: 1500 })
  await expect
    .soft(picker.getByText("Recent span A").first())
    .toHaveCount(0, { timeout: 1500 })
  await page.keyboard.press("Escape")
  await expect(picker).toHaveCount(0)

  const oldResult = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith("/rule/trial")
  )
  pendingTrial.resolve()
  await oldResult
  await expect
    .soft(form.getByText(`Trial for ${recentTrace}`))
    .toHaveCount(0, { timeout: 1500 })
  pendingLookup.resolve(true)
  await expect(run).toBeEnabled()
  await expect
    .soft(form.getByText(`Trial for ${recentTrace}`))
    .toHaveCount(0, { timeout: 1500 })
  await debug.scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("resolved-trace.png"),
    animations: "disabled",
  })
  await run.click()
  await expect
    .poll(() => trials)
    .toEqual([
      {
        ...sample(recentTrace, "Recent span A").test_input,
        runtime_type: "codex",
      },
      {
        ...sample(manualTrace, "Manual span B").test_input,
        runtime_type: "codex",
      },
    ])
  expect(previews).toEqual([recentTrace, manualTrace])
  await expect(form.getByText(`Trial for ${manualTrace}`)).toBeVisible()
  await expect(form.getByText(`Trial for ${recentTrace}`)).toHaveCount(0)
})

test("a failed manual Trace can be retried or replaced by an explicit recent selection", async ({
  page,
}, info) => {
  let lookups = 0
  const { form, traceId, run, debug, requestTrace, trials } =
    await openRuleForm(page, async () => {
      lookups++
      return false
    })
  const failure = page.waitForResponse(
    (response) =>
      response.status() === 404 &&
      new URL(response.url()).searchParams.get("trace_id") === manualTrace
  )
  await requestTrace()
  await failure
  await expect
    .soft(form.getByRole("alert").filter({ hasText: lookupError }))
    .toBeVisible({ timeout: 1500 })
  await debug.scrollIntoViewIfNeeded()
  await page.screenshot({
    path: info.outputPath("failed-trace.png"),
    animations: "disabled",
  })
  await expect.soft(traceId).toHaveValue(manualTrace, { timeout: 1500 })
  await expect.soft(run).toBeDisabled({ timeout: 1500 })
  expect(trials).toEqual([])

  await traceId.press("Enter")
  await expect.poll(() => lookups).toBe(2)
  await expect(form.getByText(lookupError, { exact: true })).toBeVisible()
  await expect(run).toBeDisabled()
  await form.getByRole("button", { name: "Select a recent trace" }).click()
  await page.getByRole("option", { name: recentTrace }).click()
  await expect(traceId).toHaveValue(recentTrace)
  await expect(form.getByText(lookupError, { exact: true })).toHaveCount(0)
  await run.click()
  await expect
    .poll(() => trials)
    .toEqual([
      {
        ...sample(recentTrace, "Recent span A").test_input,
        runtime_type: "codex",
      },
    ])
})
