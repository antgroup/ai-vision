import { useTranslation } from "react-i18next"
import { ChevronLeft, ChevronRight } from "lucide-react"
import { Button } from "@/components/ui/button"
import { formatMs } from "@/components/labs/shared/labsFormat"
import { formatNanoTimestamp } from "@/components/traces-otel/format"
import { resolveDisplayKind, type AssistantProject } from "./api"
import { DisplayedOutcome } from "./TraceInspector"

const outcomes = ["answered", "insufficient", "failed", "stopped"] as const
const modelVerdicts = ["answered", "insufficient", "failed"] as const

export function Filters({
  params,
  change,
}: {
  params: URLSearchParams
  change: (key: string, value: string) => void
}) {
  const { t } = useTranslation()
  const filters = [
    [
      "days",
      t("assistantTraces.range"),
      ["1", "7", "30"].map((n) => [n, t("assistantTraces.days." + n)]),
    ],
    [
      "mode",
      t("assistantTraces.allModes"),
      ["local", "model", "period"].map((k) => [
        k,
        t("assistantTraces.mode." + k),
      ]),
    ],
    [
      "state",
      t("traceAssistant.journal.all"),
      outcomes.map((k) => [k, t("traceAssistant.journal." + k)]),
    ],
    [
      "verdict",
      t("assistantTraces.allVerdicts"),
      modelVerdicts.map((k) => [k, t("assistantTraces.verdict." + k)]),
    ],
  ] as const
  return (
    <div className="grid grid-cols-2 gap-2 @min-[34rem]/history:grid-cols-4">
      {filters.map(([key, title, options]) => (
        <select
          key={key}
          className="h-8 min-w-0 rounded-md border border-input bg-background px-2 text-xs focus-visible:ring-2 focus-visible:ring-ring"
          aria-label={title}
          data-testid={`assistant-trace-${key}`}
          value={params.get(key) || (key === "days" ? "7" : "")}
          onChange={(e) => change(key, e.target.value)}
        >
          {key !== "days" && <option value="">{title}</option>}
          {options.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      ))}
    </div>
  )
}

const PAGE_SIZE = 25

export function TraceList({
  project,
  onOpen,
  onPage,
}: {
  project: AssistantProject
  onOpen: (traceId: string) => void
  onPage: (page: number) => void
}) {
  const { t, i18n } = useTranslation()
  const { items, page, total, summary, verdicts } = project
  const countItems: string[] = []
  if (total > 0) {
    countItems.push(
      t("assistantTraces.counts.answered", { count: summary.answered }),
      t("assistantTraces.counts.insufficient", { count: summary.insufficient })
    )
    if (summary.failed > 0)
      countItems.push(
        t("assistantTraces.counts.failed", { count: summary.failed })
      )
    if (summary.stopped > 0)
      countItems.push(
        t("assistantTraces.counts.stopped", { count: summary.stopped })
      )
    if (
      verdicts &&
      verdicts.answered + verdicts.insufficient + verdicts.failed > 0
    ) {
      countItems.push(
        t("assistantTraces.counts.modelInsufficient", {
          count: verdicts.insufficient,
        })
      )
      if (verdicts.verified_with_negative_verdict > 0)
        countItems.push(
          t("assistantTraces.counts.verifiedWithNegativeVerdict", {
            count: verdicts.verified_with_negative_verdict,
          })
        )
      if (verdicts.withheld > 0)
        countItems.push(
          t("assistantTraces.counts.withheld", { count: verdicts.withheld })
        )
      if (verdicts.unavailable > 0)
        countItems.push(
          t("assistantTraces.counts.unavailable", {
            count: verdicts.unavailable,
          })
        )
    }
  }
  return (
    <div className="@container/list min-w-0 overflow-hidden rounded-lg border">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/40 px-4 py-2 text-xs text-muted-foreground">
        <span>{t("assistantTraces.latest")}</span>
        <span>{t("common.total", { count: total })}</span>
      </div>
      {countItems.length > 0 && (
        <div
          data-testid="assistant-trace-counts"
          className="flex flex-wrap gap-x-3 gap-y-1 border-b bg-muted/20 px-4 py-2 text-xs text-muted-foreground tabular-nums"
        >
          {countItems.map((item) => (
            <span key={item}>{item}</span>
          ))}
        </div>
      )}
      <div className="divide-y">
        {items.map((trace) => {
          const displayKind = resolveDisplayKind(trace)
          const showVerdictCue =
            Boolean(trace.server_state) &&
            ((trace.verified_answer && trace.server_state === "insufficient") ||
              displayKind === "verified_withheld" ||
              displayKind === "verified_unavailable" ||
              displayKind === "unverified_conflict" ||
              trace.server_state !== trace.state)
          const secondaryCue = showVerdictCue
            ? t("assistantTraces.modelVerdictCue", {
                verdict: t("assistantTraces.verdict." + trace.server_state),
              })
            : displayKind === "browser_unconfirmed"
              ? t("assistantTraces.displayCue.browser_unconfirmed")
              : null
          return (
            <button
              type="button"
              data-testid="assistant-trace-row"
              data-trace-id={trace.trace_id}
              data-mode={trace.mode}
              data-display-result={displayKind}
              data-model-verdict={trace.server_state ?? ""}
              key={trace.trace_id}
              onClick={() => onOpen(trace.trace_id)}
              className="grid w-full grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 px-4 py-3 text-left text-sm hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset @min-[34rem]/list:grid-cols-[minmax(0,3fr)_minmax(0,2fr)_minmax(0,2fr)_auto]"
            >
              <span className="flex flex-col gap-1">
                <span className="font-medium">
                  {t("assistantTraces.topic." + trace.topic)}
                </span>
                <time
                  className="text-xs text-muted-foreground"
                  dateTime={trace.created_at}
                >
                  {formatNanoTimestamp(trace.created_at, i18n.language)}
                </time>
              </span>
              <span className="row-start-2 flex flex-wrap items-center gap-1 text-xs text-muted-foreground @min-[34rem]/list:row-start-auto @min-[34rem]/list:flex-col @min-[34rem]/list:items-start">
                {t("assistantTraces.mode." + trace.mode)}
                <span className="hidden @min-[34rem]/list:inline">
                  {t("traceAssistant.scope." + trace.scope)}
                </span>
              </span>
              <span className="flex flex-col items-end gap-1 @min-[34rem]/list:items-start">
                <DisplayedOutcome trace={trace} />
                {secondaryCue && (
                  <span className="text-right text-xs text-muted-foreground @min-[34rem]/list:text-left">
                    {secondaryCue}
                  </span>
                )}
                <span className="text-xs text-muted-foreground">
                  {t("assistantTraces.turn", { turn: trace.turn })}
                </span>
              </span>
              <span className="flex items-center justify-end gap-2 text-xs tabular-nums @min-[34rem]/list:min-w-24">
                {formatMs(trace.elapsed_ms)}
                <ChevronRight className="size-3.5 text-muted-foreground" />
              </span>
            </button>
          )
        })}
      </div>
      {(page > 1 || total > PAGE_SIZE) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t p-3 text-xs">
          <Button
            variant="outline"
            size="sm"
            disabled={page <= 1}
            onClick={() => onPage(page - 1)}
          >
            <ChevronLeft />
            {t("common.prev")}
          </Button>
          {t("common.page", { page })}
          <Button
            variant="outline"
            size="sm"
            disabled={page * PAGE_SIZE >= total}
            onClick={() => onPage(page + 1)}
          >
            {t("common.next")}
            <ChevronRight />
          </Button>
        </div>
      )}
    </div>
  )
}
