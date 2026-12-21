import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ArrowUpRight, CircleAlert, Workflow } from "lucide-react"
import { formatDurationMs } from "@/components/traces-otel/format"
import { ModelBadge } from "@/components/traces-otel/shared/TraceBadge"
import { AnswerChart } from "./visualization"
import { localAnswerChart } from "./visualization/chartRecommendation"
import {
  localTopic,
  matchingRefs,
  type CallFilters,
  type Scope,
} from "./analysis"
import type { EvidenceRow } from "./evidence"
import type { AnswerTurn } from "./answers"
import { InsightResults } from "./InsightResults"
import { ExecutionLink } from "./ExecutionLink"
import { CallFilterBar } from "./CallFilters"

export function TraceAnswer({
  answer,
  rows,
  scope,
  onInspect,
  onFilter,
}: {
  answer: AnswerTurn
  rows: EvidenceRow[]
  scope: Scope
  onInspect: (id: string) => void
  onFilter?: (filters: CallFilters) => void
}) {
  const { t } = useTranslation()
  const { topic, selection } = answer
  const ranked = topic === "tokens" || topic === "latency"
  // Keep expansion local so history and model context retain the original citations.
  const [expanded, setExpanded] = useState<{
    answer: AnswerTurn
    refs: number[]
    visualization: AnswerTurn["visualization"]
  }>()
  const { refs, visualization } =
    expanded?.answer === answer ? expanded : answer
  const referenceMetric =
    selection?.filters.order ??
    ((topic ?? localTopic(answer.question, scope)) === "tokens" ||
    answer.analysis?.metric === "tokens"
      ? "tokens"
      : "durationMs")
  const firstStart =
    topic === "sequence" ? (rows[refs[0] - 1]?.startMs ?? null) : null
  return (
    <div className="space-y-3 text-sm [overflow-wrap:anywhere]">
      <p className="ml-auto w-fit max-w-[90%] rounded-2xl rounded-br-sm bg-muted px-3.5 py-2 whitespace-pre-wrap">
        {answer.question}
      </p>
      <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
        <Workflow aria-hidden="true" className="size-4 shrink-0 text-chart-1" />
        {answer.model ? <ModelBadge model={answer.model} /> : "AVA"}
        {!!answer.attached && (
          <span>
            {t("traceAssistant.attached", { count: answer.attached })}
          </span>
        )}
      </div>
      {selection && (
        <CallFilterBar
          rows={rows}
          filters={selection.filters}
          onChange={onFilter}
        />
      )}
      {answer.supported === false && (
        <p className="font-medium">{t("traceAssistant.insufficient")}</p>
      )}
      <p className="leading-relaxed whitespace-pre-wrap">{answer.text}</p>
      <InsightResults answer={answer} total={rows.length} />
      {scope !== "spans" &&
        (topic === "errors" ||
          topic === "overview" ||
          topic === "compare" ||
          topic === "recovery") &&
        rows.some((r) => r.status !== "unknown") && (
          <p className="text-xs text-muted-foreground">
            {t("traceAssistant.rootStatus")}
          </p>
        )}
      {answer.sampled && answer.sampled < rows.length && (
        <p className="text-xs text-muted-foreground">
          {t("traceAssistant.sample", {
            shown: answer.sampled,
            total: rows.length,
          })}
        </p>
      )}
      <AnswerChart visualization={visualization} rows={rows} />
      {refs.length > 0 && (
        <div className="space-y-1">
          <p className="text-xs font-medium text-muted-foreground">
            {selection
              ? t("traceAssistant.filters.shown", {
                  shown: refs.length,
                  total: selection.total,
                })
              : t(ranked ? "traceAssistant.ranked" : "traceAssistant.sources", {
                  shown: refs.length,
                })}
          </p>
          {refs.map((ref) => {
            const row = rows[ref - 1]
            if (!row) return null
            const value = row[referenceMetric]
            const label = row.name || row.id
            const offset =
              firstStart !== null && row.startMs !== null
                ? row.startMs - firstStart
                : null
            return (
              <button
                type="button"
                data-testid="trace-evidence"
                key={ref}
                onClick={() => onInspect(row.id)}
                title={label + " · " + row.id}
                className="group flex w-full min-w-0 items-center gap-2 rounded-md px-1.5 py-2 text-left hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
              >
                <span className="text-xs text-muted-foreground tabular-nums">
                  [{ref}]
                </span>
                {offset !== null && (
                  <span className="w-14 shrink-0 text-xs text-muted-foreground tabular-nums">
                    {offset === 0 ? "+0ms" : "+" + formatDurationMs(offset)}
                  </span>
                )}
                <span className="min-w-0 flex-1">
                  <span className="flex min-w-0 items-center gap-1.5">
                    {row.status === "error" && (
                      <CircleAlert
                        className="size-3.5 shrink-0 text-destructive"
                        aria-label={t("traceAssistant.failed")}
                      />
                    )}
                    <span className="truncate">{label}</span>
                  </span>
                  {row.model && row.model !== label && (
                    <ModelBadge model={row.model} />
                  )}
                  {(row.skill || row.media?.length || selection) && (
                    <span className="block text-xs text-muted-foreground">
                      {[
                        row.skill,
                        ...(row.media ?? []).map((type) =>
                          t("traceAssistant.kinds." + type)
                        ),
                        selection && t("traceAssistant.status." + row.status),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </span>
                  )}
                </span>
                <span className="shrink-0 text-xs tabular-nums">
                  {referenceMetric === "tokens"
                    ? value === null
                      ? "—"
                      : t("traceLabels.tokenCountValue", { count: value })
                    : formatDurationMs(value)}
                </span>
                <ArrowUpRight
                  aria-hidden="true"
                  className="size-3.5 shrink-0 text-muted-foreground group-hover:text-foreground"
                />
              </button>
            )
          })}
          {selection && refs.length < selection.total && (
            <button
              type="button"
              className="min-h-8 rounded-md px-2 text-xs font-medium text-primary hover:bg-muted focus-visible:outline-2 focus-visible:outline-ring"
              onClick={() => {
                const more = matchingRefs(
                  rows,
                  selection.filters,
                  refs.length + 5
                )
                setExpanded({
                  answer,
                  refs: more,
                  visualization: localAnswerChart(answer, rows, more),
                })
              }}
            >
              {t("traceAssistant.filters.more", {
                n: Math.min(5, selection.total - refs.length),
              })}
            </button>
          )}
          {ranked && scope === "spans" && (
            <p className="text-xs text-muted-foreground">
              {t("traceAssistant.nested")}
            </p>
          )}
        </div>
      )}
      {answer.receipt && <ExecutionLink receipt={answer.receipt} />}
    </div>
  )
}
