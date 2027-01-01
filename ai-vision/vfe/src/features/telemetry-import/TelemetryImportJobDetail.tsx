import { useEffect, useRef, useState, type ReactNode } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import {
  ArrowRight,
  CalendarDays,
  CheckCircle2,
  ChevronRight,
  CircleAlert,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  TriangleAlert,
} from "lucide-react"

import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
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
import { Card, CardContent } from "@/components/ui/card"
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import { importWarningKeys } from "./types"
import {
  importJobQueryKey,
  importJobsQueryKey,
  importReadinessQuery,
  parseTelemetryImportError,
  telemetryImportApi,
  verifiedTracesQueryKey,
} from "./api"
import {
  importJobProgress,
  importJobTransitioned,
  importRefreshInterval,
  liveImportStates,
  reconcileImportJob,
} from "./jobProgress"
import { HistoryOriginInfo } from "./DeploymentReadiness"
import { formatBytes, readinessBlockers } from "./readiness"
import { ImportIssues, ImportRequestError } from "./feedback"
import type {
  ImportJobAction,
  ImportJobDetail,
  ImportJobState,
  ImportJobSummary,
  JobList,
  ImportReadiness,
  ImportStage,
  PreflightResult,
  ResolveImportTarget,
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
const settledStageStates = new Set<ImportStage["state"]>([
  "completed",
  "failed",
  "skipped",
])
const retryOutcomes = [
  "source_failed",
  "delivery_uncertain",
  "rejected",
  "partially_rejected",
  "verify_mismatch",
]

export function ImportJobBadge({ state }: { state: ImportJobState }) {
  const { t } = useTranslation()
  const error = state === "failed"
  const warning = state === "paused" || state === "completed_with_errors"
  const completed = state === "completed" || state === "ready"
  return (
    <Badge
      variant={error ? "destructive" : "secondary"}
      className={
        warning
          ? "bg-[var(--color-bg-warning)] text-foreground"
          : completed
            ? "bg-[var(--color-bg-success)] text-foreground"
            : undefined
      }
    >
      <span
        aria-hidden="true"
        className={
          "size-1.5 shrink-0 rounded-full " +
          (warning
            ? "bg-[var(--color-warning)]"
            : completed
              ? "bg-[var(--color-success)]"
              : error || liveImportStates.has(state)
                ? "bg-current"
                : "bg-muted-foreground")
        }
      />
      {t(`telemetryImport.status.${state}`)}
    </Badge>
  )
}

export function JobCounters({
  job,
}: {
  job: ImportJobSummary | ImportJobDetail
}) {
  const { t, i18n } = useTranslation()
  const number = Intl.NumberFormat(i18n.language)
  const progress = importJobProgress(job)
  const count = (value?: number) =>
    value === undefined || value === null
      ? t("telemetryImport.results.unknown")
      : number.format(value)
  return (
    <span>
      {t("telemetryImport.jobs.counts", {
        found: count(progress.discovered),
        verified: count(progress.verified),
        unchanged: count(progress.already_present),
        failed: count(progress.failed),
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
  const notices = warnings.map((key) =>
    importWarningKeys.some((item) => item === key)
      ? t(`telemetryImport.issues.${key}`)
      : t("telemetryImport.requestFailed")
  )
  if (estimate) notices.push(t("telemetryImport.preflight.disk"))
  return (
    <section
      className="min-w-0 space-y-3"
      aria-label={t("telemetryImport.preflight.title")}
    >
      <div className="flex flex-wrap items-center gap-2">
        {result.passed ? (
          <CheckCircle2
            aria-hidden="true"
            className="size-4 text-[var(--color-success)]"
          />
        ) : (
          <CircleAlert aria-hidden="true" className="size-4 text-destructive" />
        )}
        <h3 className="font-medium">{t("telemetryImport.preflight.title")}</h3>
        <span
          className={
            result.passed ? "text-muted-foreground" : "text-destructive"
          }
        >
          {t(
            result.passed
              ? "telemetryImport.preflight.passed"
              : "telemetryImport.preflight.failed"
          )}
        </span>
        <span className="ms-auto text-xs text-muted-foreground">
          <ImportTime timestamp={result.checked_at} />
        </span>
      </div>
      <ImportIssues kind="blocking" keys={blocking_errors} />
      {blocking_errors.some((key) => key.startsWith("history_")) && (
        <HistoryOriginInfo history={readiness?.history_origin} />
      )}
      {estimate && (
        <dl
          aria-label={t("telemetryImport.preflight.sample")}
          title={t("telemetryImport.preflight.sample")}
          className="grid gap-2 rounded-xl bg-muted/60 px-4 py-3 sm:grid-cols-3 sm:gap-0 sm:divide-x"
        >
          {[
            [
              t("telemetryImport.preflight.estimatedTraces"),
              number.format(estimate.estimated_traces),
            ],
            [
              t("telemetryImport.preflight.estimatedDuration"),
              t("telemetryImport.results.seconds", {
                value: number.format(estimate.estimated_duration_seconds),
              }),
            ],
            [
              t("telemetryImport.preflight.estimatedBytes"),
              formatBytes(estimate.estimated_raw_bytes, i18n.language),
            ],
          ].map(([label, value]) => (
            <div
              key={label}
              className="flex min-w-0 items-center justify-between gap-1 sm:flex-col sm:items-start sm:px-5 sm:first:ps-0 sm:last:pe-0"
            >
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="font-medium tabular-nums sm:text-lg">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {!!notices.length && (
        <div
          className="flex gap-3 rounded-xl bg-[var(--color-bg-warning)] px-4 py-3 text-sm leading-5"
          role="status"
        >
          <TriangleAlert
            aria-hidden="true"
            className="mt-0.5 size-4 shrink-0 text-[var(--color-warning)]"
          />
          <ul className="space-y-1">
            {notices.map((notice, i) => (
              <li key={i}>{notice}</li>
            ))}
          </ul>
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
        <Button
          type="button"
          size="sm"
          variant="ghost"
          className="text-muted-foreground"
          disabled={disabled}
        >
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

// Longer delays overflow browser timers and can cause immediate retries.
const MAX_TIMER_DELAY = 2_147_483_647

function jobRetryAfterMs(error: Error) {
  const { status } = parseTelemetryImportError(error)
  if (status !== 429 && status !== 503) return 0
  const retryAfter = parseTraceErrorRetryAfter(error)
  return retryAfter ? Math.max(0, retryAfter.retryAt - Date.now()) : 0
}

function jobPollInterval(error: Error | null) {
  if (!error || error instanceof TypeError) return importRefreshInterval
  const { status } = parseTelemetryImportError(error)
  const transient =
    status === 408 || status === 429 || (status !== undefined && status >= 500)
  if (!transient) return false
  const delay = jobRetryAfterMs(error)
  return delay > MAX_TIMER_DELAY
    ? false
    : Math.max(importRefreshInterval, delay)
}

export function TelemetryImportJobDetail({
  spaceId,
  jobUuid,
  resolveTarget,
  initialError,
  onEditScope,
  renderResults,
}: {
  spaceId: string
  jobUuid: string
  resolveTarget: ResolveImportTarget
  initialError?: unknown
  onEditScope?: () => void
  renderResults?: (job: ImportJobDetail) => ReactNode
}) {
  const { t, i18n } = useTranslation()
  const queryClient = useQueryClient()
  const [operation, setOperation] = useState<ImportJobAction>()
  const [disabledByAction, setDisabledByAction] = useState(
    () =>
      parseTelemetryImportError(initialError).key ===
      "telemetry_import_disabled"
  )
  const [actionError, setActionError] = useState<unknown>(
    disabledByAction ? undefined : initialError
  )
  const [needsCheck, setNeedsCheck] = useState(false)
  const inFlight = useRef(false)
  const jobKey = importJobQueryKey(spaceId, jobUuid)
  const detail = useQuery({
    queryKey: jobKey,
    queryFn: ({ signal }) =>
      telemetryImportApi.getJob(spaceId, jobUuid, signal),
    staleTime: 1500,
    retry: (attempt, error) =>
      attempt < 2 && jobRetryAfterMs(error) <= MAX_TIMER_DELAY,
    // Keep the usual one- and two-second backoff unless the server asks for longer.
    retryDelay: (attempt, error) =>
      Math.max(1_000 * 2 ** attempt, jobRetryAfterMs(error)),
    refetchOnWindowFocus: false,
    refetchInterval: ({ state: { data, error } }) =>
      !operation && data && liveImportStates.has(data.state)
        ? jobPollInterval(error)
        : false,
  })
  const job = detail.data
  const actionableDraft = job?.state === "ready" || job?.state === "draft"
  const retryable =
    (job?.state === "failed" || job?.state === "completed_with_errors") &&
    retryOutcomes.some((key) => (job.delivery_breakdown[key] ?? 0) > 0) &&
    !["source_credentials_erased", "source_credentials_unavailable"].includes(
      job.last_error_code
    )
  const needsReadiness =
    actionableDraft ||
    retryable ||
    job?.state === "paused" ||
    job?.state === "queued" ||
    job?.state === "running" ||
    job?.state === "pausing"
  const environment = useQuery({
    ...importReadinessQuery(spaceId),
    enabled: needsReadiness,
    // The confirmation step shares the mounted wizard's completed check.
    refetchOnMount: !onEditScope,
    staleTime: 30_000,
  })
  const readiness =
    environment.isSuccess && environment.fetchStatus === "idle"
      ? environment.data
      : undefined

  useEffect(() => {
    if (disabledByAction) {
      // A later visit must recheck even if the cached success is still fresh.
      void queryClient.invalidateQueries({
        queryKey: importReadinessQuery(spaceId).queryKey,
        refetchType: "none",
      })
    }
  }, [disabledByAction, queryClient, spaceId])

  const lastDetail = useRef<ImportJobDetail>(undefined)
  useEffect(() => {
    if (!job) return
    const listKey = importJobsQueryKey(spaceId)
    let transitioned =
      lastDetail.current !== undefined &&
      importJobTransitioned(lastDetail.current, job)
    lastDetail.current = job

    queryClient.setQueriesData<JobList>({ queryKey: listKey }, (list) => {
      if (!list?.items.some((item) => item.uuid === jobUuid)) return list
      return {
        ...list,
        items: list.items.map((item) => {
          if (item.uuid !== jobUuid) return item
          const updated = reconcileImportJob(item, job)
          transitioned ||= importJobTransitioned(item, updated)
          return updated
        }),
      }
    })
    if (transitioned) {
      void queryClient.invalidateQueries({ queryKey: listKey })
    }
  }, [job, jobUuid, queryClient, spaceId])

  const refresh = () => {
    void detail.refetch()
    void queryClient.invalidateQueries({
      queryKey: importJobsQueryKey(spaceId),
      predicate: (query) => query.isActive() || query.state.data !== undefined,
      refetchType: "all",
    })
    void queryClient.invalidateQueries({
      queryKey: verifiedTracesQueryKey(spaceId, jobUuid),
    })
  }

  const perform = async (action: ImportJobAction) => {
    if (inFlight.current) return
    inFlight.current = true
    setOperation(action)
    setActionError(undefined)
    try {
      await queryClient.cancelQueries({ queryKey: jobKey, exact: true })
      const updated = await jobActions[action](spaceId, jobUuid)
      await queryClient.cancelQueries({ queryKey: jobKey, exact: true })
      queryClient.setQueryData(jobKey, updated)
      if (action === "check") setNeedsCheck(false)
      void queryClient.invalidateQueries({
        queryKey: importJobsQueryKey(spaceId),
      })
    } catch (error) {
      const parsed = parseTelemetryImportError(error)
      if (parsed.key === "telemetry_import_check_required") setNeedsCheck(true)
      if (parsed.key === "telemetry_import_disabled") setDisabledByAction(true)
      else setActionError(error)
      if (parsed.status === 409) refresh()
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

  const parsedActionError = parseTelemetryImportError(actionError)
  const enabled = readiness?.enabled === true && !disabledByAction
  const blockers = disabledByAction
    ? ["telemetry_import_disabled"]
    : readiness
      ? readinessBlockers(readiness, job.source_type)
      : []
  const runtimeReady = enabled && blockers.length === 0
  const preflight = job.preflight_result.checked_at
    ? (job.preflight_result as PreflightResult)
    : undefined
  const showHistoryActionError =
    parsedActionError.blockers.some((key) => key.startsWith("history_")) &&
    !preflight?.blocking_errors.some((key) => key.startsWith("history_"))
  const actions: ImportJobAction[] = [
    ...(actionableDraft && enabled ? ["check" as const] : []),
    ...(job.state === "ready" &&
    preflight?.passed &&
    !needsCheck &&
    runtimeReady
      ? ["start" as const]
      : []),
    ...(enabled && (job.state === "queued" || job.state === "running")
      ? ["pause" as const]
      : []),
    ...(runtimeReady && job.state === "paused" ? ["resume" as const] : []),
    ...(runtimeReady && retryable ? ["retry-failed" as const] : []),
  ]
  const canCancel =
    idleCancelStates.includes(job.state) ||
    (enabled && activeCancelStates.includes(job.state))
  const refreshButton = (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          className="text-muted-foreground"
          disabled={!!operation || detail.isFetching}
          aria-label={t("telemetryImport.jobs.refresh")}
          onClick={refresh}
        >
          <RefreshCw className="size-4" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent>{t("telemetryImport.jobs.refresh")}</TooltipContent>
    </Tooltip>
  )
  const controls = (
    <div
      aria-busy={!!operation}
      className={
        actionableDraft
          ? "flex flex-wrap items-center justify-end gap-2 border-t pt-4"
          : "ms-auto flex flex-wrap items-center justify-end gap-1.5"
      }
    >
      {actionableDraft && onEditScope && (
        <Button
          type="button"
          variant="outline"
          className="me-auto"
          disabled={!!operation}
          onClick={onEditScope}
        >
          {t("telemetryImport.flow.editScope")}
        </Button>
      )}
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
      {actions.map((action) => (
        <Button
          key={action}
          type="button"
          size={actionableDraft ? "default" : "sm"}
          variant={
            action === "pause" ||
            (action === "check" && actions.includes("start"))
              ? "outline"
              : "default"
          }
          disabled={!!operation}
          onClick={() => void perform(action)}
        >
          {action === "pause" && <Pause aria-hidden="true" />}
          {action === "resume" && <Play aria-hidden="true" />}
          {action === "retry-failed" && <RotateCcw aria-hidden="true" />}
          {t(
            operation === action
              ? "telemetryImport.actions.working"
              : action === "check" && !job.preflight_result.checked_at
                ? "telemetryImport.actions.firstCheck"
                : `telemetryImport.actions.${action}`
          )}
        </Button>
      ))}
      {!actionableDraft && refreshButton}
    </div>
  )
  const mismatches = job.counters.consecutive_verify_mismatches
  const target = resolveTarget(job.target_agent_uuid, job.target_agent_product)
  const project = job.source_project_name || job.source_project_id
  const start = new Date(job.window_from)
  const end = new Date(job.window_to)
  const zone = new Intl.DateTimeFormat(i18n.language, { timeZoneName: "short" })
  const zoneOf = (d: Date) =>
    zone.formatToParts(d).find((t) => t.type === "timeZoneName")?.value
  const sharedZone = zoneOf(start) === zoneOf(end) ? zoneOf(start) : undefined
  const windowLabel =
    new Intl.DateTimeFormat(i18n.language, {
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second:
        start.getSeconds() ||
        end.getSeconds() ||
        start.getMilliseconds() ||
        end.getMilliseconds()
          ? "2-digit"
          : undefined,
      fractionalSecondDigits:
        start.getMilliseconds() || end.getMilliseconds() ? 3 : undefined,
      timeZoneName: sharedZone ? undefined : "short",
    }).formatRange(start, end) + (sharedZone ? "  " + sharedZone : "")
  return (
    <Card className="min-w-0 gap-0 py-0">
      <CardContent className="min-w-0 space-y-4 p-4 sm:p-5">
        <header className="flex flex-wrap items-center justify-between gap-3">
          <div className="min-w-0 flex-[1_1_23rem] space-y-2">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h2 className="flex min-w-0 flex-wrap items-center gap-2 text-base font-medium">
                <img
                  src="/assets/agents/langfuse.svg"
                  alt="Langfuse"
                  className="size-5 shrink-0"
                />
                <span className="min-w-0 wrap-anywhere">{project}</span>
                <ArrowRight
                  className="size-4 shrink-0 text-muted-foreground"
                  aria-hidden="true"
                />
                <span className="sr-only">
                  {t("telemetryImport.target.agent")}
                </span>
                <span className="flex min-w-0 flex-wrap items-center gap-1.5">
                  <span className="min-w-0 wrap-anywhere">{target.name}</span>
                  {target.disabled && (
                    <Badge
                      variant="outline"
                      className="shrink-0 text-muted-foreground"
                    >
                      {t("telemetryImport.target.disabled")}
                    </Badge>
                  )}
                </span>
              </h2>
              <ImportJobBadge state={job.state} />
            </div>
            <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-muted-foreground tabular-nums">
              <CalendarDays className="size-3.5 shrink-0" aria-hidden="true" />
              <span className="sr-only">
                {t("telemetryImport.jobs.window")}
              </span>
              <span
                className="min-w-0 flex-1 wrap-anywhere"
                title={`${job.window_from} – ${job.window_to}`}
              >
                {windowLabel}
              </span>
            </div>
          </div>
          {actionableDraft ? refreshButton : controls}
        </header>
        {detail.isError && (
          <p className="text-sm text-muted-foreground" role="status">
            {t("telemetryImport.jobs.refreshFailed")}
          </p>
        )}
        {job.last_error_code === "verify_mismatch_circuit_breaker" &&
        job.state === "paused" ? (
          <p
            role="alert"
            className="flex items-start gap-2 rounded-xl bg-[var(--color-bg-warning)] px-4 py-3"
          >
            <TriangleAlert
              aria-hidden="true"
              className="mt-0.5 size-4 shrink-0 text-[var(--color-warning)]"
            />
            {mismatches
              ? t("telemetryImport.issues.consecutiveVerificationMismatches", {
                  value: mismatches.toLocaleString(i18n.language),
                })
              : t("telemetryImport.issues.verify_mismatch_circuit_breaker")}
          </p>
        ) : (
          job.last_error_code && (
            <ImportIssues kind="blocking" keys={[job.last_error_code]} />
          )
        )}
        {!!actionError && <ImportRequestError error={actionError} />}
        {showHistoryActionError && (
          <HistoryOriginInfo history={readiness?.history_origin} />
        )}
        {needsReadiness && !readiness && !environment.isError && (
          <p role="status" className="text-sm text-muted-foreground">
            {t("telemetryImport.readiness.loading")}
          </p>
        )}
        {needsReadiness && (environment.isError || blockers.length > 0) && (
          <div className="space-y-2">
            {environment.isError ? (
              <ImportRequestError error={environment.error} />
            ) : (
              <ImportIssues kind="blocking" keys={blockers} />
            )}
            <Button
              variant="outline"
              size="sm"
              disabled={environment.fetchStatus !== "idle"}
              onClick={async () => {
                const checked = await environment.refetch()
                if (checked.isSuccess && checked.fetchStatus === "idle")
                  setDisabledByAction(false)
              }}
            >
              {t("telemetryImport.readiness.refresh")}
            </Button>
          </div>
        )}
        {actionableDraft && preflight && (
          <div className="border-t pt-4">
            <PreflightSummary result={preflight} readiness={readiness} />
          </div>
        )}
        {actionableDraft && controls}
        {renderResults?.(job)}
        <details className="group/job border-t pt-3 text-sm">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 rounded-sm font-medium text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 group-open/job:rotate-90"
              aria-hidden="true"
            />
            {t("telemetryImport.jobs.information")}
          </summary>
          <div className="mt-4 space-y-4">
            <dl className="grid gap-3 text-sm sm:grid-cols-2">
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
              <div>
                <dt className="text-muted-foreground">
                  {t("telemetryImport.connect.host")}
                </dt>
                <dd className="wrap-anywhere">{job.source_host}</dd>
              </div>
              <div>
                <dt className="text-muted-foreground">
                  {t("telemetryImport.connect.project")}
                </dt>
                <dd className="wrap-anywhere">{job.source_project_id}</dd>
              </div>
            </dl>
            {!actionableDraft && preflight && (
              <PreflightSummary result={preflight} readiness={readiness} />
            )}
            {job.stages.length > 0 && (
              <section>
                <h3 className="font-medium">
                  {t("telemetryImport.jobs.stages", {
                    count: job.stages.length,
                  })}
                </h3>
                <ul className="mt-1 divide-y text-xs">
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
                          failed:
                            stage.failed_count > 0 ||
                            settledStageStates.has(stage.state)
                              ? stage.failed_count
                              : "—",
                        })}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        </details>
      </CardContent>
    </Card>
  )
}
