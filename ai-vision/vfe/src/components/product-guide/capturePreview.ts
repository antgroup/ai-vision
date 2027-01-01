import { pilotConfiguration } from "../../pages/onboarding/pilotSetup.ts"

// 示例只保留开关值，生成器产生的地址和认证头均不交给界面。
export function capturePreview(captureMessageContent = false) {
  const source = pilotConfiguration({
    deploymentUrl: "https://example.invalid",
    agentId: "cursor",
    projectUuid: "00000000-0000-4000-8000-000000000000",
    projectKey: "<PROJECT_KEY>",
    captureMessageContent,
  })
  if (!source) return null
  const { agents, otlpTrace } = JSON.parse(source)
  const policies = {
    "agents.cursor.captureMessageContent": agents.cursor.captureMessageContent,
    "agents.cursor-cli.captureMessageContent":
      agents["cursor-cli"].captureMessageContent,
    "otlpTrace.captureMessageContent": otlpTrace.captureMessageContent,
  }
  return {
    policies,
    task: {
      tool: "get_weather",
      durationMs: 184,
      status: "OK",
      content: Object.values(policies).every((value) => value === true)
        ? {
            arguments: { city: "Hangzhou" },
            result: { temperatureC: 21 },
          }
        : null,
    },
  }
}
