import { pilotConfiguration } from "../../pages/onboarding/pilotSetup.ts"

// Only project the two settings the preview explains. The generated
// placeholder endpoint and headers never belong in the preview or setup.
export function pilotPreview(captureMessageContent = false) {
  const config = pilotConfiguration({
    agentId: "codex",
    deploymentUrl: "https://example.invalid",
    projectUuid: "00000000-0000-0000-0000-000000000000",
    projectKey: "<PROJECT_KEY>",
    captureMessageContent,
  })
  if (!config) return null
  const { agents, otlpTrace } = JSON.parse(config)
  const client = agents?.codex?.captureMessageContent
  const exporter = otlpTrace?.captureMessageContent
  if (typeof client !== "boolean" || typeof exporter !== "boolean") return null
  return {
    client,
    exporter,
    tool: "read_file",
    durationMs: 42,
    status: "OK",
    content:
      client && exporter
        ? { arguments: { path: "VERSION" }, result: "1.8.0" }
        : null,
  }
}
