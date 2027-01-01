import { lazy, Suspense, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { ArrowLeft, ChevronRight, History, RefreshCw, X } from "lucide-react"
import { useTranslation } from "react-i18next"

import {
  formatDurationMs,
  nanoDurationMs,
} from "@/components/traces-otel/format"
import { Button } from "@/components/ui/button"
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import { isSpaceAccessDenied } from "@/lib/api"
import { cn } from "@/lib/utils"
import {
  listAnalysisRuns,
  type AnalysisRun,
  type Insight,
  type Scope,
} from "./api"

const RunTrace = lazy(() => import("./RunTrace"))
type Props = { scope: Scope; job: Insight }

function Summary({ run }: { run: AnalysisRun }) {
  const { t, i18n } = useTranslation()
  const calls = run.trace.spans
    .filter((span) => span.name === "insight.model")
    .map((span) =>
      span.attributes?.["insight.state"] === "interrupted"
        ? null
        : nanoDurationMs(span.start_time_unix_nano, span.end_time_unix_nano)
    )
  const duration =
    calls.length && calls.every((ms) => ms !== null)
      ? calls.reduce((sum, ms) => sum + ms, 0)
      : null
  return (
    <span className="flex min-w-0 flex-1 flex-col gap-2 text-sm">
      <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <time className="font-medium tabular-nums" dateTime={run.started_at}>
          {new Date(run.started_at).toLocaleString(i18n.language)}
        </time>
        <span
          className={cn(
            "rounded-full bg-muted px-2 py-0.5 text-xs font-medium",
            run.state === "succeeded" && "bg-chart-2/10 text-chart-2",
            run.state === "running" && "bg-chart-1/10 text-chart-1",
            run.state === "failed" && "bg-destructive/10 text-destructive"
          )}
        >
          {t("insights.runs.state." + run.state)}
        </span>
        {run.finished_at && (
          <span className="text-xs text-muted-foreground tabular-nums">
            {t("insights.duration")}{" "}
            {formatDurationMs(nanoDurationMs(run.started_at, run.finished_at))}
          </span>
        )}
        {calls.length > 1 && (
          <span className="text-xs text-muted-foreground tabular-nums">
            {t("insights.runs.callCount", { size: calls.length })}
          </span>
        )}
        {duration !== null && (
          <span className="text-xs text-muted-foreground tabular-nums">
            {t(
              calls.length > 1
                ? "insights.runs.totalTime"
                : "insights.runs.modelTime"
            )}{" "}
            {formatDurationMs(duration)}
          </span>
        )}
      </span>
      <span className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground tabular-nums">
        {(["matched", "sampled", "analyzed"] as const).map((key) => (
          <span key={key}>
            {t("insights." + key)} {run[key].toLocaleString(i18n.language)}
          </span>
        ))}
      </span>
      {run.error && (
        <span className="text-xs text-destructive">
          {t("insights.failures." + run.error, {
            defaultValue: t("insights.failures.analysis_failed"),
          })}
        </span>
      )}
    </span>
  )
}

function HistoryPanel({ scope, job }: Props) {
  const { t } = useTranslation()
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<string>()
  const query = useQuery({
    // A report can finish between two polls while history is still empty.
    queryKey: [
      "insight-runs",
      scope,
      job.uuid,
      page,
      job.state,
      job.through_ms,
    ],
    queryFn: ({ signal }) => listAnalysisRuns(scope, job.uuid, page, signal),
    gcTime: 0,
    retry: false,
    refetchInterval: (q) => {
      if (q.state.error) return false
      if (
        q.state.data?.items.some((v) => v.state === "running") ||
        (page === 1 && (job.state === "queued" || job.state === "running"))
      )
        return 2500
      return job.state === "active" ? 30000 : false
    },
  })
  // Resolve the selection against the latest authorized page, never a saved snapshot.
  const data = query.isSuccess ? query.data : undefined
  const run = data?.items.find((entry) => entry.trace_id === selected)
  const loading = (
    <p role="status" className="py-12 text-center">
      {t("common.loading")}
    </p>
  )
  return (
    <>
      <SheetHeader className="gap-2 border-b p-4 sm:px-6">
        <div className="flex items-center gap-2">
          {run && (
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={t("insights.runs.back")}
              onClick={() => setSelected(undefined)}
            >
              <ArrowLeft />
            </Button>
          )}
          <SheetTitle className="mr-auto">
            {t("insights.runs.title")}
          </SheetTitle>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t("common.refresh")}
            disabled={query.isFetching}
            onClick={() => void query.refetch()}
          >
            <RefreshCw className={query.isFetching ? "animate-spin" : ""} />
          </Button>
          <SheetClose asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={t("common.close")}
            >
              <X />
            </Button>
          </SheetClose>
        </div>
        <SheetDescription>{t("insights.runs.description")}</SheetDescription>
      </SheetHeader>
      <div
        className="min-h-0 flex-1 overflow-y-auto px-4 sm:px-6"
        key={run?.trace_id ?? page}
      >
        {query.isError ? (
          <div role="alert" className="flex flex-col items-center gap-3 py-12">
            {t(
              isSpaceAccessDenied(query.error)
                ? "insights.denied"
                : "insights.runs.loadFailed"
            )}
            <Button
              variant="outline"
              size="sm"
              onClick={() => void query.refetch()}
            >
              {t("common.retry")}
            </Button>
          </div>
        ) : !data ? (
          loading
        ) : run ? (
          <div className="space-y-4 py-5">
            <Summary run={run} />
            <Suspense fallback={loading}>
              <RunTrace run={run} timeZone={job.time_zone || undefined} />
            </Suspense>
          </div>
        ) : !data.items.length ? (
          <p role="status" className="py-12 text-center text-muted-foreground">
            {t("insights.runs.empty")}
          </p>
        ) : (
          <ol className="divide-y">
            {data.items.map((entry) => (
              <li key={entry.trace_id}>
                <button
                  type="button"
                  className="flex w-full cursor-pointer items-center gap-2 px-1 py-4 text-left hover:bg-muted/50 focus-visible:ring-inset"
                  onClick={() => setSelected(entry.trace_id)}
                >
                  <Summary run={entry} />
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
                </button>
              </li>
            ))}
          </ol>
        )}
      </div>
      {data && !run && (page > 1 || data.total > 10) && (
        <div className="flex items-center justify-end gap-3 border-t p-4">
          <Button
            variant="outline"
            size="sm"
            disabled={page === 1}
            onClick={() => setPage(page - 1)}
          >
            {t("common.prev")}
          </Button>
          {t("common.page", { page })}
          <Button
            variant="outline"
            size="sm"
            disabled={page * 10 >= data.total}
            onClick={() => setPage(page + 1)}
          >
            {t("common.next")}
          </Button>
        </div>
      )}
    </>
  )
}

export function RunHistory(props: Props) {
  const { t } = useTranslation()
  return (
    <Sheet>
      <SheetTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground max-sm:size-8 max-sm:px-0"
          title={t("insights.runs.title")}
        >
          <History />
          <span className="max-sm:sr-only">{t("insights.runs.title")}</span>
        </Button>
      </SheetTrigger>
      <SheetContent showCloseButton={false} className="!w-full !max-w-3xl">
        <HistoryPanel {...props} />
      </SheetContent>
    </Sheet>
  )
}
