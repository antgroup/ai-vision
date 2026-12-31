import { pilotConfigurationPreview } from "../../pages/onboarding/pilotSetup.ts"

// A single synthetic Codex call. The command and output are display data.
export const codexTask = {
  tool: "exec_command",
  duration: "86 ms",
  status: "OK",
  arguments: { cmd: "cat VERSION" },
  result: "1.8.3",
} as const

export function codexCapturePreview(captureMessageContent = false) {
  const json = pilotConfigurationPreview({
    agentId: "codex",
    projectUuid: "00000000-0000-4000-8000-000000000000",
    captureMessageContent,
  })
  if (!json) return null
  const { agents, otlpTrace } = JSON.parse(json)
  return {
    json,
    settings: {
      "agents.codex": agents.codex.captureMessageContent,
      otlpTrace: otlpTrace.captureMessageContent,
    },
  }
}
