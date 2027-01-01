import { expect, test, type Page } from "@playwright/test"
import { guideAgent, guideFixture, guideSpace } from "./productGuide.fixtures"
import { prepare, uiText } from "./traceLabs.fixtures"

async function setup(page: Page, locale: string) {
  const state = { runs: 0, unexpected: [], guidePending: false }
  const writes: string[] = []
  const created = [] as { uuid: string; name: string; metadata: { framework: string } }[]
  await prepare(page, locale)
  await page.route("**/api/**", async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (url.pathname.endsWith("/agents/create")) {
      const { name, metadata, agent_product } = request.postDataJSON()
      expect(agent_product).toBe("loongsuite")
      const uuid = "22222222-2222-4222-8222-222222222222"
      created.push({ uuid, name, metadata })
      return route.fulfill({ json: { code: 0, data: { agent_uuid: uuid } } })
    }
    if (url.pathname.endsWith("/onboarding-credential")) {
      writes.push(url.pathname)
      return route.fulfill({ json: { code: 0, data: { key: "fixture-only" } } })
    }
    if (url.pathname.endsWith("/agents")) {
      const product = {
        agent_product: "loongsuite",
        agent_name: "loongsuite",
        runtime_type: "loongsuite",
        category: "CUSTOM",
        status: 1,
      }
      return route.fulfill({
        json: {
          code: 0,
          message: "success",
          data: {
            agents: [
              ...created.map((project) => ({ ...product, ...project })),
              {
                ...product,
                uuid: guideAgent,
                name: "Calculator",
                metadata: { framework: "nodejs" },
              },
            ],
            disabled_agents: [],
            agent_types: [
              { ...product, display_name: "LoongSuite", setup_mode: "OTHER" },
            ],
          },
        },
      })
    }
    if (url.pathname.endsWith("/traces/list")) {
      return route.fulfill({
        json: { code: 0, data: { data: [], meta: { totalItems: 17 } } },
      })
    }
    if (request.method() !== "GET") writes.push(url.pathname)
    const result = guideFixture(
      url.pathname,
      request.method(),
      null,
      state,
      url.searchParams
    )
    await route.fulfill({ status: result.status, json: result.body })
  })
  return { writes, created }
}

test("LoongSuite restores a Node project without a Langfuse catalog or a credential read", async ({
  page,
}) => {
  const { writes } = await setup(page, "zh-CN")
  await page.goto(
    `/access/loongsuite-onboarding?spaceId=${guideSpace}&agent_uuid=${guideAgent}`
  )
  const tab = (name: string) => page.getByRole("tab", { name, exact: true })
  await expect(tab("TypeScript")).toHaveAttribute("aria-selected", "true")
  for (const [language, command] of [
    ["TypeScript", "node app.mjs"],
    ["Java", "GenAiTelemetryHandler"],
    ["Go", "otel go build"],
    ["Python", "loongsuite-instrument python app.py"],
  ]) {
    await tab(language).click()
    await expect(
      page.locator("pre").filter({ hasText: command }).first()
    ).toBeVisible()
    await expect(page.locator("body")).not.toContainText("collector.yaml")
  }
  expect(writes).toEqual([])
})

for (const locale of ["zh-CN", "en-US", "ja-JP"]) {
  for (const theme of ["light", "dark"]) {
    test(`LoongSuite project configuration: ${locale} ${theme}`, async ({ page }) => {
      const { created, writes } = await setup(page, locale)
      const text = (key: string) => uiText(locale, key)
      await page.addInitScript((theme) => localStorage.setItem("theme", theme), theme)
      await page.goto(`/access/loongsuite-onboarding?spaceId=${guideSpace}`)
      await expect(page.getByRole("heading", { name: text("loongsuite.title") })).toBeVisible()
      await expect(page.locator("html")).toHaveClass(new RegExp(theme))
      const dependency = page.getByText("langchain==1.7.0 langchain-openai", { exact: true })
      await expect(dependency).toBeHidden()
      await page.getByText(text("loongsuite.dependencies")).click()
      await expect(dependency).toBeVisible()
      await page.getByPlaceholder(text("langfuseOnboarding.applicationNamePlaceholder")).fill("Example")
      await page.getByRole("button", { name: text("langfuseOnboarding.createApplication") }).click()
      const projects = page.getByRole("combobox")
      await expect(projects).toContainText("Example")
      expect(created[0].metadata.framework).toBe("langchain")
      await expect(page.getByRole("status").filter({ hasText: "17" })).toBeVisible()
      const consent = page.getByRole("checkbox", { name: text("loongsuite.allowDevHttp") })
      await consent.check()
      expect(writes).toEqual([])
      await page.getByRole("button", { name: text("agentAccess.viewProjectCredential") }).click()
      const header = encodeURIComponent(btoa(`${created[0].uuid}:fixture-only`))
      const config = page.locator("pre").filter({ hasText: "OTEL_TRACES_EXPORTER" })
      await expect(config).toContainText(header)
      await page.getByRole("tab", { name: ".env" }).click()
      await expect(config).not.toContainText("export ")
      await page.getByRole("tab", { name: "Java", exact: true }).click()
      await projects.click()
      await page.getByRole("option", { name: "Calculator" }).click()
      await expect(page.getByRole("tab", { name: "TypeScript" })).toHaveAttribute("aria-selected", "true")
      await expect(consent).not.toBeChecked()
      await expect(config).toHaveCount(0)
      await expect(page.locator("body")).not.toContainText(header)
    })
  }
}
