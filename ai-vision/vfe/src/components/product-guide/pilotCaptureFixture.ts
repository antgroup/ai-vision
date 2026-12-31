import { pilotConfiguration } from "../../pages/onboarding/pilotSetup.ts"

export const PILOT_CAPTURE_PREVIEW_CLIENT = {
  agentId: "codex",
  product: "Codex",
  displayName: "Codex",
} as const

const PLACEHOLDER_ORIGIN = "https://example.invalid"
const PLACEHOLDER_ORIGIN_TOKEN = "<AI_VISION_ORIGIN>"
const PLACEHOLDER_PROJECT_UUID = "00000000-0000-4000-8000-000000000000"
const PLACEHOLDER_PROJECT_KEY = "<PROJECT_KEY>"
const PLACEHOLDER_BASIC_TOKEN = "<BASE64_AGENT_UUID_AND_PROJECT_KEY>"

export interface SimulatedPilotTask {
  readonly clientName: string
  readonly toolName: string
  readonly durationMs: number
  readonly status: "ok"
  readonly question: string
  readonly answer: string
  readonly toolArguments: string
  readonly toolResult: string
}

export const SIMULATED_PILOT_TASK: SimulatedPilotTask = {
  clientName: PILOT_CAPTURE_PREVIEW_CLIENT.displayName,
  toolName: "read_file",
  durationMs: 142,
  status: "ok",
  question:
    "Check why retries stopped after attempt 2 in src/retry.ts and summarize the threshold.",
  answer:
    "MAX_RETRY_ATTEMPTS is set to 2 on line 24 of src/retry.ts, so the loop exits after the second failure with a 500 ms backoff.",
  toolArguments: JSON.stringify(
    { path: "src/retry.ts", start_line: 18, end_line: 42 },
    null,
    2
  ),
  toolResult: JSON.stringify(
    { lines: 25, max_attempts: 2, backoff_ms: 500 },
    null,
    2
  ),
}

export interface ProjectedSimulatedTask {
  readonly simulated: true
  readonly captureMessageContent: boolean
  readonly clientName: string
  readonly toolName: string
  readonly durationMs: number
  readonly status: "ok"
  readonly question: string | null
  readonly answer: string | null
  readonly toolArguments: string | null
  readonly toolResult: string | null
}

export function projectSimulatedTask(
  captureMessageContent: boolean
): ProjectedSimulatedTask {
  return {
    simulated: true,
    captureMessageContent,
    clientName: SIMULATED_PILOT_TASK.clientName,
    toolName: SIMULATED_PILOT_TASK.toolName,
    durationMs: SIMULATED_PILOT_TASK.durationMs,
    status: SIMULATED_PILOT_TASK.status,
    question: captureMessageContent ? SIMULATED_PILOT_TASK.question : null,
    answer: captureMessageContent ? SIMULATED_PILOT_TASK.answer : null,
    toolArguments: captureMessageContent
      ? SIMULATED_PILOT_TASK.toolArguments
      : null,
    toolResult: captureMessageContent ? SIMULATED_PILOT_TASK.toolResult : null,
  }
}

export interface PilotCaptureConfigPreview {
  readonly captureMessageContent: boolean
  readonly fullConfig: string
  readonly clientConfig: string
  readonly otlpConfig: string
  readonly parsed: {
    agents: Record<string, { enabled: boolean; captureMessageContent: boolean }>
    otlpTrace: {
      endpoint: string
      headers: Record<string, string>
      captureMessageContent: boolean
    }
  }
}

export function buildPilotCapturePreviewConfig(
  captureMessageContent: boolean
): PilotCaptureConfigPreview {
  const encodedPlaceholder = btoa(
    `${PLACEHOLDER_PROJECT_UUID}:${PLACEHOLDER_PROJECT_KEY}`
  )
  const generated = pilotConfiguration({
    deploymentUrl: PLACEHOLDER_ORIGIN,
    agentId: PILOT_CAPTURE_PREVIEW_CLIENT.agentId,
    projectUuid: PLACEHOLDER_PROJECT_UUID,
    projectKey: PLACEHOLDER_PROJECT_KEY,
    captureMessageContent,
    supplementalHttp: false,
  })
  if (!generated) {
    throw new Error("Failed to generate Pilot content capture preview config")
  }
  const fullConfig = generated
    .replaceAll(encodedPlaceholder, PLACEHOLDER_BASIC_TOKEN)
    .replaceAll(PLACEHOLDER_ORIGIN, PLACEHOLDER_ORIGIN_TOKEN)
  const parsed = JSON.parse(fullConfig) as PilotCaptureConfigPreview["parsed"]
  return {
    captureMessageContent,
    fullConfig,
    clientConfig: JSON.stringify({ agents: parsed.agents }, null, 2),
    otlpConfig: JSON.stringify({ otlpTrace: parsed.otlpTrace }, null, 2),
    parsed,
  }
}

export function pilotSetupWizardUrl(
  currentSearch = "",
  fallbackSpaceId?: string
): string {
  const current = new URLSearchParams(currentSearch)
  const next = new URLSearchParams()
  const spaceId = current.get("spaceId") || fallbackSpaceId
  if (spaceId) next.set("spaceId", spaceId)
  next.set("tab", "market")
  next.set("pilot", PILOT_CAPTURE_PREVIEW_CLIENT.product)
  return `/access?${next.toString()}`
}
