import { useRef, useState, type ReactNode } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { RefreshCw } from "lucide-react"

import { AlertDialogContent } from "@/components/dialogs/AlertDialogContent"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
} from "@/components/ui/card"
import {
  importJobQueryKey,
  importJobsQueryKey,
  parseTelemetryImportError,
  telemetryImportApi,
} from "./api"
import { HistoryOriginInfo } from "./DeploymentReadiness"
import { formatBytes, readinessBlockers } from "./readiness"
import { ImportIssues, ImportRequestError } from "./feedback"
import type {
  ImportJobAction,
  ImportJobDetail,
  ImportJobState,
  ImportJobSummary,
  ImportReadiness,
  PreflightResult,
} from "./types"

const jobActions = {
  check: telemetryImportApi.checkJob,
  start: telemetryImportApi.startJob,
  pause: telemetryImportApi.pauseJob,
  resume: telemetryImportApi.resumeJob,
  cancel: telemetryImportApi.cancelJob,
  "retry-failed": telemetryImportApi.retryFailedJob,
  close: telemetryImportApi.closeJob,
}
const polledStates: ImportJobState[] = [
  "queued",
  "running",
  "pausing",
  "cancelling",
]
const idleCancelStates: ImportJobState[] = [
  "draft",
  "ready",
  "queued",
  "paused",
]
const activeCancelStates: ImportJobState[] = ["running", "pausing"]
const closeStates: ImportJobState[] = [
  "completed",
  "completed_with_errors",
  "failed",
  "cancelled",
]
const retryOutcomes = [
  "source_failed",
  "delivery_uncertain",
  "rejected",
  "partially_rejected",
  "verify_mismatch",
]

export function ImportJobBadge({ state }: { state: ImportJobState }) {
  const { t } = useTranslation()
  return (
    <Badge
      variant={
        state === "failed"
          ? "destructive"
          : polledStates.includes(state)
            ? "default"
            : "secondary"
      }
    >
      {t(`telemetryImport.status.${state}`)}
    </Badge>
  )
}

export function JobCounters({
  job,
}: {
  job: ImportJobSummary & Partial<ImportJobDetail>
}) {
  const { t, i18n } = useTranslation()
  const number = Intl.NumberFormat(i18n.language)
  return (
    <span>
      {t("telemetryImport.jobs.counts", {
        found: number.format(job.counters.discovered ?? 0),
        verified: number.format(
          job.counters.verified ?? job.delivery_breakdown?.verified ?? 0
        ),
        unchanged: number.format(
          job.counters.already_present ??
            job.delivery_breakdown?.already_present ??
            0
        ),
        failed: number.format(job.counters.failed ?? 0),
      })}
    </span>
  )
}

export function ImportTime({
  timestamp,
  milliseconds = false,
}: {
  timestamp: string
  milliseconds?: boolean
}) {
  const { i18n } = useTranslation()
  return (
    <time dateTime={timestamp} title={timestamp}>
      {new Date(timestamp).toLocaleString(i18n.language, {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        fractionalSecondDigits: milliseconds ? 3 : undefined,
        timeZoneName: "short",
      })}
    </time>
  )
}

function PreflightSummary({
  result,
  readiness,
}: {
  result: PreflightResult
  readiness?: ImportReadiness
}) {
  const { t, i18n } = useTranslation()
  const number = Intl.NumberFormat(i18n.language, { maximumFractionDigits: 1 })
  const { estimate, blocking_errors, warnings } = result
  return (
    <section
      className="space-y-3 border-t pt-4"
      aria-label={t("telemetryImport.preflight.title")}
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-medium">{t("telemetryImport.preflight.title")}</h3>
        <Badge variant={result.passed ? "secondary" : "destructive"}>
          {t(
            result.passed
              ? "telemetryImport.preflight.passed"
              : "telemetryImport.preflight.failed"
          )}
        </Badge>
        <span className="text-xs text-muted-foreground">
          <ImportTime timestamp={result.checked_at} />
        </span>
      </div>
      <ImportIssues kind="blocking" keys={blocking_errors} />
      {blocking_errors.some((key) => key.startsWith("history_")) && (
        <HistoryOriginInfo history={readiness?.history_origin} />
      )}
      <ImportIssues kind="warning" keys={warnings} />
      {estimate && (
        <div className="space-y-1 text-sm">
          <p className="font-medium">
            {t("telemetryImport.preflight.estimate", {
              traces: number.format(estimate.estimated_traces),
              seconds: number.format(estimate.estimated_duration_seconds),
              bytes: formatBytes(estimate.estimated_raw_bytes, i18n.language),
            })}
          </p>
          <p className="text-muted-foreground">
            {t("telemetryImport.preflight.disk")}
          </p>
        </div>
      )}
    </section>
  )
}

function ConfirmJobAction({
  action,
  disabled,
  onConfirm,
}: {
  action: "cancel" | "close"
  disabled: boolean
  onConfirm: () => void
}) {
  const { t } = useTranslation()
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button type="button" variant="outline" disabled={disabled}>
          {t(`telemetryImport.actions.${action}`)}
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {t(`telemetryImport.confirm.${action}.title`)}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t(`telemetryImport.confirm.${action}.body`)}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>
            {t("telemetryImport.confirm.keep")}
          </AlertDialogCancel>
          <AlertDialogAction onClick={onConfirm}>
            {t(`telemetryImport.actions.${action}`)}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

export function TelemetryImportJobDetail({
  spaceId,
  jobUuid,
  readiness,
  agentName,
  initialError,
  renderResults,
}: {
  spaceId: string
  jobUuid: string
  readiness?: ImportReadiness
  agentName: (uuid: string) => string
  initialError?: unknown
  renderResults?: (job: ImportJobDetail) => ReactNode
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [operation, setOperation] = useState<ImportJobAction>()
  const [actionError, setActionError] = useState<unknown>(initialError)
  const [blockedReadiness, setBlockedReadiness] =
    useState<ImportReadiness | null>()
  const [needsCheck, setNeedsCheck] = useState(false)
  const inFlight = useRef(false)
  const jobKey = importJobQueryKey(spaceId, jobUuid)
  const detail = useQuery({
    queryKey: jobKey,
    queryFn: ({ signal }) =>
      telemetryImportApi.getJob(spaceId, jobUuid, signal),
    staleTime: 1500,
    retry: 2,
    refetchOnWindowFocus: false,
    refetchInterval: (query) =>
      !operation &&
      query.state.data &&
      polledStates.includes(query.state.data.state) &&
      query.state.status !== "error"
        ? 4000
        : false,
  })
  const job = detail.data

  const perform = async (action: ImportJobAction) => {
    if (inFlight.current) return
    inFlight.current = true
    setOperation(action)
    setActionError(undefined)
    try {
      await queryClient.cancelQueries({ queryKey: jobKey, exact: true })
      const updated = await jobActions[action](spaceId, jobUuid)
      queryClient.setQueryData(jobKey, updated)
      if (action === "check") setNeedsCheck(false)
      void queryClient.invalidateQueries({
        queryKey: importJobsQueryKey(spaceId),
      })
    } catch (error) {
      const parsed = parseTelemetryImportError(error)
      if (parsed.key === "telemetry_import_check_required") setNeedsCheck(true)
      if (parsed.key === "telemetry_import_disabled")
        setBlockedReadiness(readiness ?? null)
      setActionError(error)
      if (parsed.status === 409) void detail.refetch()
    } finally {
      inFlight.current = false
      setOperation(undefined)
    }
  }

  if (!job) {
    return (
      <Card>
        <CardContent className="space-y-2">
          {detail.isError ? (
            <>
              <ImportRequestError error={detail.error} />
              <Button variant="outline" onClick={() => void detail.refetch()}>
                {t("common.retry")}
              </Button>
            </>
          ) : (
            <p role="status">{t("telemetryImport.jobs.loadingJob")}</p>
          )}
        </CardContent>
      </Card>
    )
  }

  const enabled =
    readiness?.enabled !== false &&
    (blockedReadiness === undefined || blockedReadiness !== (readiness ?? null))
  const runtimeReady =
    !readiness || readinessBlockers(readiness, job.source_type).length === 0
  const actionableDraft = job.state === "ready" || job.state === "draft"
  const retryable =
    (job.state === "failed" || job.state === "completed_with_errors") &&
    retryOutcomes.some((key) => (job.delivery_breakdown[key] ?? 0) > 0) &&
    !["source_credentials_erased", "source_credentials_unavailable"].includes(
      job.last_error_code
    )
  const preflight = job.preflight_result.checked_at
    ? (job.preflight_result as PreflightResult)
    : undefined
  const parsedActionError = parseTelemetryImportError(actionError)
  const showHistoryActionError =
    parsedActionError.blockers.some((key) => key.startsWith("history_")) &&
    !preflight?.blocking_errors.some((key) => key.startsWith("history_"))
  const actions: ImportJobAction[] = [
    ...(actionableDraft && enabled ? ["check" as const] : []),
    ...(job.state === "ready" &&
    preflight?.passed &&
    !needsCheck &&
    runtimeReady &&
    enabled
      ? ["start" as const]
      : []),
    ...(enabled && (job.state === "queued" || job.state === "running")
      ? ["pause" as const]
      : []),
    ...(enabled && runtimeReady && job.state === "paused"
      ? ["resume" as const]
      : []),
    ...(enabled && runtimeReady && retryable ? ["retry-failed" as const] : []),
  ]
  const canCancel =
    idleCancelStates.includes(job.state) ||
    (enabled && activeCancelStates.includes(job.state))
  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-heading text-base font-medium">
            {t("telemetryImport.jobs.detail")}
          </h2>
          <ImportJobBadge state={job.state} />
        </div>
        <CardDescription className="wrap-anywhere">
          {job.source_project_name || job.source_project_id} →{" "}
          {agentName(job.target_agent_uuid)}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid gap-3 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.jobs.window")}
            </dt>
            <dd>
              <ImportTime timestamp={job.window_from} /> –{" "}
              <ImportTime timestamp={job.window_to} />
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.jobs.progress")}
            </dt>
            <dd>
              <JobCounters job={job} />
            </dd>
          </div>
          <div>
            <dt className="text-muted-foreground">
              {t("telemetryImport.jobs.created")}
            </dt>
            <dd>
              <ImportTime timestamp={job.gmt_create} />
            </dd>
          </div>
          {job.finished_at && (
            <div>
              <dt className="text-muted-foreground">
                {t("telemetryImport.jobs.finished")}
              </dt>
              <dd>
                <ImportTime timestamp={job.finished_at} />
              </dd>
            </div>
          )}
        </dl>
        {job.last_error_code && (
          <ImportIssues kind="blocking" keys={[job.last_error_code]} />
        )}
        {preflight && (
          <PreflightSummary result={preflight} readiness={readiness} />
        )}
        {job.stages.length > 0 && (
          <details className="rounded-md border p-3 text-sm">
            <summary className="cursor-pointer font-medium">
              {t("telemetryImport.jobs.stages", { count: job.stages.length })}
            </summary>
            <ul className="mt-2 divide-y">
              {job.stages.map((stage) => (
                <li
                  key={stage.id}
                  className="flex flex-wrap justify-between gap-2 py-2"
                >
                  <span>
                    <ImportTime timestamp={stage.stage_from} /> –{" "}
                    <ImportTime timestamp={stage.stage_to} />
                  </span>
                  <span className="text-muted-foreground">
                    {t(`telemetryImport.stage.${stage.state}`)} ·{" "}
                    {t("telemetryImport.jobs.stageCounts", {
                      found: stage.discovered_count,
                      fetched: stage.fetched_count,
                      verified: stage.verified_count,
                      failed: stage.failed_count,
                    })}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        )}
        {!!actionError && <ImportRequestError error={actionError} />}
        {showHistoryActionError && (
          <HistoryOriginInfo history={readiness?.history_origin} />
        )}
        {!enabled && parsedActionError.key !== "telemetry_import_disabled" && (
          <ImportIssues kind="blocking" keys={["telemetry_import_disabled"]} />
        )}
        {detail.isError && (
          <p className="text-sm text-muted-foreground" role="status">
            {t("telemetryImport.jobs.refreshFailed")}
          </p>
        )}
        <div className="flex flex-wrap gap-2" aria-busy={!!operation}>
          {actions.map((action) => (
            <Button
              key={action}
              type="button"
              variant={action === "start" ? "default" : "outline"}
              disabled={!!operation}
              onClick={() => void perform(action)}
            >
              {t(
                operation === action
                  ? "telemetryImport.actions.working"
                  : action === "check" && !job.preflight_result.checked_at
                    ? "telemetryImport.actions.firstCheck"
                    : `telemetryImport.actions.${action}`
              )}
            </Button>
          ))}
          {canCancel && (
            <ConfirmJobAction
              action="cancel"
              disabled={!!operation}
              onConfirm={() => void perform("cancel")}
            />
          )}
          {closeStates.includes(job.state) && (
            <ConfirmJobAction
              action="close"
              disabled={!!operation}
              onConfirm={() => void perform("close")}
            />
          )}
          <Button
            type="button"
            variant="ghost"
            disabled={!!operation || detail.isFetching}
            onClick={() => void detail.refetch()}
          >
            <RefreshCw className="size-4" aria-hidden="true" />
            {t("telemetryImport.jobs.refresh")}
          </Button>
        </div>
        {renderResults?.(job)}
      </CardContent>
    </Card>
  )
}
