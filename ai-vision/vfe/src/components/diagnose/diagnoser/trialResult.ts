import type { MetricDTO, TrialResponse } from "../types"

function record(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

/** Attribution is optional and only runs for bad metrics. */
export function trialAttribution(result: TrialResponse, metric: MetricDTO) {
  if (metric.verdict !== "bad") return
  const classification = record(result.execution.evidence?.classification)
  const cause = record(record(classification?.metrics)?.[metric.name])
  if (!cause) return

  const { status } = cause
  if (
    status === "invalid_input" ||
    status === "invalid_response" ||
    status === "judge_unavailable" ||
    status === "budget_exhausted"
  ) {
    return { failure: status }
  }
  if (typeof cause.classification === "string") {
    return {
      classification: cause.classification,
      reason:
        typeof cause.classification_reason === "string"
          ? cause.classification_reason
          : undefined,
    }
  }
}

/** Execution success alone does not mean this Trace received a verdict. */
export function isValidatedTrial(result: TrialResponse | null): boolean {
  return Boolean(
    result &&
    result.execution.status === "succeeded" &&
    !result.skipped &&
    (result.verdict === "good" || result.verdict === "bad") &&
    result.metrics.length > 0 &&
    result.metrics.every(
      (metric) => metric.verdict === "good" || metric.verdict === "bad"
    )
  )
}
