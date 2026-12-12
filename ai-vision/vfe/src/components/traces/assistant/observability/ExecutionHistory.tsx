import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Activity, MessagesSquare, RefreshCw, X } from "lucide-react"
import { useSpace } from "@/contexts/SpaceContext"
import { useUser } from "@/contexts/UserContext"
import { Button } from "@/components/ui/button"
import { getProject } from "./api"
import { Filters, TraceList } from "./TraceList"
import { TraceInspector } from "./TraceInspector"

export function ExecutionHistory({
  spaceId,
  initialTraceId,
}: {
  spaceId: string
  initialTraceId?: string
}) {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const { user } = useUser()
  const [selected, select] = useState(initialTraceId)
  const [filters, setFilters] = useState(() => new URLSearchParams())
  const sessionId = filters.get("session_id")
  const search = filters.toString()
  const projectKey = [
    "assistant-traces",
    spaceId,
    user?.user_uuid ?? "",
    JSON.stringify(currentSpace?.permissions),
  ]
  const query = useQuery({
    queryKey: [...projectKey, "list", search],
    queryFn: ({ signal }) => getProject(spaceId, search, signal),
    enabled: !selected,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  // Never retain a list after access has been revoked, even after a 404.
  const data = query.isError || query.isFetching ? undefined : query.data
  function change(key: string, value: string) {
    const next = new URLSearchParams(filters)
    next.delete("page")
    if (value) next.set(key, value)
    else next.delete(key)
    setFilters(next)
  }
  return (
    <div
      key={selected ?? "list"}
      className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
      data-testid="assistant-executions"
    >
      {selected ? (
        <TraceInspector
          spaceId={spaceId}
          projectKey={projectKey}
          traceId={selected}
          close={() => select(undefined)}
          session={(id) => {
            setFilters(new URLSearchParams({ session_id: id, days: "30" }))
            select(undefined)
          }}
        />
      ) : (
        <div className="@container/history mx-auto max-w-2xl space-y-3 p-4">
          <div className="flex flex-wrap items-center gap-2">
            <Activity className="size-4 text-chart-1" />
            <h3 className="text-sm font-semibold">
              {t("assistantTraces.title")}
            </h3>
            {data && (
              <span className="text-xs text-muted-foreground">
                {t(
                  data.space_wide
                    ? "assistantTraces.space"
                    : "assistantTraces.own"
                )}
              </span>
            )}
            <Button
              size="icon-xs"
              variant="ghost"
              className="ml-auto"
              aria-label={t("common.refresh")}
              title={t("common.refresh")}
              disabled={query.isFetching}
              onClick={() => void query.refetch()}
            >
              <RefreshCw
                className={query.isFetching ? "motion-safe:animate-spin" : ""}
              />
            </Button>
          </div>
          <p className="text-xs leading-relaxed text-muted-foreground">
            {t("assistantTraces.privacy")}
          </p>
          <Filters params={filters} change={change} />
          {sessionId && (
            <Button
              variant="secondary"
              size="xs"
              onClick={() => change("session_id", "")}
            >
              <MessagesSquare />
              {t("assistantTraces.session")}{" "}
              <code>{sessionId.slice(0, 8)}</code>
              <X />
            </Button>
          )}
          {(query.isPending || query.isFetching) && (
            <p role="status" className="text-sm">
              {t("common.loading")}
            </p>
          )}
          {data && (
            <TraceList
              project={data}
              onOpen={select}
              onPage={(page) => change("page", String(page))}
            />
          )}
          {(query.isError || data?.items.length === 0) && (
            <div
              role={query.isError ? "alert" : "status"}
              data-testid={query.isError ? undefined : "assistant-traces-empty"}
              className="space-y-3 py-6 text-center text-sm text-muted-foreground"
            >
              <p>
                {t(
                  query.isError
                    ? "assistantTraces.loadError"
                    : search
                      ? "assistantTraces.noMatch"
                      : "assistantTraces.empty"
                )}
              </p>
              {query.isError && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void query.refetch()}
                >
                  {t("common.retry")}
                </Button>
              )}
              {search && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setFilters(new URLSearchParams())}
                >
                  {t("assistantTraces.reset")}
                </Button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
