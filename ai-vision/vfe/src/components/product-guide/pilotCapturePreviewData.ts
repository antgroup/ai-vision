import { pilotConfiguration } from "../../pages/onboarding/pilotSetup.ts"

export const PILOT_CAPTURE_PREVIEW_CLIENT_ID = "codex"
export const PILOT_CAPTURE_PREVIEW_PRODUCT = "Codex"
export const PILOT_CAPTURE_PLACEHOLDER_ORIGIN = "<AI_VISION_ORIGIN>"
export const PILOT_CAPTURE_PLACEHOLDER_CREDENTIAL =
  "<BASE64_AGENT_UUID_AND_PROJECT_KEY>"

const SYNTHETIC_ORIGIN = "https://example.invalid"
const SYNTHETIC_PROJECT_UUID = "00000000-0000-4000-8000-000000000000"
const SYNTHETIC_PROJECT_KEY = "<PROJECT_KEY>"

export interface PilotCaptureSimulatedTask {
  clientName: string
  toolName: string
  durationMs: number
  status: "OK"
  toolArguments: {
    command: string
  }
  toolResult: {
    exit_code: number
    stderr: string
  }
}

export const PILOT_CAPTURE_SIMULATED_TASK: PilotCaptureSimulatedTask = {
  clientName: "Codex",
  toolName: "shell_command",
  durationMs: 420,
  status: "OK",
  toolArguments: {
    command: "npm run check:config -- --env staging",
  },
  toolResult: {
    exit_code: 1,
    stderr: "Missing required key: OTLP_ENDPOINT",
  },
}

export interface PilotCaptureConfigPreview {
  captureMessageContent: boolean
  clientCaptureMessageContent: boolean
  otlpCaptureMessageContent: boolean
  fullConfigJson: string
  clientConfigJson: string
  otlpConfigJson: string
}

type GeneratedPilotConfig = {
  agents: Record<string, { enabled: boolean; captureMessageContent: boolean }>
  otlpTrace: {
    endpoint: string
    headers: Record<string, string>
    captureMessageContent: boolean
  }
}

export function buildPilotCapturePreviewConfig(
  captureMessageContent: boolean
): PilotCaptureConfigPreview {
  const raw = pilotConfiguration({
    deploymentUrl: SYNTHETIC_ORIGIN,
    agentId: PILOT_CAPTURE_PREVIEW_CLIENT_ID,
    projectUuid: SYNTHETIC_PROJECT_UUID,
    projectKey: SYNTHETIC_PROJECT_KEY,
    captureMessageContent,
    supplementalHttp: false,
  })
  if (!raw) {
    throw new Error("Failed to generate Pilot preview configuration")
  }
  const encodedPlaceholder = btoa(
    `${SYNTHETIC_PROJECT_UUID}:${SYNTHETIC_PROJECT_KEY}`
  )
  const fullConfigJson = raw
    .replaceAll(encodedPlaceholder, PILOT_CAPTURE_PLACEHOLDER_CREDENTIAL)
    .replaceAll(SYNTHETIC_ORIGIN, PILOT_CAPTURE_PLACEHOLDER_ORIGIN)

  const parsed = JSON.parse(fullConfigJson) as GeneratedPilotConfig
  const clientConfigJson = JSON.stringify({ agents: parsed.agents }, null, 2)
  const otlpConfigJson = JSON.stringify(
    { otlpTrace: parsed.otlpTrace },
    null,
    2
  )

  return {
    captureMessageContent,
    clientCaptureMessageContent:
      parsed.agents[PILOT_CAPTURE_PREVIEW_CLIENT_ID].captureMessageContent,
    otlpCaptureMessageContent: parsed.otlpTrace.captureMessageContent,
    fullConfigJson,
    clientConfigJson,
    otlpConfigJson,
  }
}

export interface PilotCaptureVisibleFields {
  toolName: string
  durationMs: number
  status: "OK"
  includeQuestionAndAnswer: boolean
  toolArgumentsJson: string | null
  toolResultJson: string | null
}

export function getPilotCaptureVisibleFields(
  captureMessageContent: boolean
): PilotCaptureVisibleFields {
  return {
    toolName: PILOT_CAPTURE_SIMULATED_TASK.toolName,
    durationMs: PILOT_CAPTURE_SIMULATED_TASK.durationMs,
    status: PILOT_CAPTURE_SIMULATED_TASK.status,
    includeQuestionAndAnswer: captureMessageContent,
    toolArgumentsJson: captureMessageContent
      ? JSON.stringify(PILOT_CAPTURE_SIMULATED_TASK.toolArguments, null, 2)
      : null,
    toolResultJson: captureMessageContent
      ? JSON.stringify(PILOT_CAPTURE_SIMULATED_TASK.toolResult, null, 2)
      : null,
  }
}

export function buildPilotSetupWizardUrl(spaceId: string) {
  const params = new URLSearchParams({
    tab: "market",
    setup: PILOT_CAPTURE_PREVIEW_PRODUCT,
  })
  if (spaceId) {
    params.set("spaceId", spaceId)
  }
  return `/access?${params.toString()}`
}
