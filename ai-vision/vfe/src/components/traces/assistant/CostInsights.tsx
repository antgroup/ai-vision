import { useState } from "react"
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
import { CostComparisonChart } from "./CostComparisonChart"
import { WindowChart } from "./WindowChart"
import { AggregateStatus } from "./AggregateStatus"
import {
  analyzeCosts,
  comparisonTitleKey,
  inspectCostEvidence,
  noChangeMatchKey,
  rankModelSpend,
  type CostAnalysis,
  type CostRankMode,
  type CostSource,
  type GrowthDirection,
} from "./costAnalysis"

const rankModes: readonly CostRankMode[] = [
  "current",
  "increase",
  "decrease",
  "movement",
  "growth",
]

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
  rankMode,
  rankDirection,
  onRankModeChange,
  refresh,
}: Pick<Props, "source" | "spaceId" | "simulated"> & {
  result: CostAnalysis
  rankMode: CostRankMode
  rankDirection?: GrowthDirection
  onRankModeChange: (mode: CostRankMode) => void
  refresh: () => void
}) {
  const { t, i18n } = useTranslation()
  const pricing = usePricingCurrency()
  const { periods, delta, ranked, range } = result
  const names = range
    ? [t("traceAssistant.period.previous"), t("traceAssistant.period.current")]
    : [t("traceAssistant.cost." + source.kind)]
  const formatAmount = (
    amount: string | null | undefined,
    currency: string
  ) => {
    if (amount === null || amount === undefined)
      return { amount: null, currency }
    if (currency === "USD") return pricing.format(amount)
    return { amount, currency }
  }
  const formatMoney = (amount: string, currency: string) => {
    const shown = formatAmount(amount, currency)
    return shown.amount === null
      ? currency + " " + amount
      : shown.currency + " " + shown.amount
  }
  const currentPeriod = periods.at(-1)
  const deltaCurrency = currentPeriod?.coverage.currency ?? "USD"
  const formatted = delta && formatAmount(delta.amount, deltaCurrency)
  const periodAmounts = periods.map((p) =>
    formatAmount(p.total, p.coverage.currency)
  )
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
  const overallEvidence = inspectCostEvidence(periods, false)
  const additive = overallEvidence.status !== "overlap"
  const currencyMismatch =
    overallEvidence.status === "currency_mismatch"
      ? overallEvidence.currencies
      : null
  const empty = periods.every((p) => !p.coverage.billableCalls)

  const hasModels = periods.some((p) => p.models.length > 0)
  const showRankSelect = Boolean(range && hasModels)
  const activeMode: CostRankMode = showRankSelect ? rankMode : "current"
  const activeDirection: GrowthDirection | undefined =
    activeMode === "growth" ? (rankDirection ?? "signed") : undefined
  const currentRanking = currentPeriod
    ? rankModelSpend(result, "current", { periodIndex: periods.length - 1 })
    : { status: "empty" as const }
  const modeRanking =
    activeMode === "current"
      ? currentRanking
      : rankModelSpend(result, activeMode, {
          growthDirection: activeDirection,
        })

  const modelLabel = (label: string | null) =>
    label ?? t("traceAssistant.window.unknownModel")

  // Never chart a subtotal or mixed currencies as a total. When current
  // coverage is partial, let the user compare missing calls instead.
  const currentCurrencyMismatch =
    !result.unpriced && currentRanking.status === "currency_mismatch"
  const byModel = ranked.map(({ price, label, calls, known }, i) => {
    const total = price?.total
    const currency = price?.coverage.currency ?? "USD"
    const money = formatAmount(total ?? null, currency)
    return {
      label: modelLabel(label),
      tick: String(i + 1),
      value: result.unpriced
        ? calls - known
        : !currentCurrencyMismatch && total !== null && total !== undefined
          ? Number(total)
          : NaN,
      display: result.unpriced
        ? t("traceAssistant.insights.calls", { n: calls - known })
        : (money.currency ?? currency) + " " + (money.amount ?? total ?? ""),
    }
  })
  const chartModels =
    activeMode === "current" &&
    !currentCurrencyMismatch &&
    byModel.length >= 2 &&
    byModel.every((row) => Number.isFinite(row.value)) &&
    currentPeriod?.coverage.additive

  const comparisonSpec =
    activeMode !== "current" &&
    modeRanking.status === "ready" &&
    modeRanking.rows.length > 0
      ? {
          title: t(
            "traceAssistant.costQA.comparisonTitle." +
              comparisonTitleKey(activeMode, activeDirection)
          ),
          baselineLabel: names[0],
          currentLabel: names[1],
          unit:
            modeRanking.currency === "USD"
              ? pricing.format("1").currency
              : modeRanking.currency,
          rows: modeRanking.rows.slice(0, 5).map((row) => ({
            label: modelLabel(row.label),
            baselineValue: Number(row.beforeAmount),
            currentValue: Number(row.afterAmount),
            baselineDisplay: formatMoney(
              row.beforeAmount,
              modeRanking.currency
            ),
            currentDisplay: formatMoney(row.afterAmount, modeRanking.currency),
            deltaSign: row.deltaSign,
            deltaDisplay:
              row.deltaSign +
              formatMoney(row.deltaAmount, modeRanking.currency),
            growthDisplay: row.growthPercent,
            zeroBaseline: row.zeroBaseline,
          })),
          note:
            activeMode === "growth" && modeRanking.zeroBaselineModels.length > 0
              ? t("traceAssistant.costQA.zeroBaselineExcluded", {
                  models: modeRanking.zeroBaselineModels
                    .slice(0, 3)
                    .map(
                      (m) =>
                        `${modelLabel(m.label)} (${m.deltaSign}${formatMoney(m.deltaAmount, modeRanking.currency)})`
                    )
                    .join(", "),
                })
              : undefined,
        }
      : null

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
      <div data-product-guide="assistant-cost-totals" className="space-y-3">
        {periods.map(({ coverage: c, total, percent }, i) => {
          const boundary = range && range.from + (range.to - range.from) / 2
          return (
            <div
              key={i}
              className="space-y-1.5 rounded-xl border bg-muted/15 px-4 py-3"
            >
              {range && boundary !== undefined && (
                <p className="text-muted-foreground">
                  <span className="font-medium text-foreground">
                    {names[i]}
                  </span>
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
                        <span>
                          {coverage(c.knownCostCalls, c.billableCalls)}
                        </span>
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
        ) : currencyMismatch ? (
          <p className="text-muted-foreground">
            {t("traceAssistant.cost.currencyMismatch", {
              currencies: currencyMismatch.join(", "),
            })}
          </p>
        ) : delta && formatted && formatted.amount !== null ? (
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
      </div>
      {range && delta && !currencyMismatch && additive ? (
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
      {hasModels && (
        <div data-testid="cost-models" className="space-y-2">
          {showRankSelect && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label
                htmlFor="cost-rank-mode-select"
                className="font-medium text-muted-foreground"
              >
                {t("traceAssistant.cost.rankBy")}
              </label>
              <select
                id="cost-rank-mode-select"
                data-testid="cost-rank-mode"
                value={activeMode}
                onChange={(event) =>
                  onRankModeChange(event.target.value as CostRankMode)
                }
                className="h-8 max-w-full rounded-md border border-input bg-background px-2 text-xs text-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {rankModes.map((mode) => (
                  <option key={mode} value={mode}>
                    {t("traceAssistant.cost.rankModes." + mode)}
                  </option>
                ))}
              </select>
            </div>
          )}
          {activeMode === "current" ? (
            <>
              {currentCurrencyMismatch ? (
                <p
                  data-testid="cost-rank-guardrail"
                  className="text-muted-foreground"
                >
                  {t("traceAssistant.cost.currencyMismatch", {
                    currencies: currentRanking.currencies.join(", "),
                  })}
                </p>
              ) : chartModels ? (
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
                      {modelLabel(row.label)}
                    </bdi>
                    {(!row.price ||
                      !currentPeriod?.coverage.additive ||
                      !row.known ||
                      row.known === row.calls) && (
                      <div className="text-muted-foreground">
                        {coverage(row.known, row.calls)}
                      </div>
                    )}
                  </div>
                  {row.price && currentPeriod?.coverage.additive && (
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
            </>
          ) : modeRanking.status === "overlap" ? (
            <p
              data-testid="cost-rank-guardrail"
              className="rounded-lg border bg-muted/15 px-3 py-2.5 text-muted-foreground"
            >
              {t("traceAssistant.cost.overlap")}
            </p>
          ) : modeRanking.status === "currency_mismatch" ? (
            <p
              data-testid="cost-rank-guardrail"
              className="rounded-lg border bg-muted/15 px-3 py-2.5 text-muted-foreground"
            >
              {t("traceAssistant.cost.currencyMismatch", {
                currencies: modeRanking.currencies.join(", "),
              })}
            </p>
          ) : modeRanking.status === "incomplete" ? (
            <p
              data-testid="cost-rank-guardrail"
              className="rounded-lg border bg-muted/15 px-3 py-2.5 text-muted-foreground"
            >
              {t("traceAssistant.cost.incompleteRank")}
            </p>
          ) : comparisonSpec ? (
            <CostComparisonChart {...comparisonSpec} />
          ) : (
            <div
              data-testid="cost-rank-empty"
              className="space-y-1.5 rounded-lg border bg-muted/15 px-3 py-2.5 text-muted-foreground"
            >
              <p>
                {t(
                  "traceAssistant.cost.noChangeMatch." +
                    noChangeMatchKey(
                      activeMode,
                      activeDirection,
                      modeRanking.status === "ready"
                        ? modeRanking.eligibleCount
                        : 0
                    )
                )}
              </p>
              {activeMode === "growth" &&
                modeRanking.status === "ready" &&
                modeRanking.zeroBaselineModels.length > 0 && (
                  <p>
                    {t("traceAssistant.costQA.zeroBaselineExcluded", {
                      models: modeRanking.zeroBaselineModels
                        .slice(0, 3)
                        .map(
                          (m) =>
                            `${modelLabel(m.label)} (${m.deltaSign}${formatMoney(m.deltaAmount, modeRanking.currency)})`
                        )
                        .join(", "),
                    })}
                  </p>
                )}
            </div>
          )}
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
  const [manualMode, setManualMode] = useState<{
    mode: CostRankMode
    turnId: number
  }>({ mode: "current", turnId: -1 })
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
    const latestTurnId = session.turns.at(-1)?.id ?? 0
    const latestRankTurn = [...session.turns]
      .reverse()
      .find((turn) => turn.reply.rankMode !== undefined)
    const useChatRanking = Boolean(
      latestRankTurn && latestRankTurn.id > manualMode.turnId
    )
    const activeRankMode: CostRankMode = useChatRanking
      ? latestRankTurn!.reply.rankMode!
      : session.turns.length === 0 && manualMode.turnId > 0
        ? "current"
        : manualMode.mode
    const activeRankDirection: GrowthDirection | undefined = useChatRanking
      ? latestRankTurn!.reply.rankDirection
      : activeRankMode === "growth"
        ? "signed"
        : undefined
    const prompts = !data.range
      ? ["askTotal", "askCoverage"]
      : data.unpriced
        ? ["askGaps", "askCoverage"]
        : ["askChange", "askDrivers"]
    const lastTurn = session.turns.at(-1)
    return (
      <AggregateChat
        scope="cost"
        guideAttributes={{
          "data-product-guide": "assistant-cost",
          "data-guide-state": "ready",
          "data-guide-turns": String(session.turns.length),
          "data-guide-topic": lastTurn?.reply.topic ?? "",
          "data-guide-rank-mode": lastTurn?.reply.rankMode ?? "",
          "data-guide-model": lastTurn?.reply.model ?? "",
          "data-guide-period": lastTurn?.reply.period ?? "",
        }}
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
        onReset={() => {
          setManualMode({ mode: "current", turnId: -1 })
          props.onReset()
        }}
        prompts={prompts.map((key) => t("traceAssistant.costQA." + key))}
        answer={(text, context) =>
          answerCost(data, text, context, t, i18n.language, pricing.format)
        }
      >
        {() => (
          <Results
            {...props}
            result={data}
            rankMode={activeRankMode}
            rankDirection={activeRankDirection}
            onRankModeChange={(mode) =>
              setManualMode({ mode, turnId: latestTurnId })
            }
            refresh={() => {
              setManualMode({ mode: "current", turnId: -1 })
              retry()
            }}
          />
        )}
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
