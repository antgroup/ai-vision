import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

test("a Space admin can save a new name and read it back", async ({ page }) => {
  const language = "en-US"
  const tr = (key: string) => uiText(language, key)
  const spacesPath = "/api/v1/spaces"
  const settingsPath = `${spacesPath}/space-a/settings`
  const originalName = "Review space"
  const updatedName = "Renamed review space"
  const space = {
    space_id: "space-a",
    name: originalName,
    type: 2,
    scope: 1,
    description: null,
    billing_owner: null,
    creator_name: "Reviewer",
    owner_uuid: "reviewer",
    is_owner: true,
    can_manage_admins: true,
    can_transfer_ownership: true,
    member_count: 1,
    agent_count: 1,
    status: 1,
    gmt_create: "2026-11-01T00:00:00Z",
    role: 1,
    permissions: ["space.read", "space.settings.manage"],
    collaboration_enabled: true,
  }
  const success = (data: unknown) => ({
    json: { code: 0, message: "success", data },
  })

  await prepare(page, language)
  await mcpPage(page, { navigate: false })
  await page.route(`**${spacesPath}`, (route) =>
    route.fulfill(success({ items: [space] }))
  )
  await page.route(`**${spacesPath}/space-a/members`, (route) =>
    route.fulfill(success({ items: [], total: 0, role: space.role }))
  )
  await page.route(`**${settingsPath}`, (route) => {
    const request = route.request()
    switch (request.method()) {
      case "GET":
        return route.fulfill(success(space))
      case "PATCH":
        space.name = request.postDataJSON().name
        return route.fulfill(success(space))
      default:
        return route.fulfill({
          status: 405,
          json: { code: 405, message: "Method not allowed" },
        })
    }
  })

  await page.goto("/settings?spaceId=space-a")
  const settings = page.getByRole("tabpanel", {
    name: tr("spaceSettings.page.basic"),
  })
  await expect(settings.getByText(originalName, { exact: true })).toBeVisible()
  await expect(page.getByTitle(originalName)).toBeVisible()
  await settings
    .getByRole("button", { name: tr("spaceSettings.page.editSpaceName") })
    .click()
  await settings
    .getByRole("textbox", { name: tr("spaceSettings.page.spaceName") })
    .fill(`  ${updatedName}  `)
  await settings
    .getByRole("button", { name: tr("common.save"), exact: true })
    .click()

  const confirmation = page.getByRole("alertdialog", {
    name: tr("spaceSettings.page.confirmRename"),
  })
  const [response] = await Promise.all([
    page.waitForResponse(
      (response) =>
        new URL(response.url()).pathname === settingsPath &&
        response.request().method() !== "GET"
    ),
    confirmation
      .getByRole("button", { name: tr("spaceSettings.page.confirmUpdate") })
      .click(),
  ])
  const request = response.request()
  expect(request.method()).toBe("PATCH")
  expect(request.postDataJSON()).toEqual({ name: updatedName })
  expect(request.headers()["x-csrftoken"]).toBe("fixture-csrf")
  expect(response.ok()).toBe(true)

  await expect(settings.getByText(updatedName, { exact: true })).toBeVisible()
  await expect(page.getByTitle(updatedName)).toBeVisible()

  await page.reload()
  await expect(settings.getByText(updatedName, { exact: true })).toBeVisible()
})
