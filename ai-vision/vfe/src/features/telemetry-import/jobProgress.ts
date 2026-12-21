import type { ImportJobDetail, ImportJobState, ImportJobSummary } from "./types"

export const importRefreshInterval = 4000
export const liveImportStates = new Set<ImportJobState>([
  "queued",
  "running",
  "pausing",
  "cancelling",
])

// Match FAILED_OUTCOMES in the import service.
const failedOutcomes = [
  "source_failed",
  "source_changed",
  "rejected",
  "partially_rejected",
  "span_too_large",
  "verification_limit_exceeded",
  "id_collision",
  "trace_without_observations",
  "absent_after_write",
  "verify_mismatch",
] as const

function deliveryProgress(job: ImportJobDetail) {
  const delivery = job.journal_pruned_at ? undefined : job.delivery_breakdown
  if (delivery && Object.keys(delivery).length > 0) {
    return {
      discovered: Object.values(delivery).reduce(
        (sum, count) => sum + count,
        0
      ),
      verified: delivery.verified ?? 0,
      already_present: delivery.already_present ?? 0,
      accepted_unverified: delivery.accepted_unverified ?? 0,
      failed: failedOutcomes.reduce(
        (sum, state) => sum + (delivery[state] ?? 0),
        0
      ),
    }
  }
}

export function importJobProgress(job: ImportJobSummary | ImportJobDetail) {
  const progress =
    "delivery_breakdown" in job ? deliveryProgress(job) : undefined
  if (progress) return progress
  const count = (key: string) =>
    typeof job.counters[key] === "number" ? job.counters[key] : undefined
  return {
    discovered: count("discovered"),
    verified: count("verified"),
    already_present: count("already_present"),
    accepted_unverified: count("accepted_unverified"),
    failed: count("failed"),
  }
}

export function importJobTransitioned(
  previous: ImportJobSummary,
  current: ImportJobSummary
) {
  return (
    previous.state !== current.state ||
    previous.gmt_modified !== current.gmt_modified ||
    previous.finished_at !== current.finished_at ||
    previous.closed_at !== current.closed_at
  )
}

export function reconcileImportJob(
  summary: ImportJobSummary,
  detail: ImportJobDetail | undefined
): ImportJobSummary {
  if (
    !detail ||
    Date.parse(summary.gmt_modified) > Date.parse(detail.gmt_modified)
  ) {
    return summary
  }

  return {
    ...summary,
    state: detail.state,
    counters: { ...detail.counters, ...deliveryProgress(detail) },
    gmt_modified: detail.gmt_modified,
    finished_at: detail.finished_at,
    closed_at: detail.closed_at,
    last_error_code: detail.last_error_code,
    source_config: detail.source_config,
  }
}
