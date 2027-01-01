import { expect, test } from "@playwright/test"
import { PILOT_CAPTURE_PREVIEW_TASK } from "../../src/components/product-guide/pilotCaptureFixture"
import { mcpPage, prepare, uiText } from "./traceLabs.fixtures"

const spaceId = "space-a"

test("Pilot content capture preview toggles fields and both flags, resets on reopen, makes zero writes, and navigates voluntarily to Codex wizard", async ({
  page,
}, info) => {
  await prepare(page, "en-US")
  const fixture = await mcpPage(page, {
    navigate: false,
    spacePermissions: [
      "agent.manage",
      "agent.ingest_token.mint",
      "diagnosis.execute",
      "telemetry.trace.read",
    ],
  })
  const credentialOrSessionCalls: string[] = []
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname
    if (
      /credential|project-key|sessions|onboarding\/demo/i.test(path) &&
      !path.endsWith("/agents")
    ) {
      credentialOrSessionCalls.push(`${request.method()} ${path}`)
    }
  })
  await page.route(`**/api/v2/spaces/${spaceId}/agents`, (route) =>
    route.fulfill({
      json: {
        code: 0,
        data: {
          agents: [],
          disabled_agents: [],
          agent_types: [
            {
              agent_name: "Codex",
              agent_product: "Codex",
              display_scope: "ALL",
              display_name: "Codex",
              category: "CUSTOM",
              setup_mode: "CLI",
              description: "Codex",
              config_guide: {
                schema: "v2",
                plugin_key: "codex",
                sections: [],
                pilot: {
                  agent_id: "codex",
                  platforms: ["macos", "linux", "windows"],
                  cli_command: "codex",
                },
              },
            },
          ],
        },
      },
    })
  )
  await page.goto(`/dashboard?spaceId=${spaceId}&range=24h`)
  const writes = () => fixture.writes
  const unexpected = fixture.unexpected
  const entry = page
    .getByRole("button", {
      name: uiText("en-US", "productGuide.demo.headerEntry"),
      exact: true,
    })
    .or(
      page.getByRole("button", {
        name: uiText("en-US", "productGuide.demo.entry"),
        exact: true,
      })
    )
  await expect(entry).toBeVisible()
  await entry.click()
  const dialog = page.getByRole("dialog", {
    name: uiText("en-US", "productGuide.demo.entry"),
  })
  await expect(dialog.getByRole("radio")).toHaveCount(10)
  await dialog
    .getByText(
      uiText("en-US", "productGuide.demo.scenarios.pilotCapture.title"),
      {
        exact: true,
      }
    )
    .click()

  const preview = dialog.getByTestId("pilot-capture-preview")
  const toggle = preview.getByTestId("pilot-capture-toggle")
  const telemetry = preview.getByTestId("pilot-capture-telemetry")
  const configJson = preview.getByTestId("pilot-capture-config-json")

  // Capture starts OFF by default: metadata only, both flags false
  await expect(toggle).not.toBeChecked()
  await expect(preview.getByTestId("pilot-capture-simulated")).toBeVisible()
  await expect(telemetry).toContainText(PILOT_CAPTURE_PREVIEW_TASK.toolName)
  await expect(telemetry).toContainText(PILOT_CAPTURE_PREVIEW_TASK.duration)
  await expect(telemetry).toContainText(/ok/i)
  await expect(telemetry).not.toContainText(PILOT_CAPTURE_PREVIEW_TASK.question)
  await expect(telemetry).not.toContainText(PILOT_CAPTURE_PREVIEW_TASK.answer)
  await expect(preview.getByTestId("pilot-capture-omitted")).toBeVisible()
  await expect(preview.getByTestId("pilot-flag-agent")).toContainText("false")
  await expect(preview.getByTestId("pilot-flag-otlp")).toContainText("false")
  const offConfig = JSON.parse(await configJson.innerText())
  expect(offConfig.agents.codex.captureMessageContent).toBe(false)
  expect(offConfig.otlpTrace.captureMessageContent).toBe(false)
  await page.screenshot({
    path: info.outputPath("pilot-capture-off.png"),
    animations: "disabled",
  })

  // Enabling capture reveals Q&A, arguments, result and flips both flags together
  await toggle.check()
  await expect(toggle).toBeChecked()
  await expect(telemetry).toContainText(PILOT_CAPTURE_PREVIEW_TASK.question)
  await expect(telemetry).toContainText(PILOT_CAPTURE_PREVIEW_TASK.answer)
  await expect(telemetry).toContainText("demo-gateway")
  await expect(telemetry).toContainText("Retry guidance added")
  await expect(preview.getByTestId("pilot-flag-agent")).toContainText("true")
  await expect(preview.getByTestId("pilot-flag-otlp")).toContainText("true")
  const onConfig = JSON.parse(await configJson.innerText())
  expect(onConfig.agents.codex.captureMessageContent).toBe(true)
  expect(onConfig.otlpTrace.captureMessageContent).toBe(true)
  await expect(preview.getByTestId("pilot-capture-verify")).toContainText(
    "new task"
  )
  await expect(preview.getByTestId("pilot-capture-verify")).toContainText(
    "recover content missing from earlier traces"
  )
  await page.screenshot({
    path: info.outputPath("pilot-capture-on.png"),
    animations: "disabled",
  })

  // Closing and reopening resets toggle to OFF with zero writes/secret reads
  await dialog
    .getByRole("button", {
      name: uiText("en-US", "common.cancel"),
      exact: true,
    })
    .click()
  await expect(dialog).toHaveCount(0)
  await entry.click()
  await dialog
    .getByText(
      uiText("en-US", "productGuide.demo.scenarios.pilotCapture.title"),
      {
        exact: true,
      }
    )
    .click()
  await expect(dialog.getByTestId("pilot-capture-toggle")).not.toBeChecked()
  await expect(dialog.getByTestId("pilot-flag-agent")).toContainText("false")
  await expect(dialog.getByTestId("pilot-flag-otlp")).toContainText("false")
  expect(writes()).toEqual([])
  expect(credentialOrSessionCalls).toEqual([])

  // Voluntary navigation opens the Codex setup wizard modal without creating a project
  await dialog
    .getByRole("button", {
      name: uiText("en-US", "productGuide.demo.pilotCapture.openWizard"),
      exact: true,
    })
    .click()
  await expect(page).toHaveURL(/\/access\?.*tab=market/)
  const wizard = page.getByRole("dialog")
  await expect(wizard).toContainText("Codex")
  await expect(page).not.toHaveURL(/setup=Codex/)
  expect(writes()).toEqual([])
  expect(credentialOrSessionCalls).toEqual([])
  await page.screenshot({
    path: info.outputPath("pilot-capture-wizard.png"),
    animations: "disabled",
  })
  void unexpected
})
