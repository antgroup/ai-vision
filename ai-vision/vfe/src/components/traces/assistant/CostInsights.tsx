import { useTranslation } from "react-i18next"
import { CostSummary } from "@/features/model-pricing/CostSummary"
import { usePricingCurrency } from "@/features/model-pricing/PricingCurrency"
import { CostGuidance } from "./CostGuidance"
import { AggregateChat, type AggregateControls } from "./AggregateChat"
import {
  useAggregateSession,
  type AggregateRequest,
} from "./useAggregateSession"
import { answerCost } from "./costQuestions"
import { AssistantPlot } from "./AssistantPlot"
import { WindowChart } from "./WindowChart"
import { AggregateStatus } from "./AggregateStatus"
import {
  analyzeCosts,
  type CostSource,
  type CostAnalysis,
} from "./costAnalysis"

type Props = AggregateControls &
  AggregateRequest<CostAnalysis> & {
    source: CostSource
    spaceId: string
    simulated?: boolean
  }

function Results({
  source,
  spaceId,
  simulated,
  result,
  refresh,
}: Pick<Props, "source" | "spaceId" | "simulated"> & {
  result: CostAnalysis
  refresh: () => void
}) {
  const { t, i18n } = useTranslation()
  const pricing = usePricingCurrency()
  const { periods, delta, ranked, range } = result
  const names = range
    ? [t("traceAssistant.period.previous"), t("traceAssistant.period.current")]
    : [t("traceAssistant.cost." + source.kind)]
  const formatted = delta && pricing.format(delta.amount)
  const periodAmounts = periods.map((p) => pricing.format(p.total))
  const reasons = Object.fromEntries(
    periods
      .flatMap((p) => Object.entries(p.coverage.unknownReasons))
      .filter(([, v]) => v > 0)
  )
  const date = new Intl.DateTimeFormat(i18n.language, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  })
  const coverage = (known: number, total: number) =>
    t("traceAssistant.cost.known", { known, total })
  const additive = periods.every((p) => p.coverage.additive)
  const empty = periods.every((p) => !p.coverage.billableCalls)
  // Never chart a subtotal as a total. When coverage is partial, let the
  // user compare missing calls instead of ranking spend.
  const byModel = ranked.map(({ price, label, calls, known }, i) => {
    const total = price?.total
    const money = pricing.format(total ?? null)
    return {
      label: label ?? t("traceAssistant.window.unknownModel"),
      tick: String(i + 1),
      value: result.unpriced
        ? calls - known
        : total !== null &&
            total !== undefined &&
            price?.coverage.currency === "USD"
          ? Number(total)
          : NaN,
      display: result.unpriced
        ? t("traceAssistant.insights.calls", { n: calls - known })
        : money.currency + " " + money.amount,
    }
  })
  const chartModels =
    byModel.length >= 2 &&
    byModel.every((row) => Number.isFinite(row.value)) &&
    periods.at(-1)?.coverage.additive
  if (empty)
    return (
      <div data-testid="cost-result">
        <AggregateStatus scope="cost" state="empty" />
      </div>
    )
  return (
    <div
      data-testid="cost-result"
      className="space-y-3 text-xs leading-relaxed [overflow-wrap:anywhere]"
    >
      <h3 className="text-sm font-semibold">
        {t("traceAssistant.cost." + source.kind)}
      </h3>
      {periods.map(({ coverage: c, total, percent }, i) => {
        const boundary = range && range.from + (range.to - range.from) / 2
        return (
          <div
            key={i}
            className="space-y-1.5 rounded-xl border bg-muted/15 px-4 py-3"
          >
            {range && boundary !== undefined && (
              <p className="text-muted-foreground">
                <span className="font-medium text-foreground">{names[i]}</span>
                {" · "}
                {date.format(i ? boundary : range.from)} –{" "}
                {date.format(i ? range.to : boundary)}
              </p>
            )}
            {!c.billableCalls ? (
              <p>{t("traceAssistant.cost.empty")}</p>
            ) : (
              <>
                <CostSummary
                  total={total}
                  coverage={c}
                  simulated={simulated}
                  prominent={!range}
                />
                {!range && percent !== null ? (
                  <div className="space-y-2 pt-2 text-muted-foreground">
                    <p className="flex items-baseline justify-between gap-2">
                      <span>{coverage(c.knownCostCalls, c.billableCalls)}</span>
                      <span className="font-medium text-foreground tabular-nums">
                        {percent.toLocaleString(i18n.language, {
                          maximumFractionDigits: 2,
                        })}
                        %
                      </span>
                    </p>
                    <div
                      aria-hidden="true"
                      className="h-1 overflow-hidden rounded-full bg-muted"
                    >
                      <div
                        className="h-full rounded-full bg-chart-1"
                        style={{ width: percent + "%" }}
                      />
                    </div>
                  </div>
                ) : (
                  (!c.additive ||
                    !c.knownCostCalls ||
                    c.knownCostCalls === c.billableCalls) && (
                    <p className="text-muted-foreground">
                      {coverage(c.knownCostCalls, c.billableCalls)}
                    </p>
                  )
                )}
              </>
            )}
          </div>
        )
      })}
      {!additive ? (
        <p>{t("traceAssistant.cost.overlap")}</p>
      ) : delta && formatted ? (
        <p className="font-medium">
          {t("traceAssistant.cost.delta", {
            value: formatted.currency + " " + delta.sign + formatted.amount,
          })}
        </p>
      ) : (
        range && (
          <p className="text-muted-foreground">
            {t("traceAssistant.cost.limited")}
          </p>
        )
      )}
      {range && delta ? (
        <WindowChart
          title={t("traceAssistant.cost.amounts")}
          rows={periods.map((p, i) => ({
            label: names[i],
            // Approximate numbers control SVG width only. The labels and
            // differences retain the original decimal precision.
            value: Number(p.total),
          }))}
          formatValue={(_, label) => {
            const shown = periodAmounts[names.indexOf(label)]
            return shown.currency + " " + shown.amount
          }}
        />
      ) : (
        range && (
          <WindowChart
            title={t("traceAssistant.cost.coverage")}
            rows={periods.map((p, i) => ({
              label: names[i],
              value: p.percent,
            }))}
            formatValue={(v) =>
              v.toLocaleString(i18n.language, {
                maximumFractionDigits: 2,
              }) + "%"
            }
          />
        )
      )}
      {ranked.length > 0 && (
        <div data-testid="cost-models" className="space-y-1">
          {chartModels ? (
            <AssistantPlot
              kind="column"
              title={t(
                result.unpriced
                  ? "traceAssistant.cost.gaps"
                  : "traceAssistant.cost.models"
              )}
              rows={byModel}
            />
          ) : (
            <h4 className="font-medium">
              {t(
                result.unpriced
                  ? "traceAssistant.cost.gaps"
                  : "traceAssistant.cost.models"
              )}
            </h4>
          )}
          {ranked.map((row, i) => (
            <div
              key={i}
              className="flex flex-wrap items-baseline justify-between gap-x-2 border-b py-1.5"
            >
              <div className="min-w-0">
                <bdi>
                  {chartModels && i + 1 + ". "}
                  {row.label ?? t("traceAssistant.window.unknownModel")}
                </bdi>
                {(!row.price ||
                  !periods.at(-1)?.coverage.additive ||
                  !row.known ||
                  row.known === row.calls) && (
                  <div className="text-muted-foreground">
                    {coverage(row.known, row.calls)}
                  </div>
                )}
              </div>
              {row.price && periods.at(-1)?.coverage.additive && (
                <CostSummary
                  total={row.price.total}
                  coverage={row.price.coverage}
                  compact
                  simulated={simulated}
                  showCurrencyNote={false}
                />
              )}
            </div>
          ))}
        </div>
      )}

      <CostGuidance
        spaceId={spaceId}
        range={range}
        unknownReasons={reasons}
        onRefresh={range ? refresh : undefined}
      />
    </div>
  )
}

export default function CostInsights(props: Props) {
  const { t, i18n } = useTranslation()
  const pricing = usePricingCurrency()
  const { session, failure, retry } = useAggregateSession(props, {
    read: (signal, trace) =>
      analyzeCosts(props.source, signal, (count) =>
        trace?.next("ava.analyze", count)
      ),
    local: props.source.kind !== "window",
    total: (data) => data.totalRows,
    current: (data) => data.currentTraceCount,
    supported: (data) => data.periods.some((p) => p.coverage.billableCalls),
    answer: (data, text, context) =>
      answerCost(data, text, context, t, i18n.language, pricing.format),
  })
  if (session && !failure) {
    const { data } = session
    const prompts = !data.range
      ? ["askTotal", "askCoverage"]
      : data.unpriced
        ? ["askGaps", "askCoverage"]
        : ["askChange", "askDrivers"]
    return (
      <AggregateChat
        scope="cost"
        route={props.route}
        total={data.totalRows}
        receipt={session.receipt}
        thread={session}
        setThread={({ turns, selected }) =>
          props.setSession({ ...session, turns, selected })
        }
        startQuestion={props.startQuestion}
        draft={props.draft}
        setDraft={props.setDraft}
        onReset={props.onReset}
        prompts={prompts.map((key) => t("traceAssistant.costQA." + key))}
        answer={(text, context) =>
          answerCost(data, text, context, t, i18n.language, pricing.format)
        }
      >
        {() => <Results {...props} result={data} refresh={retry} />}
      </AggregateChat>
    )
  }
  return (
    <AggregateStatus
      scope="cost"
      state={failure ? "error" : "loading"}
      onRetry={failure ? retry : undefined}
      receipt={failure?.receipt}
    />
  )
}
