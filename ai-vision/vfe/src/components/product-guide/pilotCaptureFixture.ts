import { placeholderPilotConfiguration } from "../../pages/onboarding/pilotSetup.ts"

/** Pilot client shown in the preview and opened in the setup wizard. */
export const capturePreviewClient = { id: "codex", name: "Codex" }

/**
 * One synthetic task, written by hand. The matching question and answer live in
 * the locale files. Nothing here comes from a real session or trace.
 */
export const simulatedTask = {
  tool: "exec_command",
  durationMs: 1840,
  status: "OK",
  arguments: { cmd: "npm test -- retry" },
  result: "3 passed, 0 failed",
}

/** The two config.json sections that the content capture setting changes. */
export function capturePreviewSettings(captureMessageContent: boolean) {
  const { agents, otlpTrace } = JSON.parse(
    placeholderPilotConfiguration({
      agentId: capturePreviewClient.id,
      projectUuid: "00000000-0000-4000-8000-000000000000",
      captureMessageContent,
    })!
  )
  return { client: { agents }, otlp: { otlpTrace } }
}
