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
    name: text("pcOutcome.nav"),
    exact: true,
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
  await expect(entry).toHaveCount(1)
  await entry.click()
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
    page.getByRole("link", { name: text("pcOutcome.nav"), exact: true })
  ).toHaveCount(0)
})
