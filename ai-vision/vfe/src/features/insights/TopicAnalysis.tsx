import { useEffect, useRef, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  ArrowLeft,
  ArrowUpRight,
  ChevronRight,
  CircleAlert,
  FileChartColumn,
  CircleCheck,
  LoaderCircle,
  MessagesSquare,
  Pause,
  Play,
  Plus,
  Radio,
  RefreshCw,
  Trash2,
} from "lucide-react"
import { useTranslation } from "react-i18next"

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
import { Button } from "@/components/ui/button"
import { ApiBusinessError } from "@/lib/api"
import { cn } from "@/lib/utils"
import { AnalysisDialog } from "./AnalysisDialog"
import { Breakdown } from "./Breakdown"
import { InvestigationPanel } from "./InvestigationPanel"
import { RunHistory } from "./RunHistory"
import { groupTopics } from "./metrics"
import { MODEL_BATCH_SIZE, reportPeriod } from "./period"
import {
  changeInsight,
  getInsight,
  listInsights,
  type Action,
  type Config,
  type Insight,
  type Report,
  type Scope,
} from "./api"

function busy(job: Insight) {
  return job.state === "queued" || job.state === "running"
}

function Status({ job }: { job: Insight }) {
  const { t } = useTranslation()
  return (
    <span
      className={cn(
        "inline-flex w-fit shrink-0 items-center gap-1.5 rounded-full bg-muted px-2 py-0.5 text-xs font-medium",
        job.state === "failed" && "bg-destructive/10 text-destructive",
        job.state === "active" && "bg-chart-2/10"
      )}
    >
      {busy(job) ? (
        <LoaderCircle className="size-3 animate-spin" />
      ) : (
        <span
          className={cn(
            "size-1.5 rounded-full bg-current",
            job.state === "active" && "bg-chart-2",
            job.state === "complete" && "bg-chart-1"
          )}
        />
      )}
      {t("insights.state." + job.state)}
    </span>
  )
}

function LoadError({
  error,
  retry,
  action = false,
}: {
  error: Error
  retry: () => void
  action?: boolean
}) {
  const { t } = useTranslation()
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center justify-center gap-2 py-12 text-sm"
    >
      {t(
        error instanceof ApiBusinessError && error.statusCode === 403
          ? "insights.denied"
          : action
            ? "insights.actionFailed"
            : "insights.loadFailed"
      )}
      <Button size="sm" variant="outline" onClick={retry}>
        {t("common.retry")}
      </Button>
    </div>
  )
}

const REPORT_PAGE_SIZE = 20

function Reports({
  scope,
  page,
  changePage,
  open,
  create,
}: {
  scope: Scope
  page: number
  changePage: (page: number) => void
  open: (id: string) => void
  create: (config: Partial<Config>) => void
}) {
  const { t, i18n } = useTranslation()
  const list = useQuery({
    queryKey: ["insights", scope, page],
    queryFn: ({ signal }) => listInsights(scope, page, signal),
    gcTime: 0,
    retry: false,
    refetchInterval: (q) => (q.state.data?.items.some(busy) ? 3000 : 30000),
  })
  // Deleting a report (here or in another tab) can remove the current page.
  const lastPage = list.isSuccess
    ? Math.max(1, Math.ceil(list.data.total / REPORT_PAGE_SIZE))
    : page
  useEffect(() => {
    if (page > lastPage) changePage(lastPage)
  }, [page, lastPage, changePage])
  const examples = [
    { key: "failure", icon: CircleAlert, direction: "negative" },
    { key: "practice", icon: CircleCheck, direction: "positive" },
    { key: "usage", icon: MessagesSquare, direction: "usage" },
  ] as const
  return (
    <>
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">
            {t("nav.topicAnalysis")}
          </h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {t("insights.intro")}
          </p>
        </div>
        <Button
          disabled={!list.data || list.isError}
          onClick={() => create({})}
        >
          <Plus />
          {t("insights.create")}
        </Button>
      </header>
      {list.isPending || page > lastPage ? (
        <p role="status" className="py-10 text-center text-muted-foreground">
          {t("common.loading")}
        </p>
      ) : list.isError ? (
        <LoadError error={list.error} retry={() => void list.refetch()} />
      ) : (
        <>
          {list.data.total === 0 ? (
            <section className="mx-auto max-w-2xl pt-[10vh]">
              <h2 className="mb-5 text-center text-xl font-medium tracking-tight">
                {t("insights.start")}
              </h2>
              <div className="grid gap-2">
                {examples.map(({ key, icon: Icon, direction }, index) => (
                  <button
                    type="button"
                    key={key}
                    onClick={() =>
                      create({ direction, question: t("insights." + key) })
                    }
                    className="group flex cursor-pointer items-center gap-4 rounded-xl border bg-card px-5 py-4 text-left text-sm transition-colors hover:border-foreground/25 hover:bg-muted/40"
                  >
                    <Icon
                      className={cn(
                        "size-5 shrink-0",
                        ["text-chart-3", "text-chart-2", "text-chart-1"][index]
                      )}
                    />
                    <span>
                      <span className="mb-0.5 block font-medium">
                        {t("insights.directions." + direction)}
                      </span>
                      <span className="text-muted-foreground">
                        {t("insights." + key)}
                      </span>
                    </span>
                    <ArrowUpRight className="ml-auto size-4 shrink-0 text-muted-foreground group-hover:text-foreground" />
                  </button>
                ))}
              </div>
            </section>
          ) : (
            <div className="mt-8 divide-y border-y">
              {list.data.items.map((job) => (
                <button
                  type="button"
                  key={job.uuid}
                  className="flex w-full min-w-0 cursor-pointer items-center gap-4 px-2 py-5 text-left transition-colors hover:bg-muted/40"
                  onClick={() => open(job.uuid)}
                >
                  <div className="hidden rounded-xl bg-muted p-3 sm:block">
                    {job.interval_minutes ? (
                      <Radio className="size-5" />
                    ) : (
                      <FileChartColumn className="size-5" />
                    )}
                  </div>
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="line-clamp-2 font-medium wrap-anywhere">
                        {job.question}
                      </span>
                      <Status job={job} />
                    </div>
                    {job.summary && (
                      <span className="line-clamp-1 text-sm wrap-anywhere text-muted-foreground">
                        {job.summary}
                      </span>
                    )}
                    <div className="flex flex-wrap gap-x-4 text-xs text-muted-foreground">
                      <span>{t("insights.directions." + job.direction)}</span>
                      <span>
                        {t(
                          job.interval_minutes
                            ? "insights.continuous"
                            : "insights.batch"
                        )}
                      </span>
                      {job.time_zone && (
                        <span>{reportPeriod(job, i18n.language)}</span>
                      )}
                      {job.investigate && job.direction !== "usage" && (
                        <span>{t("insights.review.title")}</span>
                      )}
                      <span>
                        {t("insights.analyzed")} ·{" "}
                        {job.analyzed.toLocaleString(i18n.language)}
                      </span>
                      <time>
                        {new Date(job.gmt_create).toLocaleString(i18n.language)}
                      </time>
                    </div>
                  </div>
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
                </button>
              ))}
            </div>
          )}
          {lastPage > 1 && (
            <div className="mt-5 flex items-center justify-end gap-3 text-sm">
              <Button
                variant="outline"
                size="sm"
                disabled={page === 1}
                onClick={() => changePage(page - 1)}
              >
                {t("common.prev")}
              </Button>
              {t("common.page", { page })}
              <Button
                variant="outline"
                size="sm"
                disabled={page >= lastPage}
                onClick={() => changePage(page + 1)}
              >
                {t("common.next")}
              </Button>
            </div>
          )}
        </>
      )}
    </>
  )
}

function DeleteAction({
  disabled,
  remove,
}: {
  disabled: boolean
  remove: () => void
}) {
  const { t } = useTranslation()
  return (
    <AlertDialog>
      <AlertDialogTrigger asChild>
        <Button
          disabled={disabled}
          size="icon-sm"
          variant="ghost"
          aria-label={t("common.delete")}
        >
          <Trash2 />
        </Button>
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("insights.deleteTitle")}</AlertDialogTitle>
          <AlertDialogDescription>
            {t("insights.deleteBody")}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
          <AlertDialogAction variant="destructive" onClick={remove}>
            {t("common.delete")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

function Summary({ text }: { text: string }) {
  const { t } = useTranslation()
  const ref = useRef<HTMLParagraphElement>(null)
  const [expanded, setExpanded] = useState(false)
  const [clipped, setClipped] = useState(false)
  useEffect(() => {
    if (expanded) return
    const node = ref.current!
    const observer = new ResizeObserver(() =>
      setClipped(node.scrollHeight > node.clientHeight + 1)
    )
    observer.observe(node)
    return () => observer.disconnect()
  }, [expanded, text])
  return (
    <div className="min-w-0">
      <p
        ref={ref}
        className={cn(
          "text-sm leading-6 wrap-anywhere whitespace-pre-line",
          !expanded && "line-clamp-3 sm:line-clamp-2"
        )}
      >
        {text}
      </p>
      {(clipped || expanded) && (
        <button
          type="button"
          className="cursor-pointer text-xs font-medium text-muted-foreground hover:text-foreground"
          aria-expanded={expanded}
          onClick={() => setExpanded(!expanded)}
        >
          {t(expanded ? "common.collapse" : "common.showMore")}
        </button>
      )}
    </div>
  )
}

function SampleOverview({ job }: { job: Report }) {
  const { t, i18n } = useTranslation()
  const target =
    job.direction === "usage"
      ? null
      : job.direction === "negative"
        ? "problem"
        : "success"
  const samples = target
    ? job.traces.filter((row) => row.outcome === target)
    : job.traces
  const leading = groupTopics(job.categories, samples)[0]
  const type = t(target ? "insights.outcomes." + target : "insights.allSamples")
  return (
    <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
      <h2 className="text-xs font-medium text-muted-foreground max-sm:sr-only">
        {t("insights.overview", { size: job.traces.length })}
      </h2>
      <p className="text-sm leading-6 wrap-anywhere">
        {leading
          ? t("insights.largest", {
              type,
              size: samples.length,
              topic: leading.description ? leading.name : t("insights.other"),
              hits: leading.rows.length,
              share: (leading.rows.length / samples.length).toLocaleString(
                i18n.language,
                { style: "percent", maximumFractionDigits: 1 }
              ),
            })
          : t("insights.noTarget", { type })}
      </p>
    </div>
  )
}

function Detail({
  scope,
  id,
  back,
  create,
}: {
  scope: Scope
  id: string
  back: () => void
  create: (config: Partial<Config>) => void
}) {
  const { t, i18n } = useTranslation()
  const client = useQueryClient()
  const queryKey = ["insight", scope, id]
  const detail = useQuery({
    queryKey,
    queryFn: ({ signal }) => getInsight(scope, id, signal),
    gcTime: 0,
    retry: false,
    refetchInterval: (q) =>
      q.state.data && busy(q.state.data)
        ? 2500
        : q.state.data?.state === "active"
          ? 30000
          : false,
  })
  const mutate = useMutation({
    mutationFn: (action: Action) => changeInsight(scope, id, action),
    retry: false,
    onSuccess: async (job) => {
      if (!job) {
        back()
        return
      }
      await client.invalidateQueries({ queryKey })
    },
    onError: () => void detail.refetch(),
  })
  const job = detail.data
  const fixedWindow = job && reportPeriod(job, i18n.language)
  const pending = mutate.isPending
  const date = (v: number | string) =>
    new Date(v).toLocaleString(i18n.language, {
      dateStyle: "medium",
      timeStyle: "short",
    })
  const backButton = (
    <Button
      size="sm"
      variant="ghost"
      className="-ml-2 text-muted-foreground max-sm:size-8 max-sm:px-0 sm:-ml-3"
      title={t("insights.back")}
      onClick={back}
    >
      <ArrowLeft />
      <span className="max-sm:sr-only">{t("insights.back")}</span>
    </Button>
  )
  if (
    !job ||
    (detail.error instanceof ApiBusinessError &&
      [403, 404].includes(detail.error.statusCode ?? 0))
  )
    return (
      <>
        {backButton}
        {detail.error ? (
          <LoadError error={detail.error} retry={() => void detail.refetch()} />
        ) : (
          <p role="status">{t("common.loading")}</p>
        )}
      </>
    )
  return (
    <>
      <div className="mb-2 flex flex-wrap items-center justify-between gap-x-1 gap-y-1 sm:mb-3">
        {backButton}
        <div className="flex flex-wrap items-center gap-1">
          {job.investigate && job.direction !== "usage" && (
            <InvestigationPanel report={job} scope={scope} />
          )}
          {job.record_execution === true && (
            <RunHistory scope={scope} job={job} />
          )}
          {job.state === "active" && (
            <Button
              variant="outline"
              size="sm"
              className="max-sm:size-8 max-sm:px-0"
              title={t("insights.update")}
              disabled={pending}
              onClick={() => mutate.mutate("update")}
            >
              <RefreshCw />
              <span className="max-sm:sr-only">{t("insights.update")}</span>
            </Button>
          )}
          {job.interval_minutes && (job.state === "active" || busy(job)) && (
            <Button
              variant="outline"
              size="sm"
              className="max-sm:size-8 max-sm:px-0"
              title={t("insights.pause")}
              disabled={pending}
              onClick={() => mutate.mutate("pause")}
            >
              <Pause />
              <span className="max-sm:sr-only">{t("insights.pause")}</span>
            </Button>
          )}
          {job.state === "paused" && (
            <Button
              size="sm"
              className="max-sm:size-8 max-sm:px-0"
              title={t("insights.resume")}
              disabled={pending}
              onClick={() => mutate.mutate("resume")}
            >
              <Play />
              <span className="max-sm:sr-only">{t("insights.resume")}</span>
            </Button>
          )}
          {job.state === "failed" && (
            <Button
              size="sm"
              className="max-sm:size-8 max-sm:px-0"
              title={t("common.retry")}
              disabled={pending}
              onClick={() => mutate.mutate("retry")}
            >
              <RefreshCw />
              <span className="max-sm:sr-only">{t("common.retry")}</span>
            </Button>
          )}
          {!busy(job) && (
            <Button
              size="sm"
              variant="outline"
              className="max-sm:size-8 max-sm:px-0"
              title={t("insights.rerun")}
              disabled={pending}
              onClick={() => create({ ...job, interval_minutes: null })}
            >
              <Plus />
              <span className="max-sm:sr-only">{t("insights.rerun")}</span>
            </Button>
          )}
          <DeleteAction
            disabled={pending}
            remove={() => mutate.mutate("delete")}
          />
        </div>
      </div>
      <header className="space-y-2">
        <h1 className="text-lg leading-snug font-semibold tracking-tight text-balance wrap-anywhere sm:text-[1.375rem]">
          {job.question}
        </h1>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">
            {t("insights.directions." + job.direction)}
          </span>
          <span aria-hidden>·</span>
          {job.interval_minutes ? (
            <>
              <Radio className="size-4" />
              {t("insights.continuous")} ·{" "}
              {t("insights.every" + job.interval_minutes)}
            </>
          ) : (
            <>
              <FileChartColumn className="size-4" />
              {t("insights.batch")}
            </>
          )}
          <Status job={job} />
          <span className="h-3 w-px bg-border" aria-hidden />
          <span>
            {job.interval_minutes && t("insights.initialWindow") + " · "}
            {fixedWindow ?? t("insights.days", { count: job.days })}
          </span>
          <span>{t("insights.sampleRule", { limit: job.sample_size })}</span>
          {job.errors_only && <span>{t("insights.errorsOnly")}</span>}
          {!fixedWindow && job.through_ms && (
            <span>{t("insights.through", { date: date(job.through_ms) })}</span>
          )}
          {job.due_at && (
            <span>{t("insights.due", { date: date(job.due_at) })}</span>
          )}
          {job.through_ms && (
            <dl className="flex flex-wrap gap-x-4 gap-y-1 tabular-nums lg:ml-auto">
              {(["matched", "sampled", "analyzed"] as const).map((key) => (
                <div key={key} className="flex gap-1">
                  <dt>{t("insights." + key)}</dt>
                  <dd className="font-medium text-foreground">
                    {job[key].toLocaleString(i18n.language)}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      </header>
      {(mutate.isError || detail.isError) && (
        <LoadError
          action={mutate.isError}
          error={mutate.error ?? detail.error!}
          retry={() => {
            mutate.reset()
            void detail.refetch()
          }}
        />
      )}
      {job.error === "source_deleted" && (
        <p role="status" className="my-5 rounded-lg bg-muted p-4 text-sm">
          {t("insights.sourceDeleted")}
        </p>
      )}
      {job.state === "failed" && (
        <p
          role="alert"
          className="my-5 rounded-lg bg-destructive/10 p-4 text-sm text-destructive"
        >
          {t("insights.failures." + job.error, {
            defaultValue: t("insights.failures.analysis_failed"),
          })}
        </p>
      )}
      {busy(job) && (
        <p
          className="my-5 flex items-center gap-2 rounded-lg bg-muted p-4 text-sm"
          role="status"
        >
          <LoaderCircle className="size-4 animate-spin" />
          {t("insights.busy")}
        </p>
      )}
      {job.through_ms && (
        <>
          <div className="my-2 space-y-1.5 text-xs text-muted-foreground sm:my-4">
            {job.matched > job.sampled && (
              <p>
                {t("insights.unsampled", { size: job.matched - job.sampled })}
              </p>
            )}
            {job.sampled > job.analyzed && (
              <p>
                {t("insights.skipped", { size: job.sampled - job.analyzed })}
              </p>
            )}
          </div>
          {job.traces.length > 0 &&
            (job.summary || job.analyzed > MODEL_BATCH_SIZE) && (
              <div className="mb-2 rounded-lg bg-muted/45 px-3 py-2 sm:mb-4 sm:px-4 sm:py-2.5">
                {job.summary ? (
                  <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
                    <h2 className="flex flex-wrap items-center gap-2 text-xs font-medium text-muted-foreground">
                      {t(
                        job.interval_minutes
                          ? "insights.summary"
                          : "insights.firstSummary"
                      )}
                      {job.summary_at && (
                        <time className="font-normal">
                          {date(job.summary_at)}
                        </time>
                      )}
                    </h2>
                    <Summary text={job.summary} />
                  </div>
                ) : (
                  <SampleOverview job={job} />
                )}
              </div>
            )}
          {job.traces.length ? (
            <>
              <Breakdown report={job} scope={scope} />
              {job.investigate &&
                job.direction !== "usage" &&
                !job.investigation?.verdict && (
                  <p className="mt-5 text-xs text-muted-foreground">
                    {t("insights.review.empty")}
                  </p>
                )}
            </>
          ) : (
            <div className="space-y-1 py-10 text-center text-sm">
              <p>{t("insights.noData")}</p>
              <p className="text-muted-foreground">
                {t("insights.emptyDetail")}
              </p>
            </div>
          )}
        </>
      )}
    </>
  )
}

export function TopicAnalysis({ scope }: { scope: Scope }) {
  const [id, setId] = useState("")
  const [page, setPage] = useState(1)
  const [draft, setDraft] = useState<Partial<Config> | null>(null)
  return (
    <div className="mx-auto w-full max-w-[90rem] min-w-0 px-4 py-5 sm:px-7">
      {id ? (
        <Detail
          key={id}
          scope={scope}
          id={id}
          back={() => setId("")}
          create={setDraft}
        />
      ) : (
        <Reports
          scope={scope}
          page={page}
          changePage={setPage}
          open={setId}
          create={setDraft}
        />
      )}
      {draft && (
        <AnalysisDialog
          scope={scope}
          initial={draft}
          close={() => setDraft(null)}
          created={(uuid) => {
            setDraft(null)
            setPage(1)
            setId(uuid)
          }}
        />
      )}
    </div>
  )
}
