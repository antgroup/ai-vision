import {
  ArrowUpRight,
  Check,
  ChevronRight,
  CircleHelp,
  ScanSearch,
  X,
} from "lucide-react"
import { useTranslation } from "react-i18next"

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
import { cn } from "@/lib/utils"
import { sourceTraceUrl } from "./sourceTraceUrl"
import type { Report, Scope } from "./api"

function operationKey(operation?: string) {
  switch (operation) {
    case "execute_tool":
      return "insights.review.tool"
    case "invoke_agent":
      return "insights.review.agent"
    case "chat":
    case "generate_content":
    case "text_completion":
    case "realtime_inference":
      return "insights.review.model"
    case "retrieval":
      return "insights.review.retrieval"
    case "embedding":
    case "embeddings":
      return "insights.review.embedding"
    default:
      return "insights.runs.step"
  }
}

export function InvestigationPanel({
  report,
  scope,
}: {
  report: Report
  scope: Scope
}) {
  const { t } = useTranslation()
  const result = report.investigation
  if (!result?.verdict) return null
  const VerdictIcon = {
    supported: Check,
    contradicted: X,
    inconclusive: CircleHelp,
  }[result.verdict]
  const samples = new Map(report.traces.map((row) => [row.trace_id, row]))
  const label = (value: string) =>
    value === "__unmatched__" ? t("insights.other") : value
  return (
    <Sheet>
      <SheetTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="text-muted-foreground max-sm:px-1.5"
        >
          <ScanSearch />
          {t("insights.review.title")}
        </Button>
      </SheetTrigger>
      <SheetContent showCloseButton={false} className="!w-full !max-w-lg">
        <SheetHeader className="border-b p-4 sm:p-6">
          <div className="flex items-center justify-between gap-2">
            <SheetTitle>{t("insights.review.title")}</SheetTitle>
            <SheetClose asChild>
              <Button
                size="icon-sm"
                variant="ghost"
                aria-label={t("common.close")}
              >
                <X />
              </Button>
            </SheetClose>
          </div>
          <SheetDescription>
            {t(
              report.interval_minutes
                ? "insights.review.latest"
                : "insights.review.scope"
            )}
          </SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 space-y-6 overflow-y-auto px-4 pb-6 sm:px-6">
          <div className="space-y-3 leading-relaxed wrap-anywhere">
            <span
              className={cn(
                "inline-flex items-center gap-1 rounded-full bg-muted px-2 py-1 text-xs font-medium",
                result.verdict === "supported" && "bg-chart-2/10 text-chart-2",
                result.verdict === "contradicted" &&
                  "bg-destructive/10 text-destructive"
              )}
            >
              <VerdictIcon className="size-3" />
              {t("insights.review." + result.verdict)}
            </span>
            {result.category && (
              <h3 className="flex flex-wrap items-center gap-1 text-base font-semibold">
                {label(result.category)}
                {result.subcategory &&
                  result.subcategory !== result.category && (
                    <>
                      <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
                      {label(result.subcategory)}
                    </>
                  )}
              </h3>
            )}
            <p className="whitespace-pre-line">{result.finding}</p>
            {result.next_step && (
              <p className="text-muted-foreground">
                <span className="mr-2 font-medium text-foreground">
                  {t("insights.review.next")}
                </span>
                {result.next_step}
              </p>
            )}
          </div>
          <div className="min-w-0 border-t pt-5">
            <h3 className="mb-2 text-sm font-semibold">
              {t("insights.review.evidence")}
            </h3>
            <ul className="divide-y">
              {result.evidence.map(({ trace_id, span_id, operation }) => {
                const row = samples.get(trace_id)
                const id =
                  trace_id.length > 12 ? trace_id.slice(0, 8) + "…" : trace_id
                return (
                  <li key={trace_id + "/" + span_id}>
                    {row ? (
                      <a
                        href={sourceTraceUrl(scope, row, span_id)}
                        target="_blank"
                        rel="noopener noreferrer"
                        title={
                          "Trace ID · " +
                          trace_id +
                          (span_id ? " / Span ID · " + span_id : "")
                        }
                        className="group flex items-center justify-between gap-2 rounded-md py-3 text-sm hover:bg-muted/40"
                      >
                        <span className="grid min-w-0 gap-1 wrap-anywhere">
                          <span className="flex items-center gap-1.5 font-medium group-hover:underline">
                            <span
                              aria-hidden
                              className={cn(
                                "size-2 shrink-0 rounded-full bg-muted-foreground",
                                row.outcome === "success" && "bg-chart-2",
                                row.outcome === "problem" && "bg-chart-3"
                              )}
                            />
                            {t(
                              "insights.outcomes." + (row.outcome || "unknown")
                            )}{" "}
                            · {t(operationKey(operation))}
                          </span>
                          <span className="flex flex-wrap gap-x-2 font-mono text-xs text-muted-foreground">
                            <span>Trace {id}</span>
                            {span_id && <span>Span {span_id}</span>}
                          </span>
                        </span>
                        <ArrowUpRight className="size-3.5 shrink-0 text-muted-foreground" />
                      </a>
                    ) : (
                      <span className="text-xs text-muted-foreground">
                        {t("insights.review.unavailable")}
                      </span>
                    )}
                  </li>
                )
              })}
            </ul>
            {!result.evidence.length && (
              <p className="text-xs text-muted-foreground">
                {t("insights.review.unavailable")}
              </p>
            )}
          </div>
        </div>
      </SheetContent>
    </Sheet>
  )
}
