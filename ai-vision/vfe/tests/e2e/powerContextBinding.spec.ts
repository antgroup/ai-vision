import { expect, test, type Page } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

async function mockMemoryCatalogue(page: Page) {
  await page.route("**/labs/memory/observations?*", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          overview: { serverCount: 0, calls: 0, scanned: 0, errorRate: null },
          servers: [],
          entries: [],
        },
      },
    })
  )
}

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
  await mockMemoryCatalogue(page)
  await page.goto("/labs/memory?spaceId=space-a")
  await page
    .getByRole("button", { name: text("labs.memory.setup.open") })
    .click()
  const setup = page.getByRole("dialog")
  await expect(setup.getByTestId("memory-setup-import-option")).toBeVisible()
  await expect(setup.getByTestId("memory-setup-service-option")).toBeVisible()
  await setup
    .getByRole("link", {
      name: text("labs.memory.setup.manageDestination").replace(
        "{{name}}",
        "PowerContext"
      ),
    })
    .click()
  await expect(setup).toHaveCount(0)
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
  await mockMemoryCatalogue(page)
  const context = "spaceId=space-a&agent=Codex&agent_uuid=agent&range=24h"
  const expectMemoryView = (view: string | null) =>
    expect(page).toHaveURL(
      (url) =>
        url.pathname === "/labs/memory" &&
        url.searchParams.get("view") === view &&
        Array.from(new URLSearchParams(context)).every(
          ([key, value]) => url.searchParams.get(key) === value
        )
    )
  await page.goto("/labs/memory?" + context)
  await page
    .getByRole("button", { name: text("labs.memory.setup.open") })
    .click()
  const setup = page.getByRole("dialog")
  await expect(setup.getByTestId("memory-setup-service-option")).toHaveCount(0)
  await expect(setup.getByTestId("memory-setup-import-option")).toHaveCount(0)
  await setup
    .getByRole("link", {
      name: text("labs.memory.setup.browseDestination").replace(
        "{{name}}",
        "PowerContext"
      ),
    })
    .click()
  await expectMemoryView("powercontext")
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
  const dialog = page.getByRole("dialog")
  await dialog.getByText("How do I run the tests?").click()
  await expect(dialog.getByText("Run npm test.")).toBeVisible()
  await dialog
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

  await page.goto("/powercontext?" + context)
  await expect(row).toContainText("Codex")
  await expectMemoryView("powercontext")
  await page
    .getByRole("link", { name: text("nav.labsMemory"), exact: true })
    .click()
  await expectMemoryView(null)
  await expect(page.getByRole("link", { name: /PowerContext/ })).toHaveCount(0)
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
  await mockMemoryCatalogue(page)
  await page.goto("/labs/memory?spaceId=space-a")
  await expect(
    page.getByText(uiText("en-US", "labs.memory.list.noInventory"))
  ).toBeVisible()
  await expect(
    page.getByRole("button", {
      name: uiText("en-US", "labs.memory.setup.open"),
    })
  ).toHaveCount(0)
  await expect(page.getByRole("link", { name: /PowerContext/ })).toHaveCount(0)
  await page.goto("/powercontext?spaceId=space-a")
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
