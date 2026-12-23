import { useQuery } from "@tanstack/react-query"
import { useState } from "react"
import { ChevronRight } from "lucide-react"
import { useTranslation } from "react-i18next"

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ImportTime } from "./TelemetryImportJobDetail"
import { TelemetryImportReport } from "./TelemetryImportReport"
import { ImportedTraces } from "./ImportedTraces"
import { ImportBreakdowns, ImportMetrics } from "./resultMetrics"
import {
  importJobProgress,
  importRefreshInterval,
  liveImportStates,
} from "./jobProgress"
import { isJournalExpired, verifiedTracesQuery } from "./api"
import type { ImportJobDetail, ImportJobState, ImportReadiness } from "./types"

const terminalStates = new Set<ImportJobState>([
  "completed",
  "completed_with_errors",
  "failed",
  "cancelled",
  "closed",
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
  const { counters, preflight_result: preflight } = job
  const {
    discovered,
    verified,
    already_present: unchanged,
    accepted_unverified: waiting,
    failed,
  } = importJobProgress(job)
  const numberOf = (value?: number) =>
    value === undefined
      ? t("telemetryImport.results.unknown")
      : number.format(value)
  const entries = [
    [t("telemetryImport.results.discovered"), discovered],
    [t("telemetryImport.flow.verified"), verified],
    [t("telemetryImport.results.delivery.already_present"), unchanged],
    [t("telemetryImport.results.waiting"), waiting],
    [t("telemetryImport.flow.failed"), failed],
  ] as const
  const active = !terminalStates.has(job.state)
  const estimate = preflight.estimate
  const estimatedTraces = estimate?.estimated_traces ?? 0
  const remaining = active
    ? Math.max(
        0,
        Math.max(estimatedTraces, discovered ?? 0) -
          (verified ?? 0) -
          (unchanged ?? 0) -
          (failed ?? 0)
      )
    : 0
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
    <>
      <dl className="grid grid-cols-2 gap-y-2.5 border-y py-4 sm:grid-cols-5">
        {entries.map(([label, value]) => (
          <div
            key={label}
            className="min-w-0 border-l px-4 first:border-0 first:pl-0 max-sm:first:col-span-2 max-sm:first:flex max-sm:first:items-baseline max-sm:first:gap-2 max-sm:first:border-b max-sm:first:pb-2 max-sm:even:border-0 max-sm:even:pl-0 sm:px-5"
          >
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd
              className={`mt-1 text-xl font-medium wrap-anywhere tabular-nums ${label === t("telemetryImport.flow.failed") && value ? "text-destructive" : ""}`}
            >
              {numberOf(value)}
            </dd>
          </div>
        ))}
      </dl>
      {active && (
        <details className="group/runtime text-sm">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 group-open/runtime:rotate-90"
              aria-hidden="true"
            />
            <span className="inline-flex flex-wrap items-baseline gap-x-4 gap-y-1 align-top text-xs">
              <span>
                {t("telemetryImport.results.stageProgress")}{" "}
                <span className="font-medium text-foreground">
                  {settledStages} /{" "}
                  {job.stages.filter(({ state }) => state !== "split").length}
                </span>
              </span>
              {estimateSeconds !== null && job.state === "running" && (
                <span>
                  {t("telemetryImport.results.remaining")}{" "}
                  <span className="font-medium text-foreground">
                    {t("telemetryImport.results.seconds", {
                      value: number.format(estimateSeconds),
                    })}
                  </span>
                </span>
              )}
            </span>
          </summary>
          <div className="mt-3">
            <ImportMetrics
              entries={[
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
                        <ImportTime
                          key="heartbeat"
                          timestamp={job.heartbeat_at}
                        />,
                      ] as const,
                    ]
                  : []),
              ]}
            />
          </div>
        </details>
      )}
    </>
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
  const { t } = useTranslation()
  const visible = job.state !== "draft" && job.state !== "ready"
  const live = liveImportStates.has(job.state)
  const [expiredJournal, setExpiredJournal] = useState<unknown>(null)
  const journal = useQuery({
    ...verifiedTracesQuery(job, undefined, setExpiredJournal),
    enabled: visible && !expiredJournal,
    refetchInterval: (query) =>
      live && !isJournalExpired(query.state.error)
        ? importRefreshInterval
        : false,
  })
  if (!visible) return null
  const terminal = terminalStates.has(job.state)
  return (
    <div className="min-w-0 space-y-4">
      <LiveMetrics job={job} readiness={readiness} />
      <Tabs defaultValue="traces" className="gap-4">
        <div className="border-b">
          <TabsList variant="line" className="max-w-full">
            <TabsTrigger
              className="px-2 first:pl-0 max-sm:text-xs"
              value="traces"
            >
              {t("telemetryImport.results.importedTraces")}
            </TabsTrigger>
            <TabsTrigger className="px-2 max-sm:text-xs" value="details">
              {terminal
                ? t("telemetryImport.report.tab")
                : t("telemetryImport.results.runtime")}
            </TabsTrigger>
          </TabsList>
        </div>
        <TabsContent
          value="traces"
          forceMount
          className="min-w-0 data-[state=inactive]:hidden"
        >
          <ImportedTraces
            job={job}
            fallbackProduct={fallbackProduct}
            journal={journal}
            expiredJournal={expiredJournal}
            onJournalExpired={setExpiredJournal}
          />
        </TabsContent>
        <TabsContent value="details" className="min-w-0">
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
        </TabsContent>
      </Tabs>
    </div>
  )
}
