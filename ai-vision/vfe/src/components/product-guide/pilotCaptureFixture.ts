import { pilotConfiguration } from "../../pages/onboarding/pilotSetup.ts"

export const PILOT_PREVIEW_CLIENT_ID = "codex"
export const PILOT_PREVIEW_ORIGIN = "https://example.invalid"
export const PILOT_PREVIEW_PROJECT_UUID = "00000000-0000-4000-8000-000000000000"
export const PILOT_PREVIEW_PROJECT_KEY = "<PROJECT_KEY>"
export const PILOT_PREVIEW_ORIGIN_PLACEHOLDER = "<AI_VISION_ORIGIN>"
export const PILOT_PREVIEW_TOKEN_PLACEHOLDER =
  "<BASE64_AGENT_UUID_AND_PROJECT_KEY>"

export const PILOT_CAPTURE_PREVIEW_TASK = {
  toolName: "lookup_release_notes",
  duration: "184ms",
  status: "ok",
  question: "Summarize the changes in the latest simulated release note.",
  answer:
    "Simulated summary: added timeout retry guidance and tightened request validation.",
  arguments: {
    service: "demo-gateway",
    version: "2027.1-preview",
  },
  result: {
    status: "ok",
    notes: ["Retry guidance added", "Request validation tightened"],
  },
} as const

export interface PilotTaskPreviewFields {
  toolName: string
  duration: string
  status: string
  question?: string
  answer?: string
  arguments?: Record<string, unknown>
  result?: Record<string, unknown>
}

/**
 * Project the synthetic task to the fields reported for the chosen capture state.
 * Never reads local sessions, credentials, or live workspace data.
 */
export function visiblePilotTaskFields(
  captureMessageContent: boolean
): PilotTaskPreviewFields {
  const base = {
    toolName: PILOT_CAPTURE_PREVIEW_TASK.toolName,
    duration: PILOT_CAPTURE_PREVIEW_TASK.duration,
    status: PILOT_CAPTURE_PREVIEW_TASK.status,
  }
  if (!captureMessageContent) return base
  return {
    ...base,
    question: PILOT_CAPTURE_PREVIEW_TASK.question,
    answer: PILOT_CAPTURE_PREVIEW_TASK.answer,
    arguments: PILOT_CAPTURE_PREVIEW_TASK.arguments,
    result: PILOT_CAPTURE_PREVIEW_TASK.result,
  }
}

/**
 * Build the Pilot configuration preview using the production generator
 * and non-secret placeholder credentials.
 */
export function buildPilotCapturePreviewConfig(
  captureMessageContent: boolean
): string {
  const config = pilotConfiguration({
    agentId: PILOT_PREVIEW_CLIENT_ID,
    deploymentUrl: PILOT_PREVIEW_ORIGIN,
    projectUuid: PILOT_PREVIEW_PROJECT_UUID,
    projectKey: PILOT_PREVIEW_PROJECT_KEY,
    captureMessageContent,
  })
  if (!config) {
    throw new Error("Unable to generate Pilot capture preview configuration")
  }
  return config
    .replaceAll(
      btoa(`${PILOT_PREVIEW_PROJECT_UUID}:${PILOT_PREVIEW_PROJECT_KEY}`),
      PILOT_PREVIEW_TOKEN_PLACEHOLDER
    )
    .replaceAll(PILOT_PREVIEW_ORIGIN, PILOT_PREVIEW_ORIGIN_PLACEHOLDER)
}
