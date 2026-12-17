import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

test("bind an existing Scope before the first trace and edit the binding", async ({
  page,
}) => {
  const language = "zh-CN"
  const text = (key: string) => uiText(language, key)
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["space.settings.manage"],
  })
  const id = "33a977a2-8d7d-4b68-b6ab-0992f067d432"
  const server = "https://pc.example.test"
  const base = "**/api/v1/spaces/space-a/integrations/powercontext"
  let revision = 1
  const scopes: Record<string, { id: string }> = { codex: { id: "scp_codex" } }
  const writes: unknown[] = []
  await page.route("**/api/v2/spaces/space-a/agents", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            { uuid: "codex", agent_product: "Codex", agent_name: "Codex" },
            { uuid: id, agent_product: "MyBot", agent_name: "MyBot" },
            {
              uuid: "off",
              agent_product: "Disabled",
              agent_name: "Disabled",
              status: 0,
            },
            {
              uuid: "service",
              agent_product: "PowerContext",
              agent_name: "Server",
            },
          ],
          agent_types: [
            {
              agent_product: "PowerContext",
              agent_name: "Server",
              capabilities: { service_identity: true },
            },
          ],
        },
      },
    })
  )
  await page.route(base + "/connection", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          server,
          servers: [server],
          revision,
          agent_scopes: scopes,
          has_token: true,
        },
      },
    })
  )
  await page.route(base + "/agents/" + id + "/binding", (route) => {
    const request = route.request()
    expect(request.method()).toBe("PUT")
    const body = request.postDataJSON()
    writes.push(body)
    if (body.scope_id === "missing")
      return route.fulfill({
        status: 502,
        json: { code: 502, message: "Scope unavailable" },
      })
    scopes[id] = { id: body.scope_id }
    revision++
    return route.fulfill({
      json: { code: 0, data: { revision, scope: scopes[id] } },
    })
  })
  await page.goto("/powercontext?spaceId=space-a")
  const add = page.getByRole("button", { name: text("pcOutcome.addBinding") })
  await add.click()
  const dialog = page.getByRole("dialog")
  const submit = dialog.getByRole("button", { name: text("pcOutcome.bind") })
  const scope = dialog.getByLabel("Scope ID")
  await expect(submit).toBeDisabled()
  await dialog.getByRole("combobox").click()
  await expect(page.getByRole("option")).toHaveCount(1)
  await page.getByRole("option", { name: /MyBot/ }).click()
  await expect(submit).toBeDisabled()
  await scope.fill("missing")
  await submit.click()
  await expect(dialog.getByRole("alert")).toContainText("Scope unavailable")
  await scope.fill(" scp_existing ")
  await submit.click()
  const row = page.getByRole("row").filter({ hasText: "MyBot" })
  await expect(row).toContainText("scp_existing")
  await expect(add).toBeDisabled()
  await row.getByRole("button", { name: text("common.edit") }).click()
  await expect(dialog.getByRole("combobox")).toHaveCount(0)
  await expect(scope).toHaveValue("scp_existing")
  await scope.fill("scp_changed")
  await submit.click()
  await expect(row).toContainText("scp_changed")
  await expect(page.getByText("scp_codex", { exact: true })).toBeVisible()
  expect(writes).toEqual([
    { server, scope_id: "missing", revision: 1 },
    { server, scope_id: "scp_existing", revision: 1 },
    { server, scope_id: "scp_changed", revision: 2 },
  ])
})
