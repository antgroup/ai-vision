import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

test("switching servers requires explicit confirmation for the selected destination", async ({
  page,
}) => {
  const text = (key: string) => uiText("en-US", key)
  await prepare(page, "en-US")
  await mcpPage(page, {
    navigate: false,
    spacePermissions: ["space.settings.manage"],
  })
  const servers = [
    "https://pc.example.test",
    "https://pc2.example.test",
    "https://pc3.example.test",
  ]
  const writes: unknown[] = []
  await page.route(
    "**/api/v1/spaces/space-a/integrations/powercontext/connection",
    (route) => {
      const request = route.request()
      if (request.method() === "PUT") {
        writes.push(request.postDataJSON())
        return route.fulfill({ json: { code: 0, data: { revision: 7 } } })
      }
      return route.fulfill({
        json: {
          code: 0,
          data: {
            server: writes.length ? servers[2] : servers[0],
            servers,
            revision: writes.length ? 7 : 6,
            has_token: !writes.length,
            agent_scopes: writes.length ? {} : { agent: { id: "scp_keep" } },
          },
        },
      })
    }
  )
  await page.goto("/labs/memory?view=powercontext&spaceId=space-a")
  const configure = page.getByRole("button", {
    name: text("pcOutcome.configureConnection"),
  })
  await configure.click()
  const form = page.getByRole("form", {
    name: text("pcOutcome.configureConnection"),
  })
  const server = form.getByLabel(text("pcSettings.server"))
  const token = form.getByLabel(text("pcOutcome.token"), { exact: true })
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await expect(server).toBeFocused()
  await expect(token).toHaveAttribute(
    "placeholder",
    text("pcOutcome.keepToken")
  )
  await token.fill("discarded-on-cancel")
  await page.keyboard.press("Escape")
  await expect(configure).toBeFocused()
  await configure.click()
  await expect(token).toHaveValue("")
  await token.fill("for-original-server")
  await server.fill(servers[1])
  await expect(token).toHaveValue("")
  const submit = form.getByRole("button", {
    name: text("pcOutcome.switchServer"),
  })
  const accept = form.getByRole("checkbox", {
    name: text("pcSettings.confirmSwitch"),
  })
  await expect(submit).toBeDisabled()
  await accept.check()
  await expect(submit).toBeEnabled()
  await server.fill(servers[2])
  await expect(accept).not.toBeChecked()
  await expect(submit).toBeDisabled()
  expect(writes).toEqual([])
  await accept.check()
  await submit.click()
  await expect(form).toHaveCount(0)
  await expect(page.getByText(servers[2])).toBeVisible()
  await expect(page.getByText("scp_keep")).toHaveCount(0)
  expect(writes).toEqual([
    { server: servers[2], revision: 6, confirm_server_switch: true },
  ])
})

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
  await page.goto("/labs/memory?view=powercontext&spaceId=space-a")
  const add = page.getByRole("button", { name: text("pcOutcome.addBinding") })
  await add.click()
  await expect(add).toHaveAttribute("aria-expanded", "true")
  await page.keyboard.press("Escape")
  await expect(add).toBeFocused()
  await expect(add).toHaveAttribute("aria-expanded", "false")
  await add.click()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  const form = page.getByRole("form")
  const submit = form.getByRole("button", { name: text("pcOutcome.bind") })
  const scope = form.getByLabel("Scope ID")
  await expect(submit).toBeDisabled()
  await form.getByRole("combobox").click()
  await expect(page.getByRole("option")).toHaveCount(1)
  await page.getByRole("option", { name: /MyBot/ }).click()
  await expect(submit).toBeDisabled()
  await scope.fill("missing")
  await submit.click()
  await expect(form.getByRole("alert")).toContainText("Scope unavailable")
  await scope.fill(" scp_existing ")
  await submit.click()
  const row = page.getByRole("row").filter({ hasText: "MyBot" })
  await expect(row).toContainText("scp_existing")
  await expect(add).toBeDisabled()
  await row.getByRole("button", { name: text("common.edit") }).click()
  await expect(form.getByRole("combobox")).toHaveCount(0)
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

test("developers can browse a binding and reopen its trace without loading connection settings", async ({
  page,
}) => {
  const language = "zh-CN"
  const text = (key: string) => uiText(language, key)
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    traceDetail: true,
    spaceRole: 2,
    spacePermissions: [
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
    ],
  })
  const base = "**/api/v1/spaces/space-a/integrations/powercontext"
  const requests: string[] = []
  await page.route(base + "/**", (route) => {
    const url = route.request().url().split("/powercontext/")[1]
    requests.push(route.request().method() + " " + url)
    if (url === "bindings")
      return route.fulfill({
        json: {
          code: 0,
          data: { revision: 5, agent_scopes: { agent: { id: "scp_codex" } } },
        },
      })
    if (url === "agents/agent/saved-traces?revision=5")
      return route.fulfill({
        json: {
          code: 0,
          data: {
            items: [
              {
                source_id: "saved-source",
                trace_id: "labs-trace",
                objective: "How do I run the tests?",
                summary: "Run npm test.",
                status: "unknown",
                observations: ["Tool step 1"],
              },
            ],
            next_cursor: null,
          },
        },
      })
    return route.abort()
  })
  await page.goto("/labs/memory?view=powercontext&spaceId=space-a")
  const row = page.getByRole("row").filter({ hasText: "scp_codex" })
  await expect(row).toContainText("Codex")
  for (const key of [
    "pcOutcome.configureConnection",
    "pcOutcome.testConnection",
    "pcOutcome.addBinding",
    "common.edit",
  ]) {
    await expect(
      page.getByRole("button", { name: text(key), exact: true })
    ).toHaveCount(0)
  }
  await row.getByRole("button", { name: text("pcOutcome.viewSaved") }).click()
  await expect(page.getByRole("dialog")).toHaveCount(0)
  await expect(
    row.getByRole("button", { name: text("pcOutcome.viewSaved") })
  ).toHaveAttribute("aria-expanded", "true")
  await page.getByText("How do I run the tests?").click()
  await expect(page.getByText("Run npm test.")).toBeVisible()
  await page
    .getByRole("link", { name: text("pcOutcome.originalTrace") })
    .click()
  await expect(page.getByTestId("native-trace-header")).toBeVisible()
  const query = new URL(page.url()).searchParams
  expect(query.get("traceId")).toBe("labs-trace")
  expect(query.get("spaceId")).toBe("space-a")
  expect(query.get("agent_uuid")).toBe("agent")
  expect(requests).toEqual([
    "GET bindings",
    "GET agents/agent/saved-traces?revision=5",
  ])
})

test("members without sensitive trace or management access do not load bindings", async ({
  page,
}) => {
  await prepare(page, "en-US")
  await mcpPage(page, {
    navigate: false,
    spaceRole: 3,
    spacePermissions: ["telemetry.trace.read"],
  })
  const requests: string[] = []
  await page.route("**/integrations/powercontext/**", (route) => {
    requests.push(route.request().url())
    return route.abort()
  })
  await page.goto("/labs/memory?view=powercontext&spaceId=space-a")
  await expect(
    page.getByText(uiText("en-US", "pcOutcome.noAccess"))
  ).toBeVisible()
  expect(requests).toEqual([])
})

test("service identities do not offer to save a task trace", async ({
  page,
}) => {
  await prepare(page, "ja-JP")
  await mcpPage(page, {
    navigate: false,
    traceDetail: true,
    spacePermissions: [
      "space.settings.manage",
      "telemetry.trace.read",
      "telemetry.trace.read_sensitive",
    ],
  })
  await page.route("**/api/v2/spaces/space-a/agents", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [
            {
              uuid: "agent",
              agent_name: "Codex",
              agent_product: "Codex",
              runtime_type: "codex",
            },
          ],
          agent_types: [
            {
              agent_name: "Codex",
              agent_product: "Codex",
              capabilities: { service_identity: true },
            },
          ],
        },
      },
    })
  )
  await page.goto("/trace?spaceId=space-a&agent=Codex&traceId=labs-trace")
  const header = page.getByTestId("native-trace-header")
  await expect(header).toBeVisible()
  await expect(
    header.getByRole("button", { name: uiText("ja-JP", "pcOutcome.save") })
  ).toHaveCount(0)
})
