import { expect, test, type Page } from "@playwright/test"
import { PILOT_CAPTURE_PREVIEW_TASK } from "../../src/pages/onboarding/pilotCapturePreview"
import {
  guideFixture,
  guideSpace,
  guideStart,
  type FixtureState,
} from "./productGuide.fixtures"
import { uiText } from "./traceLabs.fixtures"

async function openPicker(page: Page, language = "en-US") {
  const state: FixtureState = {
    runs: 0,
    unexpected: [],
    guidePending: false,
    noAgent: true,
    empty: true,
  }
  const errors: string[] = []
  page.on("pageerror", (error) => errors.push(error.message))
  await page.addInitScript((language) => {
    if (window !== window.top) return
    localStorage.setItem("language", language)
    localStorage.setItem("vite-ui-theme", "light")
  }, language)
  await page.route("**/api/**", async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const result = guideFixture(
      url.pathname,
      request.method(),
      request.postData() ? request.postDataJSON() : null,
      state,
      url.searchParams
    )
    await route.fulfill({ status: result.status, json: result.body })
  })
  await page.goto(guideStart)
  const text = (key: string) =>
    uiText(language, key).replaceAll("{{client}}", "Codex")
  const trigger = page.getByRole("button", {
    name: text("productGuide.demo.headerEntry"),
    exact: true,
  })
  await trigger.click()
  const dialog = page.getByRole("dialog")
  const button = (key: string) =>
    dialog.getByRole("button", { name: text(key), exact: true })
  return { state, errors, text, trigger, dialog, button }
}

async function openPreview(page: Page) {
  const picker = await openPicker(page)
  const requests: string[] = []
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname
    if (path.startsWith("/api/") || path.endsWith("/catalog.json"))
      requests.push(`${request.method()} ${path}`)
  })
  const entry = picker.button("pilotCapturePreview.entryAction")
  await entry.click()
  const preview = picker.dialog.getByTestId("pilot-capture-preview")
  await expect(preview).toBeVisible()
  const toggle = preview.getByTestId("pilot-capture-toggle")
  const setup = preview.getByTestId("pilot-capture-open-wizard")
  return { ...picker, requests, entry, preview, toggle, setup }
}

test("content capture preview stays local and resets on reopen", async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 1440 })
  const {
    state,
    errors,
    text,
    trigger,
    dialog,
    button,
    requests,
    entry,
    preview,
    toggle,
    setup,
  } = await openPreview(page)
  const task = preview.getByTestId("pilot-capture-task")
  async function expectCapture(enabled: boolean) {
    await expect(toggle).toBeChecked({ checked: enabled })
    for (const value of ["read_file", "184.0 ms", "OK"])
      await expect(task.getByText(value, { exact: true })).toBeVisible()
    await expect(
      task.getByText(text("pilotCapturePreview.notCollected"), { exact: true })
    ).toHaveCount(enabled ? 0 : 4)
    for (const { value } of PILOT_CAPTURE_PREVIEW_TASK.content) {
      if (enabled)
        await expect(task.getByText(value, { exact: true })).toBeVisible()
      else await expect(dialog).not.toContainText(value)
    }
    for (const block of ["client", "otlp"]) {
      await expect(
        preview.getByTestId(`pilot-capture-${block}-config`)
      ).toContainText(`"captureMessageContent": ${enabled}`)
    }
  }
  await expect(dialog).toHaveAccessibleName(text("pilotCapturePreview.title"))
  await expect(toggle).toBeFocused()
  await expectCapture(false)
  await expect(
    preview.locator('[data-product-guide="demo-data"]')
  ).toBeVisible()
  const verification = preview.getByTestId("pilot-capture-verification")
  for (const key of [
    "verifyStep1",
    "verifyStep2",
    "verifyStep3",
    "limitationProof",
    "limitationHistory",
  ]) {
    await expect(verification).toContainText(text(`pilotCapturePreview.${key}`))
  }
  await expect(setup).toHaveAttribute(
    "href",
    `/access?tab=market&spaceId=${guideSpace}&setup=Codex`
  )
  await expect(dialog).not.toContainText("pilotCapturePreview.")
  await expect(dialog.locator('input[type="file"]')).toHaveCount(0)
  await expect(button("productGuide.demo.confirm")).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath("pilot-capture-off.png") })
  await toggle.press("Space")
  await expectCapture(true)
  await page.screenshot({ path: testInfo.outputPath("pilot-capture-on.png") })
  await toggle.uncheck()
  await expectCapture(false)
  await toggle.check()
  await button("common.close").click()
  await expect(trigger).toBeFocused()
  await trigger.click()
  await entry.click()
  await expectCapture(false)
  await page.setViewportSize({ width: 390, height: 844 })
  await toggle.check()
  await button("pilotCapturePreview.back").dblclick()
  await expect(entry).toBeEnabled()
  await entry.click()
  await expectCapture(false)
  await toggle.check()
  await page.keyboard.press("Escape")
  await expect(trigger).toBeFocused()
  await trigger.click()
  await entry.click()
  await expectCapture(false)
  expect(state.demoWrites).toBeUndefined()
  for (const request of requests) {
    expect(request).toMatch(/^GET /)
    expect(request).not.toMatch(
      /\/onboarding\/demo|\/agents\/create|\/onboarding-credential|\/space-keys|catalog\.json/
    )
  }
  expect(errors).toEqual([])
})

for (const height of [844, 360]) {
  test(`preview fits a 390×${height} viewport`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: 390, height })
    const { dialog, button, toggle, setup, preview } = await openPreview(page)
    expect((await dialog.boundingBox())?.width).toBeLessThanOrEqual(390)
    await toggle.scrollIntoViewIfNeeded()
    await expect(toggle).toBeInViewport()
    for (const enabled of [false, true]) {
      await toggle.setChecked(enabled)
      await preview.getByTestId("pilot-capture-task").scrollIntoViewIfNeeded()
      await page.screenshot({
        path: testInfo.outputPath(
          `pilot-capture-${height === 844 ? "phone" : "short"}-${enabled ? "on" : "off"}.png`
        ),
      })
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth
        )
      ).toBe(true)
    }
    for (const control of [
      setup,
      button("pilotCapturePreview.back"),
      button("common.close"),
    ]) {
      await control.scrollIntoViewIfNeeded()
      await expect(control).toBeInViewport()
    }
  })
}

test("setup link explains when Codex is unavailable in the market", async ({
  page,
}) => {
  const { toggle, setup, dialog, requests, text } = await openPreview(page)
  await toggle.check()
  await setup.click()
  await expect(page).toHaveURL(
    (url) =>
      url.pathname === "/access" &&
      url.searchParams.get("tab") === "market" &&
      url.searchParams.get("setup") === "Codex" &&
      !url.searchParams.has("capture")
  )
  await expect(dialog).toHaveCount(0)
  await expect(
    page.getByText(text("pilotCapturePreview.unavailable"))
  ).toBeVisible()
  expect(requests.filter((request) => !request.startsWith("GET "))).toEqual([])
})
