import { useEffect, useId, useRef, useState } from "react"
import { useQueries } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { ArrowUpRight, Network } from "lucide-react"

import { DialogContent } from "@/components/dialogs/DialogContent"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import { dependencyCalls, dependencyMatrix } from "./traceDependencyMatrix"

interface TraceWindow {
  from: string
  to: string
}

interface Props {
  traceIds: string[]
  userUuid: string
  spaceId: string
  agentUuid: string
  agentProduct: string
  window: TraceWindow
  viewingSource: boolean
  onSource: (traceId: string, spanId: string, window: TraceWindow) => void
}

export function TraceInsights(props: Props) {
  const { t } = useTranslation()
  const [bounds, setBounds] = useState<TraceWindow | null>(null)
  const enabled = props.traceIds.length >= 3 && props.traceIds.length <= 5
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        disabled={!enabled}
        title={enabled ? undefined : t("insights.selection")}
        onClick={() => setBounds(props.window)}
      >
        <Network aria-hidden="true" />
        {t("insights.title")}
      </Button>
      {enabled && bounds && (
        <Comparison {...props} window={bounds} close={() => setBounds(null)} />
      )}
    </>
  )
}

function Comparison({
  traceIds,
  userUuid,
  spaceId,
  agentUuid,
  agentProduct,
  window,
  viewingSource,
  onSource,
  close,
}: Props & { close: () => void }) {
  const { t } = useTranslation()
  const readId = useId()
  const [baseline, setBaseline] = useState(traceIds[traceIds.length - 1])
  const [source, setSource] = useState<{ key: string; id: string } | null>(null)
  const [expanded, setExpanded] = useState(false)
  const sourcePanel = useRef<HTMLDivElement>(null)
  useEffect(() => {
    sourcePanel.current?.scrollIntoView?.({ block: "nearest" })
  }, [source, viewingSource])
  const queries = useQueries({
    queries: traceIds.map((id) => ({
      queryKey: [
        "trace-insights",
        userUuid,
        spaceId,
        agentUuid,
        agentProduct,
        window,
        id,
        readId,
      ],
      queryFn: async ({ signal }: { signal: AbortSignal }) => {
        const response = await fetchNativeTraceDetail(spaceId, id, {
          agentUuid,
          agentProduct,
          ...window,
          sourceSystem: "signoz",
          signal,
        })
        if (response.code !== 0) throw new Error("Trace unavailable")
        return dependencyCalls(id, response.data)
      },
      networkMode: "offlineFirst" as const,
      retry: false,
      gcTime: 0,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
    })),
  })
  // 从原始 Span 返回后仍使用同一组读取结果和基线。
  if (viewingSource) return null
  const available = new Map<string, ReturnType<typeof dependencyCalls>>()
  queries.forEach((query, i) => {
    if (query.isSuccess) available.set(traceIds[i], query.data)
  })
  const matrix = dependencyMatrix(traceIds, available, baseline)
  const pending = queries.some((query) => query.isPending)
  const current = matrix.rows.find((row) => row.key === source?.key)
  const spans = current?.cells.find((cell) => cell.id === source?.id)?.spans
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close()
      }}
    >
      <DialogContent size="workspace">
        <DialogHeader className="pr-8">
          <DialogTitle>{t("insights.title")}</DialogTitle>
          <DialogDescription>{t("insights.description")}</DialogDescription>
        </DialogHeader>
        <div className="min-w-0 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-medium">{t("insights.baseline")}</h3>
            <span role="status" className="text-xs text-muted-foreground">
              {t("insights.coverage", {
                loaded: matrix.loaded,
                total: traceIds.length,
              })}
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            {traceIds.map((id, i) => (
              <div key={id} className="min-w-0 flex-1 basis-36">
                <Button
                  className="h-auto w-full flex-col items-start gap-1 py-2 text-left whitespace-normal"
                  variant={baseline === id ? "default" : "outline"}
                  disabled={!available.has(id)}
                  aria-pressed={baseline === id}
                  aria-label={t("insights.useBaseline", { id })}
                  onClick={() => setBaseline(id)}
                >
                  <span className="max-w-full font-mono text-xs break-all">
                    {id}
                  </span>
                  <span className="text-xs">
                    {queries[i].isPending
                      ? t("common.loading")
                      : queries[i].isError
                        ? t("insights.unavailable")
                        : baseline === id
                          ? t("insights.baseline")
                          : t("insights.choose")}
                  </span>
                </Button>
                {queries[i].isError && (
                  <Button
                    size="sm"
                    variant="link"
                    aria-label={t("insights.retry", { id })}
                    onClick={() => void queries[i].refetch()}
                  >
                    {t("common.retry")}
                  </Button>
                )}
              </div>
            ))}
          </div>
          {!matrix.comparing && (
            <p role="status" className="rounded-lg bg-muted p-3">
              {queries[traceIds.indexOf(baseline)].isError
                ? t("insights.replace")
                : pending
                  ? t("common.loading")
                  : t("insights.insufficient")}
            </p>
          )}
        </div>
        {matrix.rows.length ? (
          <div className="min-w-0 overflow-hidden rounded-lg border">
            <Table className="text-xs tabular-nums">
              <TableHeader className="hidden bg-muted/50 sm:table-header-group">
                <TableRow>
                  <TableHead>{t("insights.path")}</TableHead>
                  <TableHead>{t("insights.total")}</TableHead>
                  {traceIds.map((id) => (
                    <TableHead
                      key={id}
                      scope="col"
                      className="max-w-36 min-w-28 font-mono break-all whitespace-normal"
                    >
                      {id}
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {matrix.rows.map((row) => (
                  <TableRow
                    key={row.key}
                    className="grid grid-cols-2 gap-2 p-3 sm:table-row sm:p-0"
                  >
                    <TableCell className="max-w-52 min-w-0 p-1 font-mono break-all whitespace-normal sm:min-w-32 sm:p-3">
                      <span className="text-muted-foreground">
                        {row.service}
                      </span>{" "}
                      / <strong>{row.tool}</strong>
                    </TableCell>
                    <TableCell className="p-1 text-right text-base font-semibold sm:p-3 sm:text-left">
                      <span className="mr-2 text-xs font-normal text-muted-foreground sm:hidden">
                        {t("insights.total")}
                      </span>
                      {row.total}
                    </TableCell>
                    {row.cells.map(({ id, spans, change }) => (
                      <TableCell
                        key={id}
                        className={
                          id === baseline
                            ? "min-w-0 bg-muted/40 p-1 sm:p-3"
                            : "min-w-0 p-1 sm:p-3"
                        }
                      >
                        <div className="mb-1 font-mono break-all whitespace-normal sm:hidden">
                          {id}
                        </div>
                        {spans === null ? (
                          <span aria-label={t("insights.unavailable")}>—</span>
                        ) : (
                          <>
                            {spans.length ? (
                              <Button
                                variant={
                                  source?.id === id && source.key === row.key
                                    ? "default"
                                    : "outline"
                                }
                                size="sm"
                                aria-label={t("insights.inspect", {
                                  id,
                                  service: row.service,
                                  tool: row.tool,
                                  count: spans.length,
                                })}
                                aria-pressed={
                                  source?.id === id && source.key === row.key
                                }
                                onClick={() => {
                                  setSource({ key: row.key, id })
                                  setExpanded(false)
                                }}
                              >
                                {spans.length}
                              </Button>
                            ) : (
                              0
                            )}
                            {change && (
                              <div className="mt-1 font-medium whitespace-normal text-[var(--color-labs)]">
                                {t("insights." + change)}
                              </div>
                            )}
                          </>
                        )}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        ) : !pending && matrix.loaded > 0 ? (
          <p>{t("insights.empty")}</p>
        ) : null}
        {source && current && spans?.length ? (
          <div ref={sourcePanel} className="min-w-0 space-y-2">
            <h3 className="font-medium break-all">
              {t("insights.source", {
                id: source.id,
                service: current.service,
                tool: current.tool,
              })}
            </h3>
            <div className="flex flex-wrap gap-2">
              {spans.length > 5 && (
                <span className="self-center text-xs text-muted-foreground">
                  {expanded ? spans.length : 5}/{spans.length}
                </span>
              )}
              {spans.slice(0, expanded ? spans.length : 5).map((spanId) => (
                <Button
                  key={spanId}
                  size="sm"
                  variant="outline"
                  className="h-auto max-w-full py-2 font-mono text-xs break-all whitespace-normal"
                  onClick={() => onSource(source.id, spanId, window)}
                >
                  {spanId}
                  <ArrowUpRight aria-hidden="true" />
                </Button>
              ))}
              {spans.length > 5 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => setExpanded(!expanded)}
                >
                  {expanded
                    ? t("common.collapse")
                    : t("common.showAll", { count: spans.length - 5 })}
                </Button>
              )}
            </div>
          </div>
        ) : matrix.rows.length > 0 ? (
          <p className="text-xs text-muted-foreground">{t("insights.hint")}</p>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}
