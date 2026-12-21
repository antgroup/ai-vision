import { useQuery } from "@tanstack/react-query"
import { useState } from "react"
import { useTranslation } from "react-i18next"

import { ImportTime } from "./TelemetryImportJobDetail"
import { TelemetryImportReport } from "./TelemetryImportReport"
import { ImportedTraces } from "./ImportedTraces"
import { ImportBreakdowns, ImportMetrics } from "./resultMetrics"
import { nonSuccessDeliveryStates } from "./types"
import { isJournalExpired, verifiedTracesQuery } from "./api"
import type { ImportJobDetail, ImportJobState, ImportReadiness } from "./types"

const terminalStates = new Set<ImportJobState>([
  "completed",
  "completed_with_errors",
  "failed",
  "cancelled",
  "closed",
])

const liveImportStates = new Set<ImportJobState>([
  "queued",
  "running",
  "pausing",
  "cancelling",
])

function LiveMetrics({
  job,
  readiness,
}: {
  job: ImportJobDetail
  readiness?: ImportReadiness
}) {
  const { t, i18n } = useTranslation()
  const number = new Intl.NumberFormat(i18n.language, {
    maximumFractionDigits: 2,
  })
  const {
    counters,
    delivery_breakdown: delivery,
    preflight_result: preflight,
  } = job
  const verified = delivery.verified ?? counters.verified ?? 0
  const unchanged = delivery.already_present ?? counters.already_present ?? 0
  const failed = nonSuccessDeliveryStates.reduce(
    (total, key) =>
      total + (key === "delivery_uncertain" ? 0 : (delivery[key] ?? 0)),
    0
  )
  const estimate = preflight.estimate
  const estimatedTraces = estimate?.estimated_traces ?? 0
  const remaining =
    Math.max(estimatedTraces, counters.discovered ?? 0) -
    verified -
    unchanged -
    failed
  const estimateSeconds =
    estimate && estimatedTraces > 0 && remaining > 0
      ? Math.ceil(
          (estimate.estimated_duration_seconds * remaining) / estimatedTraces
        )
      : null
  const rateLimit = readiness?.job_limits.write_rate_limit_rps
  const settledStages = job.stages.filter(
    ({ state }) =>
      state === "completed" || state === "failed" || state === "skipped"
  ).length

  return (
    <ImportMetrics
      entries={[
        [
          t("telemetryImport.results.delivery.accepted_unverified"),
          number.format(delivery.accepted_unverified ?? 0),
        ],
        [
          t("telemetryImport.results.delivery.verified"),
          number.format(verified),
        ],
        [
          t("telemetryImport.results.delivery.already_present"),
          number.format(unchanged),
        ],
        [t("telemetryImport.results.failedTraces"), number.format(failed)],
        [
          t("telemetryImport.results.stageProgress"),
          t("telemetryImport.results.countOf", {
            count: number.format(settledStages),
            total: number.format(
              job.stages.filter(({ state }) => state !== "split").length
            ),
          }),
        ],
        [
          t("telemetryImport.results.jobRate"),
          t("telemetryImport.results.requestsPerSecond", {
            value: number.format(job.rate_limit_rps),
          }),
        ],
        ...(rateLimit !== undefined
          ? [
              [
                t("telemetryImport.results.deploymentRate"),
                t("telemetryImport.results.requestsPerSecond", {
                  value: number.format(rateLimit),
                }),
              ] as const,
            ]
          : []),
        ...(counters.write_backoffs !== undefined
          ? [
              [
                t("telemetryImport.results.writeBackoffs"),
                number.format(counters.write_backoffs),
              ] as const,
            ]
          : []),
        ...(counters.readback_backoffs !== undefined
          ? [
              [
                t("telemetryImport.results.readbackBackoffs"),
                number.format(counters.readback_backoffs),
              ] as const,
            ]
          : []),
        ...(job.heartbeat_at
          ? [
              [
                t("telemetryImport.results.heartbeat"),
                <ImportTime key="heartbeat" timestamp={job.heartbeat_at} />,
              ] as const,
            ]
          : []),
        ...(estimateSeconds !== null && job.state === "running"
          ? [
              [
                t("telemetryImport.results.remaining"),
                t("telemetryImport.results.seconds", {
                  value: number.format(estimateSeconds),
                }),
              ] as const,
            ]
          : []),
      ]}
    />
  )
}

export function TelemetryImportResults({
  job,
  readiness,
  fallbackProduct,
}: {
  job: ImportJobDetail
  readiness?: ImportReadiness
  fallbackProduct?: string
}) {
  const visible = job.state !== "draft" && job.state !== "ready"
  const live = liveImportStates.has(job.state)
  const [expiredJournal, setExpiredJournal] = useState<unknown>(null)
  const journal = useQuery({
    ...verifiedTracesQuery(job),
    enabled: visible,
    refetchInterval: (query) =>
      live && !isJournalExpired(query.state.error) ? 4000 : false,
  })
  if (!visible) return null
  const terminal = terminalStates.has(job.state)
  return (
    <div className="min-w-0 space-y-4 border-t pt-4">
      {!terminal && <LiveMetrics job={job} readiness={readiness} />}
      <ImportedTraces
        job={job}
        fallbackProduct={fallbackProduct}
        journal={journal}
        expiredJournal={expiredJournal}
        onJournalExpired={setExpiredJournal}
      />
      {terminal ? (
        <TelemetryImportReport
          job={job}
          journalError={expiredJournal ?? journal.error}
          onJournalExpired={setExpiredJournal}
        />
      ) : (
        <ImportBreakdowns
          delivery={job.delivery_breakdown}
          completeness={job.source_completeness_breakdown}
        />
      )}
    </div>
  )
}
