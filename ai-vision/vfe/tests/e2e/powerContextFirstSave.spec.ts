import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const language = "zh-CN"
const label = (name: string) => uiText(language, "pcOutcome." + name)

async function openFirstBinding(page: Page, admin: boolean) {
  await prepare(page, language)
  const spacePermissions = [
    "telemetry.trace.read",
    "telemetry.trace.read_sensitive",
  ]
  if (admin) spacePermissions.push("space.settings.manage")
  await mcpPage(page, { traceDetail: true, navigate: false, spacePermissions })
  const base = "**/integrations/powercontext/agents/agent"
  const server = "https://pc.example.test"
  const state = {
    scope: "",
    question: "How do I run the tests?",
    reply: "Run npm test.",
    observations: [] as { text: string }[],
    sourceId: "bound-source",
    previewFailed: false,
    timeout: false,
    submissions: [] as string[],
    bindings: [] as string[],
  }
  await page.route(base + "/binding", (route) => {
    const request = route.request()
    if (request.method() === "POST") {
      expect(request.postDataJSON()).toEqual({ revision: 3 })
      state.scope = "scp_new"
      state.bindings.push(state.scope)
      return route.fulfill({
        json: { code: 0, data: { scope: { id: state.scope }, revision: 4 } },
      })
    }
    expect(request.method()).toBe("PUT")
    const body = request.postDataJSON()
    expect(body).toEqual({ server, revision: 3, scope_id: expect.any(String) })
    state.bindings.push(body.scope_id)
    if (body.scope_id === "missing")
      return route.fulfill({
        status: 502,
        json: { code: 502, message: "Unknown Scope" },
      })
    state.scope = body.scope_id
    return route.fulfill({
      json: { code: 0, data: { scope: { id: state.scope }, revision: 4 } },
    })
  })
  await page.route(base + "/traces/labs-trace/preview", (route) => {
    if (state.previewFailed)
      return route.fulfill({
        status: 503,
        json: { code: 503, message: "Preview unavailable" },
      })
    return route.fulfill({
      json: {
        code: 0,
        data: {
          server,
          agent: "Codex",
          revision: state.scope ? 4 : 3,
          scope: state.scope ? { id: state.scope } : null,
          source_id: state.scope ? state.sourceId : "initial-source",
          outcome: {
            objective: state.question,
            summary: state.reply,
            status: "unknown",
            observations: state.observations,
          },
        },
      },
    })
  })
  await page.route(base + "/traces/labs-trace/submit", (route) => {
    const { source_id } = route.request().postDataJSON()
    state.submissions.push(source_id)
    if (state.timeout) return route.abort("timedout")
    if (source_id !== state.sourceId)
      return route.fulfill({
        status: 409,
        json: { code: 409, message: "Preview stale" },
      })
    return route.fulfill({
      json: {
        code: 0,
        data: { source_id, scope_id: state.scope },
      },
    })
  })
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")
  const save = page
    .getByTestId("native-trace-header")
    .getByRole("button", { name: label("save") })
  await save.click()
  const panel = page.getByRole("region", { name: label("save") })
  await expect(page.getByRole("dialog")).toHaveCount(1)
  await expect(save).toHaveAttribute("aria-expanded", "true")
  await expect(panel.getByText(state.question)).toBeVisible()
  await expect(panel.getByText(state.reply)).toBeVisible()
  await expect(panel.getByText(label("firstBindingHint"))).toBeVisible()
  if (admin)
    await expect(
      panel.getByRole("radio", { name: label("createScope") })
    ).toBeChecked()
  else await expect(panel.getByRole("radio")).toHaveCount(0)
  const existing = panel.getByRole("radio", { name: label("existingScope") })
  const bind = panel.getByRole("button", { name: label("bindAndPreview") })
  const cancel = panel.getByRole("button", {
    name: uiText(language, "common.cancel"),
  })
  const confirm = panel.getByRole("button", { name: label("confirm") })
  async function expectPreview(scope: string) {
    await expect(bind).toHaveCount(0)
    await expect(panel.getByRole("radio")).toHaveCount(0)
    await expect(panel.getByText(state.question)).toBeVisible()
    await expect(panel.getByText(server)).toBeVisible()
    await expect(panel.getByText(scope)).toBeVisible()
    await expect(confirm).toBeEnabled()
    await expect(cancel).toBeEnabled()
    expect(state.submissions).toEqual([])
  }
  return { panel, existing, state, save, bind, cancel, confirm, expectPreview }
}

test("a member can create a dedicated Scope and cancel without submitting", async ({
  page,
}) => {
  const { existing, state, save, bind, cancel, confirm, expectPreview, panel } =
    await openFirstBinding(page, false)
  await expect(existing).toHaveCount(0)
  await bind.click()
  await expectPreview("scp_new")
  await cancel.click()
  await expect(save).toBeFocused()
  await save.click()
  await expectPreview("scp_new")
  await confirm.click()
  await expect(panel.getByRole("status")).toHaveText(label("submitted"))
  expect(state.bindings).toEqual(["scp_new"])
  expect(state.submissions).toEqual(["bound-source"])
})

test("an invalid Scope stays in setup and a valid binding previews fresh data", async ({
  page,
}) => {
  const { panel, existing, state, bind, confirm, expectPreview } =
    await openFirstBinding(page, true)
  await existing.check()
  await expect(bind).toBeDisabled()
  const input = panel.getByLabel("Scope ID")
  await input.fill("missing")
  await bind.click()
  await expect(panel.getByRole("alert")).toContainText("Unknown Scope")
  await expect(input).toHaveValue("missing")
  expect(state.submissions).toEqual([])
  await input.fill(" scp_prior ")
  state.question = "Updated question"
  await bind.click()
  await expectPreview("scp_prior")
  await confirm.click()
  await expect(panel.getByRole("status")).toHaveText(label("submitted"))
  expect(state.bindings).toEqual(["missing", "scp_prior"])
  expect(state.submissions).toEqual(["bound-source"])
})

test("cancel before binding makes no changes, cancel after binding keeps the Scope", async ({
  page,
}) => {
  const { existing, state, save, cancel, bind, expectPreview, panel } =
    await openFirstBinding(page, true)
  await cancel.click()
  await expect(save).toBeFocused()
  expect(state.bindings).toEqual([])
  expect(state.submissions).toEqual([])

  await save.click()
  await existing.check()
  await panel.getByLabel("Scope ID").fill("scp_prior")
  await bind.click()
  await expectPreview("scp_prior")
  await cancel.click()
  await expect(save).toBeFocused()
  await save.click()
  await expectPreview("scp_prior")
  expect(state.bindings).toEqual(["scp_prior"])
})

test("a stale submission requires a fresh preview showing the new target and reply", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1200, height: 760 })
  const { state, panel, bind, confirm, expectPreview } = await openFirstBinding(
    page,
    false
  )
  state.observations = Array.from({ length: 18 }, (_, i) => ({
    text: "Tool step " + (i + 1),
  }))
  await bind.click()
  await expectPreview("scp_new")
  await panel.getByText(label("observations")).click()
  await panel.getByText("Tool step 18").scrollIntoViewIfNeeded()
  await expect(panel.getByText(state.reply)).not.toBeInViewport()

  state.scope = "scp_changed"
  state.reply = "Run pnpm test instead."
  state.sourceId = "changed-source"
  await confirm.click()
  await expect(panel.getByRole("alert")).toHaveText(label("previewStale"))
  await expect(confirm).toBeDisabled()
  const reload = panel.getByRole("button", { name: label("reload") })
  state.previewFailed = true
  await reload.click()
  await expect(panel.getByRole("alert")).toHaveText("Preview unavailable")
  await expect(confirm).toBeDisabled()

  state.previewFailed = false
  await reload.click()
  await expect(panel.getByText(label("targetChanged"))).toBeInViewport()
  await expect(panel.getByText("scp_changed")).toBeInViewport()
  await expect(panel.getByText(state.reply)).toBeInViewport()
  await expect(confirm).toBeEnabled()
  expect(state.submissions).toEqual(["bound-source"])
  await confirm.click()
  await expect(panel.getByRole("status")).toHaveText(label("submitted"))
  expect(state.submissions).toEqual(["bound-source", "changed-source"])
})

test("a transient timeout allows an identical retry without a refresh", async ({
  page,
}) => {
  const { state, panel, bind, confirm, expectPreview } = await openFirstBinding(
    page,
    false
  )
  await bind.click()
  await expectPreview("scp_new")
  state.timeout = true
  await confirm.click()
  await expect(panel.getByRole("alert")).toBeVisible()
  await expect(confirm).toBeEnabled()
  state.timeout = false
  await confirm.click()
  await expect(panel.getByRole("status")).toHaveText(label("submitted"))
  expect(state.submissions).toEqual(["bound-source", "bound-source"])
})

test("narrow trace keeps the save action reachable and returns focus without dismissing the trace", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 760 })
  const { state, save, panel, existing, bind, confirm, expectPreview } =
    await openFirstBinding(page, true)
  await existing.check()
  const input = panel.getByLabel("Scope ID")
  await input.fill("scp_prior")
  await expect(bind).toBeInViewport()
  await page.keyboard.press("Escape")
  await expect(panel).toHaveCount(0)
  await expect(save).toBeFocused()
  expect(state.bindings).toEqual([])
  state.reply = "Trace details ".repeat(300)
  await save.click()
  await bind.click()
  await expectPreview("scp_new")
  await expect(confirm).toBeInViewport()
  await expect(page.getByRole("dialog")).toHaveCount(1)
  await page.keyboard.press("Escape")
  await expect(save).toBeFocused()
  expect(state.submissions).toEqual([])
})

test("a pending binding or submission cannot be dismissed or sent twice", async ({
  page,
}) => {
  const { bind, confirm, panel, state, expectPreview } = await openFirstBinding(
    page,
    false
  )
  const close = page
    .getByTestId("native-trace-header")
    .getByRole("button", {
      name: uiText(language, "common.close"),
      exact: true,
    })
  for (const step of ["binding", "submit"]) {
    const { promise, resolve } = Promise.withResolvers<void>()
    const path =
      "**/integrations/powercontext/agents/agent/" +
      (step === "binding" ? "binding" : "traces/labs-trace/submit")
    await page.route(
      path,
      async (route) => {
        await promise
        await route.fallback()
      },
      { times: 1 }
    )
    const pending = page.waitForRequest(path)
    await (step === "binding" ? bind : confirm).click()
    await pending
    try {
      await expect(
        panel.getByRole("button", { name: uiText(language, "common.cancel") })
      ).toBeDisabled()
      await close.click()
      await expect(panel).toBeVisible()
      await page.keyboard.press("Escape")
      await expect(panel).toBeVisible()
    } finally {
      resolve()
    }
    if (step === "binding") await expectPreview("scp_new")
  }
  await expect(panel.getByRole("status")).toHaveText(label("submitted"))
  expect(state.bindings).toEqual(["scp_new"])
  expect(state.submissions).toEqual(["bound-source"])
})
