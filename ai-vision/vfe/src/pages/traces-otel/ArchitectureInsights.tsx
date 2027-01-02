import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { ChevronDown, Plug } from "lucide-react"
import { fetchNativeTraceDetail } from "@/components/traces-otel/api"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { TONE_TAG_CLASS } from "@/components/labs/shared/labsFormat"
import {
  Dialog,
  DialogHeader,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
  DropdownMenuItem,
} from "@/components/ui/dropdown-menu"
import {
  Select,
  SelectContent,
  SelectTrigger,
  SelectItem,
  SelectValue,
} from "@/components/ui/select"
import {
  Table,
  TableHeader,
  TableBody,
  TableHead,
  TableRow,
  TableCell,
} from "@/components/ui/table"
import {
  compareDependencies,
  projectDependencies,
  type InsightScope,
} from "./traceDependencies"

interface Props extends InsightScope {
  ids: string[]
  userUuid: string
  agentProduct: string
  from: string
  to: string
  open: boolean
  onClose: () => void
  onInspect: (id: string, span: string) => void
}

const letter = (index: number) => String.fromCharCode(65 + index)

function SideBadge({ side }: { side: string }) {
  return (
    <span className="inline-flex size-5 shrink-0 items-center justify-center rounded border border-[var(--color-border-labs)] bg-[var(--color-bg-labs-tag)] font-stats text-xs font-semibold text-[var(--color-labs)]">
      {side}
    </span>
  )
}

function ChangeTag({
  change,
  label,
}: {
  change: number | "newService" | "missingService"
  label: string
}) {
  const tone =
    change === "missingService"
      ? TONE_TAG_CLASS.error
      : change === "newService"
        ? "bg-[var(--color-bg-labs-tag)] text-[var(--color-labs)]"
        : typeof change === "number" && change > 0
          ? TONE_TAG_CLASS.warning
          : TONE_TAG_CLASS.success
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-[6px] px-1.5 text-xs leading-5 font-medium whitespace-nowrap",
        tone
      )}
    >
      {label}
    </span>
  )
}

function Sources({
  calls,
  label,
  inspect,
}: {
  calls: string[]
  label: string
  inspect: (id: string) => void
}) {
  if (!calls.length) return <span className="text-muted-foreground">0</span>
  if (calls.length === 1)
    return (
      <Button
        variant="outline"
        size="sm"
        aria-label={label}
        className="h-6 min-w-7 border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] px-2 font-stats text-xs font-medium text-[var(--color-labs)] hover:bg-[var(--color-bg-labs-tag)]"
        onClick={() => inspect(calls[0])}
      >
        1
      </Button>
    )
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          aria-label={label}
          className="h-6 gap-1 border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] px-2 font-stats text-xs font-medium text-[var(--color-labs)] hover:bg-[var(--color-bg-labs-tag)]"
        >
          {calls.length}
          <ChevronDown className="size-3" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        {calls.map((id) => (
          <DropdownMenuItem key={id} onSelect={() => inspect(id)}>
            <code className="font-mono text-xs">{id}</code>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

export function ArchitectureInsights({
  ids,
  open,
  onClose,
  onInspect,
  userUuid,
  spaceId,
  agentUuid,
  agentProduct,
  scene,
  from,
  to,
}: Props) {
  const { t } = useTranslation()
  const [baseline, setBaseline] = useState(ids[ids.length - 1])
  const scope = { spaceId, agentUuid, scene }
  const query = useQuery({
    queryKey: [
      "architecture-insights",
      userUuid,
      scope,
      agentProduct,
      ids,
      from,
      to,
    ],
    queryFn: async ({ signal }) => {
      // Keep a single query slot in use and discard the payload after each read.
      const sample = new Map<string, ReturnType<typeof projectDependencies>>()
      for (const id of ids) {
        signal.throwIfAborted()
        try {
          const response = await fetchNativeTraceDetail(spaceId, id, {
            agentUuid,
            agentProduct,
            from,
            to,
            signal,
          })
          sample.set(
            id,
            response.code === 0
              ? projectDependencies(scope, id, response.data)
              : null
          )
        } catch {
          signal.throwIfAborted()
          sample.set(id, null)
        }
      }
      return sample
    },
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
  })
  const sample = query.data
  const comparison = sample && compareDependencies(ids, baseline, sample)
  const count = comparison?.coverage ?? 0
  const columnMeta = (id: string) =>
    !sample?.get(id)
      ? t("architectureInsights.unavailable")
      : id === baseline
        ? t("architectureInsights.baseline")
        : id.slice(0, 8)
  return (
    <Dialog
      open={open}
      onOpenChange={(visible) => {
        if (!visible) onClose()
      }}
    >
      <DialogContent size="workspace" className="min-w-0">
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 md:pr-10">
          <DialogHeader className="max-md:pr-8">
            <DialogTitle>{t("architectureInsights.title")}</DialogTitle>
            <DialogDescription role="status">
              {query.isFetching
                ? t("common.loading")
                : t("architectureInsights.coverage", {
                    loaded: count,
                    total: ids.length,
                  })}
            </DialogDescription>
          </DialogHeader>
          {sample && comparison && !query.isFetching && (
            <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
              <span className="text-xs text-muted-foreground">
                {t("architectureInsights.baseline")}
              </span>
              <Select value={baseline} onValueChange={setBaseline}>
                <SelectTrigger
                  size="sm"
                  aria-label={t("architectureInsights.baseline")}
                  className="max-w-[220px] sm:max-w-[260px] [&>span]:truncate"
                >
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {ids.map((id, index) => (
                    <SelectItem value={id} key={id} disabled={!sample.get(id)}>
                      {letter(index)} · {id}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {count < ids.length && (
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
        </div>
        {sample && comparison && !query.isFetching && (
          <>
            {comparison.pause ? (
              <p
                role="alert"
                className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground"
              >
                {t(`architectureInsights.${comparison.pause}`)}
              </p>
            ) : !comparison.rows.length ? (
              <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
                {t("architectureInsights.empty")}
              </p>
            ) : (
              <div className="min-w-0 overflow-hidden rounded-xl border">
                <Table aria-label={t("architectureInsights.title")}>
                  <TableHeader className="bg-muted/40 max-md:sr-only">
                    <TableRow>
                      <TableHead>{t("architectureInsights.path")}</TableHead>
                      <TableHead className="text-right">
                        {t("architectureInsights.total")}
                      </TableHead>
                      {ids.map((id, index) => (
                        <TableHead
                          key={id}
                          title={id}
                          className={
                            id === baseline
                              ? "bg-[var(--color-bg-labs)]"
                              : undefined
                          }
                        >
                          <span className="inline-flex items-center gap-1.5">
                            <SideBadge side={letter(index)} />
                            <span className="font-mono text-xs font-normal text-muted-foreground">
                              {columnMeta(id)}
                            </span>
                          </span>
                        </TableHead>
                      ))}
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {comparison.rows.map((row) => (
                      <TableRow
                        key={row.key}
                        className="max-md:grid max-md:grid-cols-[minmax(0,1fr)_auto] max-md:pb-2"
                      >
                        <TableCell
                          className="break-words whitespace-normal md:max-w-64 md:min-w-36"
                          role="rowheader"
                        >
                          <span className="inline-flex items-center gap-2">
                            <Plug
                              className="size-3.5 shrink-0 text-[var(--color-labs)]"
                              aria-hidden="true"
                            />
                            <span className="min-w-0">
                              <span className="text-muted-foreground">
                                {row.server}.
                              </span>
                              <span className="font-medium">{row.tool}</span>
                            </span>
                          </span>
                        </TableCell>
                        <TableCell className="text-right font-stats font-semibold tabular-nums">
                          <span className="font-sans text-xs font-normal text-muted-foreground md:hidden">
                            {t("architectureInsights.total")}{" "}
                          </span>
                          <span>{row.total}</span>
                        </TableCell>
                        {row.cells.map((cell, index) => {
                          const id = ids[index]
                          const change = cell?.change
                          return (
                            <TableCell
                              key={id}
                              className={cn(
                                "max-md:col-span-2 max-md:flex max-md:min-h-9 max-md:flex-wrap max-md:items-center max-md:justify-between max-md:gap-1 max-md:py-1",
                                id === baseline && "bg-[var(--color-bg-labs)]/60"
                              )}
                            >
                              <span
                                className="inline-flex items-center gap-1.5 text-xs text-muted-foreground md:hidden"
                                title={id}
                              >
                                <SideBadge side={letter(index)} />
                                <span>{columnMeta(id)}</span>
                              </span>
                              {!cell ? (
                                <span className="text-muted-foreground">—</span>
                              ) : (
                                <div className="flex items-center gap-1.5 tabular-nums">
                                  <Sources
                                    calls={cell.calls}
                                    inspect={(span) => onInspect(id, span)}
                                    label={t("architectureInsights.source", {
                                      letter: letter(index),
                                      path: row.server + "." + row.tool,
                                      calls: cell.calls.length,
                                    })}
                                  />
                                  {!!change && (
                                    <ChangeTag
                                      change={change}
                                      label={
                                        typeof change === "number"
                                          ? (change > 0 ? "+" : "") + change
                                          : t(`architectureInsights.${change}`)
                                      }
                                    />
                                  )}
                                </div>
                              )}
                            </TableCell>
                          )
                        })}
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
