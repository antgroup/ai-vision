import { pilotConfiguration } from "./pilotSetup.ts"

export const ACCESS_SETUP_QUERY_KEY = "setup"
export const PILOT_CAPTURE_PREVIEW_CLIENT = {
  product: "Codex",
  agentId: "codex",
  name: "Codex",
} as const

const previewDeploymentUrl = "https://example.invalid"
const previewProjectUuid = "00000000-0000-4000-8000-000000000000"
const previewProjectKey = "<PROJECT_KEY>"

export function pilotCapturePreviewConfig(
  agentId: string,
  captureMessageContent: boolean
) {
  const raw = pilotConfiguration({
    deploymentUrl: previewDeploymentUrl,
    projectUuid: previewProjectUuid,
    projectKey: previewProjectKey,
    agentId,
    captureMessageContent,
    supplementalHttp: false,
  })
  if (!raw) throw new Error("Invalid Pilot preview configuration")

  const fullJson = raw
    .replaceAll(
      btoa(`${previewProjectUuid}:${previewProjectKey}`),
      "<BASE64_AGENT_UUID_AND_PROJECT_KEY>"
    )
    .replaceAll(previewDeploymentUrl, "<AI_VISION_ORIGIN>")
  const { agents, otlpTrace } = JSON.parse(fullJson)

  return {
    captureMessageContent: agents[agentId].captureMessageContent as boolean,
    fullJson,
    clientJson: JSON.stringify({ agents }, null, 2),
    otlpJson: JSON.stringify({ otlpTrace }, null, 2),
  }
}

export const PILOT_CAPTURE_PREVIEW_TASK = {
  metadata: [
    { key: "toolName", source: "gen_ai.tool.name", value: "read_file" },
    { key: "duration", source: "span.duration", durationMs: 184 },
    { key: "status", source: "span.status", value: "OK" },
  ],
  content: [
    {
      key: "question",
      source: "gen_ai.input.messages",
      value: "Which port does the demo use?",
    },
    {
      key: "answer",
      source: "gen_ai.output.messages",
      value: "The demo uses port 8080.",
    },
    {
      key: "toolArguments",
      source: "gen_ai.tool.call.arguments",
      value: '{"path":"demo/settings.json"}',
    },
    {
      key: "toolResult",
      source: "gen_ai.tool.call.result",
      value: '{"port":8080}',
    },
  ],
} as const

export type PilotPreviewField =
  (typeof PILOT_CAPTURE_PREVIEW_TASK)[keyof typeof PILOT_CAPTURE_PREVIEW_TASK][number]
export type PilotPreviewFieldKey = PilotPreviewField["key"]

export function pilotCapturePreviewFields(captureMessageContent: boolean) {
  const { metadata, content } = PILOT_CAPTURE_PREVIEW_TASK
  return {
    recorded: captureMessageContent ? [...metadata, ...content] : metadata,
    omitted: captureMessageContent
      ? []
      : content.map(({ key, source }) => ({ key, source })),
  }
}

export function pilotSetupWizardPath(product: string, spaceId: string) {
  const query = new URLSearchParams({
    tab: "market",
    spaceId,
    [ACCESS_SETUP_QUERY_KEY]: product,
  })
  return `/access?${query}`
}
