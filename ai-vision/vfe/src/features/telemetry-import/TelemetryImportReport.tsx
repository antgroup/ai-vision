import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { ChevronRight, Download } from "lucide-react"

import { Button } from "@/components/ui/button"
import { isJournalExpired, telemetryImportApi } from "./api"
import { ImportRequestError } from "./feedback"
import { CopyableImportId, ImportJournalExpired } from "./ImportedTraces"
import { ImportTime } from "./TelemetryImportJobDetail"
import { ImportBreakdowns, ImportMetrics } from "./resultMetrics"
import type { ImportJobDetail, ImportReport } from "./types"

const usageFields = [
  "input",
  "output",
  "total",
  "cacheReadInput",
  "cacheWriteInput",
  "reasoning",
] as const
const batchFields = [
  "batches_sent",
  "partial_acceptances",
  "rejected_spans",
  "timeouts",
  "retries",
  "backoff_events",
] as const
const countFields = [
  "discovered_traces",
  "fetched_traces",
  "accepted_unverified",
  "verified",
  "already_present",
  "non_success",
] as const

function downloadFile(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement("a")
  anchor.href = url
  anchor.download = filename
  try {
    document.body.append(anchor)
    anchor.click()
  } finally {
    anchor.remove()
    URL.revokeObjectURL(url)
  }
}

function CompactReport({ report }: { report: ImportReport }) {
  const { t, i18n } = useTranslation()
  const unknown = t("telemetryImport.results.unknown")
  const number = new Intl.NumberFormat(i18n.language)
  const format = (value: number | null | undefined) =>
    value === null || value === undefined ? unknown : number.format(value)
  const time = (value: string | null) =>
    value ? <ImportTime timestamp={value} /> : unknown
  const { verified_totals: verified, left_behind: scores } = report
  const coverage = verified.usage_coverage
  const groups = Object.entries(report.non_success_source_trace_ids)
  const anomalies = Object.entries(report.anomalies)
  const stages = Object.entries(report.batch_audit.by_stage)

  return (
    <div className="space-y-4">
      {(groups.length > 0 || anomalies.length > 0) && (
        <div className="grid items-start gap-4 sm:grid-cols-2">
          {groups.length > 0 && (
            <section className="space-y-1 text-sm">
              <h3 className="font-medium">
                {t("telemetryImport.report.exceptionIds")}
              </h3>
              {groups.map(([key, group]) => (
                <details key={key} className="group/exception space-y-1 py-1">
                  <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm wrap-anywhere focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
                    <ChevronRight
                      className="size-4 shrink-0 text-muted-foreground group-open/exception:rotate-90"
                      aria-hidden="true"
                    />
                    {t("telemetryImport.report.exceptionGroup", {
                      category: t(`telemetryImport.results.delivery.${key}`, {
                        defaultValue: key,
                      }),
                      value: format(group.count),
                    })}
                  </summary>
                  <ul>
                    {group.source_trace_ids.map((id) => (
                      <li key={id}>
                        <CopyableImportId value={id} />
                      </li>
                    ))}
                  </ul>
                  {group.truncated && (
                    <p className="text-muted-foreground">
                      {t("telemetryImport.report.exceptionTruncated", {
                        cap: format(report.non_success_id_cap),
                      })}
                    </p>
                  )}
                </details>
              ))}
            </section>
          )}
          {anomalies.length > 0 && (
            <section className="space-y-2">
              <h3 className="text-sm font-medium">
                {t("telemetryImport.report.anomalies")}
              </h3>
              <ImportMetrics
                entries={anomalies.map(([key, count]) => [
                  t(`telemetryImport.report.anomaly.${key.replace(":", "_")}`, {
                    defaultValue: key,
                  }),
                  format(count),
                ])}
              />
            </section>
          )}
        </div>
      )}
      <div>
        <details className="group/fold border-t py-3">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium hover:text-foreground/70 focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground group-open/fold:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.report.breakdowns")}
          </summary>
          <div className="mt-3 space-y-3">
            <ImportBreakdowns
              delivery={report.delivery}
              completeness={report.source_completeness}
            />
          </div>
        </details>
        <details className="group/fold border-t py-3">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium hover:text-foreground/70 focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground group-open/fold:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.report.traceTotals")}
          </summary>
          <div className="mt-3 space-y-3">
            <ImportMetrics
              entries={countFields.map((key) => [
                t(`telemetryImport.report.counts.${key}`),
                format(report.counts[key]),
              ])}
            />
          </div>
        </details>
        <details className="group/fold border-t py-3">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium hover:text-foreground/70 focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground group-open/fold:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.report.verifiedTotals")}
          </summary>
          <div className="mt-3 space-y-3">
            <ImportMetrics
              entries={[
                [
                  t("telemetryImport.report.counts.verified"),
                  format(verified.traces),
                ],
                [
                  t("telemetryImport.report.verifiedSpans"),
                  format(verified.spans),
                ],
              ]}
            />
            <h4 className="text-sm font-medium">
              {t(
                coverage.complete
                  ? "telemetryImport.report.knownUsage"
                  : "telemetryImport.report.usageSubtotal"
              )}
            </h4>
            <p className="text-sm text-muted-foreground">
              {t("telemetryImport.report.usageCoverage", {
                known: format(coverage.known_calls),
                billable: format(coverage.billable_calls),
              })}{" "}
              {t(
                coverage.complete
                  ? "telemetryImport.report.coverageComplete"
                  : "telemetryImport.report.coverageIncomplete"
              )}{" "}
              {coverage.unknown_reason &&
                t(
                  `telemetryImport.report.usageReasons.${coverage.unknown_reason}`,
                  { defaultValue: unknown }
                )}
            </p>
            <ImportMetrics
              entries={usageFields.map((key) => [
                t(`telemetryImport.report.usage.${key}`),
                format(verified.known_usage[key]),
              ])}
            />
          </div>
        </details>
        <details className="group/fold border-t py-3">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium hover:text-foreground/70 focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground group-open/fold:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.report.batchAudit")}
          </summary>
          <div className="mt-3 space-y-3">
            <ImportMetrics
              entries={batchFields.map((key) => [
                t(`telemetryImport.report.batch.${key}`),
                format(report.batch_audit[key]),
              ])}
            />
            {stages.length > 0 && (
              <details className="space-y-2 rounded-md border p-3 text-sm">
                <summary className="cursor-pointer font-medium">
                  {t("telemetryImport.report.byStage")}
                </summary>
                {stages.map(([stage, counts]) => (
                  <div key={stage} className="space-y-2">
                    <h4 className="font-mono wrap-anywhere">{stage}</h4>
                    <ImportMetrics
                      entries={batchFields.map((key) => [
                        t(`telemetryImport.report.batch.${key}`),
                        format(counts[key]),
                      ])}
                    />
                  </div>
                ))}
              </details>
            )}
          </div>
        </details>
        <details className="group/fold border-t py-3">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium hover:text-foreground/70 focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground group-open/fold:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.report.leftBehind")}
          </summary>
          <div className="mt-3 space-y-3">
            <p className="text-sm text-muted-foreground">
              {t("telemetryImport.report.scoresV1")}
            </p>
            <ImportMetrics
              entries={[
                [
                  t("telemetryImport.report.scores"),
                  format(scores.scores_left_behind),
                ],
              ]}
            />
            {scores.window_bounded && (
              <p className="text-sm text-muted-foreground">
                {t("telemetryImport.report.scoresWindowBounded")}
              </p>
            )}
            {scores.scores_left_behind === null &&
              scores.reason === "scores_count_unavailable" && (
                <p className="text-sm text-muted-foreground">
                  {t("telemetryImport.report.scoresUnavailable")}
                </p>
              )}
          </div>
        </details>
        <details className="group/fold border-t py-3">
          <summary className="flex cursor-pointer list-none items-center gap-1.5 rounded-sm text-sm font-medium hover:text-foreground/70 focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 shrink-0 text-muted-foreground group-open/fold:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.report.execution")}
          </summary>
          <div className="mt-3 space-y-3">
            <ImportMetrics
              entries={[
                [
                  t("telemetryImport.report.jobState"),
                  t(`telemetryImport.status.${report.job_state}`),
                ],
                [
                  t("telemetryImport.report.executionOutcome"),
                  report.execution_outcome
                    ? t(`telemetryImport.status.${report.execution_outcome}`)
                    : unknown,
                ],
                [
                  t("telemetryImport.jobs.window"),
                  <>
                    {time(report.window.from)} – {time(report.window.to)}
                  </>,
                ],
                [t("telemetryImport.report.started"), time(report.started_at)],
                [t("telemetryImport.jobs.finished"), time(report.finished_at)],
                [t("telemetryImport.report.closed"), time(report.closed_at)],
                [
                  t("telemetryImport.report.version"),
                  report.aivision_version || unknown,
                ],
                [
                  t("telemetryImport.report.mappingVersion"),
                  format(report.mapping_version),
                ],
                [
                  t("telemetryImport.report.idScheme"),
                  format(report.id_scheme),
                ],
              ]}
            />
          </div>
        </details>
      </div>{" "}
    </div>
  )
}

export function TelemetryImportReport({
  job,
  journalError,
  onJournalExpired,
}: {
  job: ImportJobDetail
  journalError: unknown
  onJournalExpired: (error: unknown) => void
}) {
  const { t } = useTranslation()
  const [exportError, setExportError] = useState<unknown>(null)
  const [exporting, setExporting] = useState(false)
  const [reportDownloadError, setReportDownloadError] = useState(false)
  const report = useQuery({
    queryKey: [
      "telemetry-import-report",
      job.space_uuid,
      job.uuid,
      job.state,
      job.gmt_modified,
    ],
    queryFn: ({ signal }) =>
      telemetryImportApi.getReport(job.space_uuid, job.uuid, signal),
    retry: false,
  })
  const expired = [journalError, report.error].find(isJournalExpired)
  const exportIds = async () => {
    setExporting(true)
    setExportError(null)
    try {
      const { blob, filename } =
        await telemetryImportApi.downloadImportedTraceIds(
          job.space_uuid,
          job.uuid
        )
      downloadFile(blob, filename)
    } catch (error) {
      if (isJournalExpired(error)) onJournalExpired(error)
      else setExportError(error)
    } finally {
      setExporting(false)
    }
  }
  const downloadReport = () => {
    if (!report.data) return
    setReportDownloadError(false)
    try {
      downloadFile(
        new Blob([JSON.stringify(report.data, null, 2)], {
          type: "application/json",
        }),
        `telemetry-import-${job.uuid}-report.json`
      )
    } catch {
      setReportDownloadError(true)
    }
  }

  return (
    <section
      className="min-w-0 space-y-4"
      aria-label={t("telemetryImport.report.title")}
    >
      {report.isPending && (
        <p role="status" className="text-sm">
          {t("telemetryImport.report.loading")}
        </p>
      )}
      {report.isError &&
        (isJournalExpired(report.error) ? (
          <p role="status" className="text-sm text-muted-foreground">
            {t("telemetryImport.report.noSnapshot")}
          </p>
        ) : (
          <div className="space-y-2">
            <ImportRequestError error={report.error} />
            <Button
              variant="outline"
              size="sm"
              onClick={() => void report.refetch()}
            >
              {t("common.retry")}
            </Button>
          </div>
        ))}
      {(report.data?.execution_outcome ?? job.state) ===
        "completed_with_errors" && (
        <p className="rounded-xl bg-[var(--color-bg-warning)] px-4 py-3 text-sm">
          {t("telemetryImport.report.partial")}
        </p>
      )}
      <div className="space-y-2">
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={!report.data || isJournalExpired(report.error)}
            size="sm"
            className="h-auto min-h-8 max-w-full whitespace-normal"
            onClick={downloadReport}
          >
            <Download aria-hidden="true" />
            {t("telemetryImport.report.download")}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={exporting || !!expired}
            size="sm"
            className="h-auto min-h-8 max-w-full whitespace-normal"
            onClick={() => void exportIds()}
          >
            <Download aria-hidden="true" />
            {exporting
              ? t("telemetryImport.report.exporting")
              : t("telemetryImport.report.export")}
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          {t("telemetryImport.report.auditOnly")}
        </p>
        {reportDownloadError && (
          <p role="alert" className="text-sm text-destructive">
            {t("telemetryImport.requestFailed")}
          </p>
        )}
        {!!expired && <ImportJournalExpired error={expired} />}
        {!!exportError && !isJournalExpired(exportError) && (
          <ImportRequestError error={exportError} />
        )}
      </div>
      {report.data && !isJournalExpired(report.error) && (
        <CompactReport report={report.data} />
      )}
      {!report.data && !expired && (
        <ImportBreakdowns
          delivery={job.delivery_breakdown}
          completeness={job.source_completeness_breakdown}
        />
      )}
      <Link
        to={`/settings?${new URLSearchParams({ spaceId: job.space_uuid })}`}
        className="inline-block text-sm text-primary underline underline-offset-4"
      >
        {t("telemetryImport.report.detachSource")}
      </Link>
    </section>
  )
}
