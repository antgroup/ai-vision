import { expect, test, type Page } from "@playwright/test"

import {
  guideFixture,
  guideSpace,
  type FixtureState,
} from "./productGuide.fixtures"
import { prepare } from "./traceLabs.fixtures"

// The local API fixture intentionally has only Linux amd64 CLI and Personal assets.
const assets = [
  "SHA256SUMS",
  "release-manifest.json",
  "release-images.vars.yaml",
  "aiv-linux-x64.tar.gz",
  "install-aiv.sh",
  "install-all-in-one.py",
  "all-in-one-manifest.json",
  "aiv-all-in-one-linux-amd64.tar.gz",
]
async function mockVersionUpdates(page: Page, notes = "Changes") {
  await prepare(page)
  const state: FixtureState = { runs: 0, unexpected: [], guidePending: false }
  const catalogRequests: string[] = []
  const sha = "a".repeat(40)
  const time = "2026-10-16T08:00:00Z"
  const frontend = {
    schema_version: 1,
    component: "aivision-fe",
    product_version: "0.6.0",
    component_version: "0.6.0",
    source_sha: sha,
    build_id: "frontend-1",
    built_at: time,
    target_channel: "stable",
    dirty: false,
  }
  const backend = {
    ...frontend,
    component: "aivision-be",
    build_id: "backend-1",
  }
  const latest = {
    version: "0.6.1",
    tag_name: "v0.6.1",
    name: "0.6.1",
    body: notes,
    url: "https://github.com/antgroup/ai-vision/releases/tag/v0.6.1",
    published_at: time,
    assets,
  }
  const previous = {
    ...latest,
    version: "0.6.0",
    tag_name: "v0.6.0",
    name: "0.6.0",
    url: "https://github.com/antgroup/ai-vision/releases/tag/v0.6.0",
    published_at: "2026-10-15T08:00:00Z",
  }
  const observation = {
    update_check_enabled: true,
    backend,
    observed_at: time,
    scope: "responding_instance",
    expected: {
      product_version: "0.6.0",
      channel: "stable",
      source_sha: sha,
      build_id: "release-1",
      components: { "aivision-fe": frontend, "aivision-be": backend },
    },
  }
  await page.route("**/api/**", async (route) => {
    const request = route.request()
    const { pathname, search, searchParams } = new URL(request.url())
    if (request.method() !== "GET")
      throw new Error("Unexpected write: " + pathname)
    if (pathname === "/api/v1/version") {
      await route.fulfill({ json: { code: 0, data: observation } })
      return
    }
    if (pathname === "/api/v1/releases") {
      catalogRequests.push(search)
      await route.fulfill({
        json: {
          code: 0,
          data: {
            status: "available",
            latest,
            releases: [latest, previous],
            checked_at: time,
          },
        },
      })
      return
    }
    const result = guideFixture(pathname, "GET", null, state, searchParams)
    await route.fulfill({ status: result.status, json: result.body })
  })
  return { catalogRequests, state }
}

async function openGuide(page: Page) {
  await mockVersionUpdates(page)
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: async (value: string) => {
          document.documentElement.dataset.copied = value
        },
      },
    })
  })
  await page.goto("/about")
  await page.getByText("Upgrade to 0.6.1", { exact: true }).click()
}

test("the workbench update hint opens the target release without checking again", async ({
  page,
}) => {
  const { catalogRequests, state } = await mockVersionUpdates(page)
  await page.goto(`/access?spaceId=${guideSpace}`)
  await page
    .getByRole("button", { name: "Help, version 0.6.1 is available" })
    .click()
  await page
    .getByRole("menuitem", { name: /Versions and updates.*0\.6\.1/ })
    .click()
  await expect(page).toHaveURL(/\/about\?release=0\.6\.1$/)
  await expect(
    page.getByText("Upgrade to 0.6.1", { exact: true })
  ).toBeVisible()
  expect(catalogRequests).toEqual(["?view=history"])
  expect(state.unexpected).toEqual([])
})

test("selecting a desktop release opens its notes at the top", async ({
  page,
}) => {
  const notesBody = Array.from(
    { length: 60 },
    (_, index) => `Release note paragraph ${index + 1}`
  ).join("\n\n")
  await mockVersionUpdates(page, notesBody)
  await page.goto("/about")
  const notes = page.getByRole("article", { name: "Release notes" })
  await expect(notes.getByRole("heading", { name: "0.6.1" })).toBeVisible()
  await notes.hover()
  await page.mouse.wheel(0, 1000)
  const scrollTop = () => notes.evaluate((panel) => panel.scrollTop)
  await expect.poll(scrollTop).toBeGreaterThan(500)

  await page
    .getByRole("group", { name: "Versions" })
    .getByRole("button", { name: /^0\.6\.0/ })
    .click()
  await expect(notes.getByRole("heading", { name: "0.6.0" })).toBeInViewport()
  await expect.poll(scrollTop).toBe(0)
  await expect(
    notes.getByRole("link", { name: "Deployment docs for this version" })
  ).toBeInViewport()
})

test("upgrade guide detects the existing deployment before offering commands", async ({
  page,
}) => {
  await openGuide(page)
  const mode = page.getByLabel("Existing deployment")
  await expect(mode).toHaveValue("auto")
  const prompt = page.getByRole("textbox", { name: "Use an agent" })
  await expect(prompt).toHaveValue(
    /aivision-deploy.*existing AI Vision installation/
  )
  await page.getByRole("button", { name: "Copy prompt" }).click()
  expect(await page.locator("html").getAttribute("data-copied")).toBe(
    await prompt.inputValue()
  )
  await page.getByRole("button", { name: "Manual steps" }).click()
  await expect(
    page.getByText(
      "Select the existing deployment method to see its manual steps."
    )
  ).toBeVisible()
  await expect(page.getByRole("button", { name: "Copy commands" })).toHaveCount(
    0
  )

  await mode.selectOption("docker")
  await page.getByRole("button", { name: "Use an agent" }).click()
  await page.getByRole("button", { name: "Copy prompt" }).click()
  const copiedPrompt = await page.locator("html").getAttribute("data-copied")
  expect(copiedPrompt).toContain('for f in SHA256SUMS "${files[@]}"')
  expect(copiedPrompt).toContain('tar -xzf "$cli" aiv')

  await page.getByRole("button", { name: "Manual steps" }).click()
  const prepare = page.locator("pre").filter({ hasText: "aiv release prepare" })
  await expect(prepare).toContainText(
    "aiv release prepare --version 'v0.6.1' --database ce"
  )
  const stage = page.locator("pre").filter({ hasText: "aiv-linux-x64.tar.gz" })
  await expect(stage).toBeHidden()
  await page
    .getByText("Older or missing aiv: download and verify the files", {
      exact: true,
    })
    .click()
  await expect(stage).toBeVisible()
  await page
    .getByText("Install aiv for the first time (Linux / macOS)", {
      exact: true,
    })
    .click()
  const install = page.locator("pre").filter({ hasText: "install-aiv.sh" })
  await install
    .locator("..")
    .getByRole("button", { name: "Copy commands" })
    .click()
  expect(await page.locator("html").getAttribute("data-copied")).toBe(
    await install.textContent()
  )
  await expect(install).toContainText("--version 'v0.6.1'")
  await expect(install).toContainText("sha256sum -c installer.sha256")
  await expect(install).toContainText('export PATH="$HOME/.local/bin:$PATH"')
  const command = page.locator("pre").filter({ hasText: "--target docker" })
  await command
    .locator("..")
    .getByRole("button", { name: "Copy commands" })
    .click()
  expect(await page.locator("html").getAttribute("data-copied")).toBe(
    await command.textContent()
  )
  await expect(stage).toContainText("Linux/x86_64) cli=aiv-linux-x64.tar.gz")
  await expect(stage).not.toContainText("cli=aiv-linux-arm64.tar.gz")
  await expect(stage).not.toContainText("cli=aiv-darwin")
  await expect(stage).toHaveAttribute("tabindex", "0")
  await expect(command).toContainText("AIV_BLUEPRINT")
  await expect(command).toContainText("unset AIV_VAR_FRONTEND_IMAGE")
  await expect(command).not.toContainText("unset AIV_VAR_OB_TENANT_PASSWORD")
  await expect(
    page.locator("pre").filter({ hasText: "compgen -e" })
  ).toHaveText("compgen -e | awk '/^AIV_VAR_/'")
  await expect(
    page.getByText(/Merge the effective values of original --var/)
  ).toContainText("IMAGE_PULL")
  await page.getByLabel("Existing database").selectOption("seekdb")
  await expect(page.locator("pre")).toHaveCount(1)
  await expect(page.locator("pre")).toContainText("gh release view 'v0.6.1'")

  await mode.selectOption("kubernetes")
  const cluster = page.locator("pre").filter({ hasText: "--target kubernetes" })
  await expect(cluster).toContainText("--context")
  await expect(cluster).not.toContainText("--workdir")
  await expect(cluster).not.toContainText("--file")
  await expect(page.getByText(/OB Operator/)).toContainText(
    "the original database image (OB_IMAGE)"
  )
  await page.getByRole("button", { name: "Copy steps" }).click()
  expect(await page.locator("html").getAttribute("data-copied")).toContain(
    "the original database image (OB_IMAGE)"
  )
})
test("personal guides keep the live volume and offer only a separate supported trial", async ({
  page,
}) => {
  await openGuide(page)
  await page.getByLabel("Existing deployment").selectOption("personal")
  await page.getByRole("button", { name: "Manual steps" }).click()
  const installer = page
    .locator("pre")
    .filter({ hasText: "install-all-in-one.py" })
  await expect(installer).toContainText("Linux/x86_64)")
  await expect(installer).not.toContainText("Linux/arm64)")
  await expect(installer).toContainText("AIV_NEW_NAME")
  await expect(installer).toContainText("AIV_NEW_WEB_PORT")
  await expect(installer).toContainText("AIV_NEW_OTLP_PORT")
  await expect(installer).not.toContainText("docker rm")
  await expect(
    page.getByText(/For a cross-version migration with existing data/)
  ).toBeVisible()
})
