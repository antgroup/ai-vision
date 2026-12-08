import { expect, test } from "@playwright/test"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

for (const locale of ["en-US", "zh-CN", "ja-JP"]) {
  test(`observation key regeneration distinguishes Space errors in ${locale}`, async ({
    page,
  }, testInfo) => {
    await prepare(page, locale)
    await mcpPage(page, { navigate: false, spaceType: 2 })
    await page.route("**/api/v1/spaces/space-a/members", (route) =>
      route.fulfill({
        json: { code: 0, data: { items: [], total: 0, role: 1 } },
      })
    )
    await page.route("**/api/v1/spaces/space-a/settings", (route) =>
      route.fulfill({
        json: {
          code: 0,
          data: {
            name: "Review space",
            type: 2,
            scope: 1,
            role: 1,
            permissions: ["space.key.manage"],
            write_key: {
              id: 11,
              scope: "WRITE",
              public_key: "pk_fixture_only",
            },
          },
        },
      })
    )
    const cases = [
      {
        code: 3001,
        message: "Space not found",
        key: "regenerateSpaceNotFound",
      },
      {
        code: 3002,
        message: "You don't have access to this space",
        key: "regenerateSpaceAccessLost",
      },
    ]
    let index = 0
    await page.route(
      "**/api/v1/spaces/space-a/credentials/11/regenerate",
      (route) => {
        const { code, message } = cases[index++]
        return route.fulfill({ status: 400, json: { code, message } })
      }
    )

    await page.goto("/settings?spaceId=space-a")
    const action = uiText(locale, "spaceSettings.keys.regenerate")
    await page.getByRole("button", { name: action, exact: true }).click()
    const dialog = page.getByRole("alertdialog")
    for (const { code, key } of cases) {
      await dialog.getByRole("button", { name: action, exact: true }).click()
      const feedback = page.getByText(
        uiText(locale, `spaceSettings.keys.${key}`),
        { exact: true }
      )
      await expect(feedback).toBeVisible()
      await expect(dialog).toBeVisible()
      if (locale === "ja-JP") {
        await page.screenshot({
          path: testInfo.outputPath(`regeneration-${code}-${locale}.png`),
          animations: "disabled",
        })
      }
    }
    expect(index).toBe(cases.length)
  })
}
