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
    submitResponse: Promise.resolve(),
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
  await page.route(base + "/traces/labs-trace/submit", async (route) => {
    const { source_id } = route.request().postDataJSON()
    state.submissions.push(source_id)
    await state.submitResponse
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
  const dialog = page.getByRole("dialog")
  await expect(
    dialog.getByRole("radio", { name: label("createScope") })
  ).toBeChecked()
  const existing = dialog.getByRole("radio", { name: label("existingScope") })
  await expect(dialog).toHaveAccessibleName(label("firstBinding"))
  await expect(dialog.getByText(state.question)).toHaveCount(0)
  const bind = dialog.getByRole("button", { name: label("bindAndPreview") })
  const cancel = dialog.getByRole("button", {
    name: uiText(language, "common.cancel"),
  })
  const confirm = dialog.getByRole("button", { name: label("confirm") })
  async function expectPreview(scope: string) {
    await expect(dialog).toHaveAccessibleName(label("preview"))
    await expect(dialog.getByRole("radio")).toHaveCount(0)
    await expect(dialog.getByText(state.question)).toBeVisible()
    await expect(dialog.getByText(server + " · " + scope)).toBeVisible()
    await expect(confirm).toBeEnabled()
    await expect(cancel).toBeEnabled()
    expect(state.submissions).toEqual([])
  }
  return { dialog, existing, state, save, bind, cancel, confirm, expectPreview }
}

test("a member can create a dedicated Scope and cancel without submitting", async ({
  page,
}) => {
  const {
    existing,
    state,
    save,
    bind,
    cancel,
    confirm,
    expectPreview,
    dialog,
  } = await openFirstBinding(page, false)
  await expect(existing).toBeDisabled()
  await bind.click()
  await expectPreview("scp_new")
  await cancel.click()
  await expect(save).toBeFocused()
  await save.click()
  await expectPreview("scp_new")
  await confirm.click()
  await expect(dialog).toHaveAccessibleName(label("submitted"))
  expect(state.bindings).toEqual(["scp_new"])
  expect(state.submissions).toEqual(["bound-source"])
})

test("an invalid Scope stays in setup and a valid binding previews fresh data", async ({
  page,
}) => {
  const { dialog, existing, state, bind, confirm, expectPreview } =
    await openFirstBinding(page, true)
  await existing.check()
  await expect(bind).toBeDisabled()
  const input = dialog.getByLabel("Scope ID")
  await input.fill("missing")
  await bind.click()
  await expect(dialog.getByRole("alert")).toContainText("Unknown Scope")
  await expect(input).toHaveValue("missing")
  expect(state.submissions).toEqual([])
  await input.fill(" scp_prior ")
  state.question = "Updated question"
  await bind.click()
  await expectPreview("scp_prior")
  await confirm.click()
  await expect(dialog).toHaveAccessibleName(label("submitted"))
  expect(state.bindings).toEqual(["missing", "scp_prior"])
  expect(state.submissions).toEqual(["bound-source"])
})

test("cancel before binding makes no changes, cancel after binding keeps the Scope", async ({
  page,
}) => {
  const { existing, state, save, cancel, bind, expectPreview, dialog } =
    await openFirstBinding(page, true)
  await cancel.click()
  await expect(save).toBeFocused()
  expect(state.bindings).toEqual([])
  expect(state.submissions).toEqual([])

  await save.click()
  await existing.check()
  await dialog.getByLabel("Scope ID").fill("scp_prior")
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
  const { state, dialog, bind, confirm, expectPreview } =
    await openFirstBinding(page, false)
  state.observations = Array.from({ length: 18 }, (_, i) => ({
    text: "Tool step " + (i + 1),
  }))
  await bind.click()
  await expectPreview("scp_new")
  await dialog.getByText("Tool step 18").scrollIntoViewIfNeeded()
  await expect(dialog.getByText(state.reply)).not.toBeInViewport()

  state.scope = "scp_changed"
  state.reply = "Run pnpm test instead."
  state.sourceId = "changed-source"
  await confirm.click()
  await expect(dialog.getByRole("alert")).toHaveText(label("previewStale"))
  await expect(confirm).toBeDisabled()
  const reload = dialog.getByRole("button", { name: label("reload") })
  state.previewFailed = true
  await reload.click()
  await expect(dialog.getByRole("alert")).toHaveText("Preview unavailable")
  await expect(confirm).toBeDisabled()

  state.previewFailed = false
  await reload.click()
  await expect(dialog.getByText(label("targetChanged"))).toBeInViewport()
  await expect(
    dialog.getByText("https://pc.example.test · scp_changed")
  ).toBeInViewport()
  await expect(dialog.getByText(state.reply)).toBeInViewport()
  await expect(confirm).toBeEnabled()
  expect(state.submissions).toEqual(["bound-source"])
  await confirm.click()
  await expect(dialog).toHaveAccessibleName(label("submitted"))
  expect(state.submissions).toEqual(["bound-source", "changed-source"])
})

for (const result of ["success", "timeout"]) {
  test(`a pending submission keeps the dialog open until ${result}`, async ({
    page,
  }) => {
    const { state, dialog, bind, confirm, cancel, save, expectPreview } =
      await openFirstBinding(page, false)
    await bind.click()
    await expectPreview("scp_new")
    const close = dialog.getByRole("button", { name: "Close", exact: true })
    await expect(close).toBeVisible()
    const response = Promise.withResolvers<void>()
    state.submitResponse = response.promise
    state.timeout = result === "timeout"
    try {
      await confirm.click()
      await expect.poll(() => state.submissions).toEqual(["bound-source"])
      await expect(confirm).toBeDisabled()
      await expect(cancel).toBeDisabled()
      await page.keyboard.press("Escape")
      await expect(dialog).toHaveAccessibleName(label("preview"))
      await expect(close).toBeHidden()
      await page.mouse.click(5, 5)
      await expect(dialog).toHaveAccessibleName(label("preview"))
    } finally {
      response.resolve()
    }
    if (state.timeout) {
      await expect(dialog.getByRole("alert")).toBeVisible()
      await expect(confirm).toBeEnabled()
      await page.keyboard.press("Escape")
    } else {
      await expect(dialog).toHaveAccessibleName(label("submitted"))
      await expect(dialog.getByText(state.sourceId)).toBeVisible()
      await close.click()
    }
    await expect(save).toBeFocused()
    expect(state.submissions).toEqual(["bound-source"])
  })
}

test("a transient timeout allows an identical retry without a refresh", async ({
  page,
}) => {
  const { state, dialog, bind, confirm, expectPreview } =
    await openFirstBinding(page, false)
  await bind.click()
  await expectPreview("scp_new")
  state.timeout = true
  await confirm.click()
  await expect(dialog.getByRole("alert")).toBeVisible()
  await expect(confirm).toBeEnabled()
  state.timeout = false
  await confirm.click()
  await expect(dialog).toHaveAccessibleName(label("submitted"))
  expect(state.submissions).toEqual(["bound-source", "bound-source"])
})
