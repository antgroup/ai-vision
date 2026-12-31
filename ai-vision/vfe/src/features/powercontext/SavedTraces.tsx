import { useEffect, useState } from "react"
import { useInfiniteQuery } from "@tanstack/react-query"
import { ArrowUpRight, List } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { buildAgentScopedUrl } from "@/agents/lib/agentDashboardRoute"
import {
  computeTraceDetailTimeWindow,
  isValidTraceTimeRange,
  TRACE_DETAIL_PADDING_MS,
} from "@/agents/traces/sofaTraceTime"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { loadSavedTraces, type SavedTrace } from "./api"

const MAX_DATE_MS = 8_640_000_000_000_000
const MAX_AUTO_ADVANCES = 5

function originalTraceHref(
  record: SavedTrace,
  product: string,
  agent: string,
  space: string
) {
  const params = new URLSearchParams({ traceId: record.trace_id })
  const traceWindow = record.window
  if (
    traceWindow &&
    Number.isFinite(traceWindow.start_ms) &&
    Number.isFinite(traceWindow.end_ms) &&
    traceWindow.start_ms >= 0 &&
    traceWindow.end_ms >= traceWindow.start_ms &&
    traceWindow.end_ms <= MAX_DATE_MS - TRACE_DETAIL_PADDING_MS
  ) {
    const { from, to } = computeTraceDetailTimeWindow(
      traceWindow.start_ms,
      traceWindow.end_ms
    )
    if (isValidTraceTimeRange(from, to)) {
      params.set("trace_from", from)
      params.set("trace_to", to)
    }
  }
  return buildAgentScopedUrl("/trace", product, params.toString(), agent, space)
}

type Props = {
  space: string
  agent: string
  name: string
  product: string
  scope: string
  revision: number
}

export function SavedTraces(props: Props) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="ghost" size="sm">
          <List />
          {t("pcOutcome.viewSaved")}
        </Button>
      </DialogTrigger>
      {open && <SavedTraceList {...props} />}
    </Dialog>
  )
}

function SavedTraceList({
  space,
  agent,
  name,
  product,
  scope,
  revision,
}: Props) {
  const { t } = useTranslation()
  const [pageLimit, setPageLimit] = useState(1 + MAX_AUTO_ADVANCES)
  const query = useInfiniteQuery({
    queryKey: ["powercontext-saved-traces", space, agent, scope, revision],
    queryFn: ({ pageParam, signal }) =>
      loadSavedTraces(space, agent, revision, pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const pages = query.data?.pages ?? []
  const records = pages.flatMap((page) => page.items)
  const lastPage = pages.at(-1)
  // PowerContext paginates the whole Scope before AI Vision filters by Agent.
  // Keep each cursor in the query so a failed page can be retried in place.
  const autoCursor =
    query.isSuccess && lastPage?.items.length === 0 && pages.length < pageLimit
      ? lastPage.next_cursor
      : null
  const { fetchNextPage, fetchStatus } = query
  useEffect(() => {
    if (autoCursor && fetchStatus === "idle") {
      void fetchNextPage({ cancelRefetch: false })
    }
  }, [autoCursor, fetchNextPage, fetchStatus])

  const loadingMore = !!autoCursor || query.isFetchingNextPage
  return (
    <DialogContent size="detail">
      <DialogHeader>
        <DialogTitle>{t("pcOutcome.savedTitle", { agent: name })}</DialogTitle>
        <DialogDescription className="break-all">
          Scope ID · {scope}
        </DialogDescription>
      </DialogHeader>
      {query.isPending && <p role="status">{t("pcOutcome.loading")}</p>}
      {query.isError && (
        <div role="alert" className="space-y-2 text-sm">
          <p className="text-destructive">{query.error.message}</p>
          {!query.isFetchNextPageError && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => void query.refetch()}
            >
              {t("common.retry")}
            </Button>
          )}
        </div>
      )}
      {query.isSuccess && !loadingMore && records.length === 0 && (
        <p className="text-sm text-muted-foreground">
          {query.hasNextPage
            ? t("pcOutcome.noPageMatches", { pages: pages.length })
            : t("pcOutcome.noSaved")}
        </p>
      )}
      {records.length > 0 && (
        <ul className="min-w-0 divide-y rounded-xl border">
          {records.map((record) => (
            <li key={record.source_id} className="min-w-0 p-4">
              <details className="group text-sm">
                <summary className="cursor-pointer truncate font-medium group-open:[overflow-wrap:anywhere] group-open:whitespace-pre-wrap">
                  {record.objective}
                </summary>
                <dl className="mt-4 grid gap-1 text-sm [overflow-wrap:anywhere]">
                  <dt className="font-medium">{t("pcOutcome.reply")}</dt>
                  <dd className="whitespace-pre-wrap">{record.summary}</dd>
                  <dt className="mt-2 font-medium">{t("pcOutcome.status")}</dt>
                  <dd>
                    {t(
                      record.status === "failed"
                        ? "pcOutcome.failed"
                        : "pcOutcome.unknown"
                    )}
                  </dd>
                  <dt className="mt-2 font-medium">
                    {t("pcOutcome.observations")}
                  </dt>
                  <dd>
                    <ul className="list-disc space-y-1 pl-5">
                      {record.observations.map((line, i) => (
                        <li className="whitespace-pre-wrap" key={i}>
                          {line}
                        </li>
                      ))}
                    </ul>
                  </dd>
                </dl>
              </details>
              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                <code className="break-all text-muted-foreground">
                  Trace ID · {record.trace_id}
                </code>
                <Link
                  className="inline-flex items-center gap-1 underline"
                  to={originalTraceHref(record, product, agent, space)}
                >
                  {t("pcOutcome.originalTrace")}
                  <ArrowUpRight aria-hidden="true" className="size-3.5" />
                </Link>
              </div>
            </li>
          ))}
        </ul>
      )}
      {query.hasNextPage && (
        <Button
          variant="outline"
          disabled={loadingMore}
          onClick={() => {
            if (!query.isFetchNextPageError) {
              setPageLimit(pages.length + 1 + MAX_AUTO_ADVANCES)
            }
            void fetchNextPage({ cancelRefetch: false })
          }}
        >
          {loadingMore
            ? t("pcOutcome.searchingPage", { page: pages.length + 1 })
            : t(
                query.isFetchNextPageError ? "common.retry" : "common.loadMore"
              )}
        </Button>
      )}
    </DialogContent>
  )
}
