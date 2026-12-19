import { useInfiniteQuery } from "@tanstack/react-query"
import { ArrowUpRight, ChevronRight } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { buildAgentScopedUrl } from "@/agents/lib/agentDashboardRoute"
import { Button } from "@/components/ui/button"
import { OutcomeDetails } from "./OutcomeDetails"
import { loadSavedTraces } from "./api"

type Props = {
  space: string
  agent: string
  name: string
  product: string
  scope: string
  revision: number
}

export function SavedTraces({
  space,
  agent,
  name,
  product,
  scope,
  revision,
}: Props) {
  const { t } = useTranslation()
  const query = useInfiniteQuery({
    queryKey: ["powercontext-saved-traces", space, agent, scope, revision],
    queryFn: ({ pageParam, signal }) =>
      loadSavedTraces(space, agent, revision, pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
  })
  const records = query.data?.pages.flatMap((page) => page.items) ?? []
  return (
    <section
      aria-label={t("pcOutcome.savedTitle", { agent: name })}
      className="min-w-0 space-y-3 text-sm"
    >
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
      {query.isSuccess && records.length === 0 && (
        <p className="text-sm text-muted-foreground">
          {t(
            query.hasNextPage ? "pcOutcome.noPageMatches" : "pcOutcome.noSaved"
          )}
        </p>
      )}
      {records.length > 0 && (
        <ul className="min-w-0 divide-y">
          {records.map((record) => (
            <li
              key={record.source_id}
              className="relative min-w-0 py-3 first:pt-0 last:pb-0"
            >
              <details className="group/record">
                <summary className="flex min-w-0 cursor-pointer list-none items-start gap-2 rounded-sm font-medium hover:underline">
                  <ChevronRight
                    aria-hidden
                    className="mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform group-open/record:rotate-90"
                  />
                  <span className="line-clamp-2 [overflow-wrap:anywhere] group-open/record:line-clamp-none group-open/record:whitespace-pre-wrap">
                    {record.objective}
                  </span>
                </summary>
                <div className="mt-3 ml-6">
                  <OutcomeDetails outcome={record} />
                </div>
              </details>
              <div className="mt-2 ml-6 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
                <code className="break-all text-muted-foreground">
                  Trace ID · {record.trace_id}
                </code>
                <Link
                  className="inline-flex items-center gap-1 font-medium hover:underline"
                  to={buildAgentScopedUrl(
                    "/trace",
                    product,
                    new URLSearchParams({
                      traceId: record.trace_id,
                    }).toString(),
                    agent,
                    space
                  )}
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
          disabled={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          {t(
            query.isFetchingNextPage ? "pcOutcome.loading" : "common.loadMore"
          )}
        </Button>
      )}
    </section>
  )
}
