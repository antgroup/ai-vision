import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const language = "zh-CN"
const text = (key: string) => uiText(language, key)
const context = "spaceId=space-a&agent=Codex&agent_uuid=agent&range=24h"

test("PowerContext opens under Memory and preserves the observation context in both directions", async ({
  page,
}) => {
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spaceRole: 2,
    spacePermissions: ["telemetry.trace.read_sensitive"],
  })
  const requests: string[] = []
  await page.route("**/integrations/powercontext/**", (route) => {
    const path = new URL(route.request().url()).pathname
    requests.push(path.slice(path.lastIndexOf("/") + 1))
    return route.fulfill({
      json: { code: 0, data: { revision: 1, agent_scopes: {} } },
    })
  })
  await page.route("**/labs/memory/observations?*", (route) => {
    requests.push("memory")
    return route.fulfill({
      json: {
        code: 0,
        data: {
          overview: { serverCount: 0, calls: 0, scanned: 0, errorRate: null },
          servers: [],
          entries: [],
        },
      },
    })
  })

  const entry = page.getByRole("link", {
    name: /PowerContext/,
  })
  const empty = page.getByText(text("pcOutcome.noTraceBindings"))
  const expectContext = async (view: string | null) => {
    await expect(page).toHaveURL(
      (url) =>
        url.pathname === "/labs/memory" &&
        url.searchParams.get("view") === view &&
        Array.from(new URLSearchParams(context)).every(
          ([key, value]) => url.searchParams.get(key) === value
        )
    )
  }

  await page.goto("/powercontext?" + context)
  await expect(empty).toBeVisible()
  await expectContext("powercontext")
  await expect(entry).toHaveCount(0)
  expect(requests).toEqual(["bindings"])

  await page
    .getByRole("link", { name: text("nav.labsMemory"), exact: true })
    .click()
  await expectContext(null)
  await expect(
    page.getByText(text("labs.memory.list.noInventory"))
  ).toBeVisible()
  await expect(entry).toHaveCount(0)
  await page
    .getByRole("button", { name: text("labs.memory.setup.open") })
    .click()
  const setup = page.getByRole("dialog", {
    name: text("labs.memory.setup.title"),
  })
  const saved = setup.getByTestId("memory-setup-destination-option")
  await expect(
    saved.getByRole("heading", {
      name: text("labs.memory.setup.savedTracesTitle"),
    })
  ).toBeVisible()
  await expect(
    saved.getByText(text("pcOutcome.nav"), { exact: true })
  ).toBeVisible()
  await expect(
    saved.getByText(text("labs.memory.setup.destinationTitle"))
  ).toHaveCount(0)
  await expect(setup.getByTestId("memory-setup-import-option")).toHaveCount(0)
  await expect(setup.getByTestId("memory-setup-service-option")).toHaveCount(0)
  await saved.getByRole("link", { name: /PowerContext/ }).click()
  await expect(setup).toHaveCount(0)
  await expectContext("powercontext")
  await expect(empty).toBeVisible()
  expect(requests).toEqual(["bindings", "memory", "bindings"])
})

test("members without sensitive trace permission have no PowerContext entry", async ({
  page,
}) => {
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spaceRole: 2,
    spacePermissions: ["telemetry.trace.read"],
  })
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
  await page.goto("/labs/memory?" + context)
  await expect(
    page.getByText(text("labs.memory.list.noInventory"))
  ).toBeVisible()
  await expect(
    page.getByRole("button", { name: text("labs.memory.setup.open") })
  ).toHaveCount(0)
  await expect(page.getByRole("link", { name: /PowerContext/ })).toHaveCount(0)
})

test("the memory setup chooser groups PowerContext trace management with existing setup options", async ({
  page,
}) => {
  await prepare(page, language)
  await mcpPage(page, {
    navigate: false,
    spaceRole: 1,
    spacePermissions: ["space.settings.manage"],
  })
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
  await page.route("**/integrations/powercontext/connection", (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          revision: 1,
          servers: [],
          server: "",
          allow_public_https: true,
          has_token: false,
          agent_scopes: {},
        },
      },
    })
  )
  await page.goto("/labs/memory?" + context)
  const setup = page.getByRole("button", {
    name: text("labs.memory.setup.open"),
  })
  await expect(setup).toBeVisible()
  await expect(page.getByRole("link", { name: /PowerContext/ })).toHaveCount(0)
  await setup.click()
  const chooser = page.getByRole("dialog")
  await expect(chooser.getByTestId("memory-setup-import-option")).toBeVisible()
  await expect(chooser.getByTestId("memory-setup-service-option")).toBeVisible()
  const destinations = chooser.getByTestId("memory-setup-destination-option")
  await expect(
    destinations.getByRole("heading", {
      name: text("labs.memory.setup.destinationTitle"),
    })
  ).toBeVisible()
  await expect(
    destinations.getByText(text("pcOutcome.nav"), { exact: true })
  ).toBeVisible()
  await destinations.getByRole("link", { name: /PowerContext/ }).click()
  await expect(chooser).toHaveCount(0)
  await expect(
    page.getByRole("button", { name: text("pcOutcome.configureConnection") })
  ).toBeVisible()
})
