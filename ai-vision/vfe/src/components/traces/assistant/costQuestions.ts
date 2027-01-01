import {
  formatDecimalAmount,
  multiplyDecimalStrings,
} from "../../../features/model-pricing/currency.ts"
import { pricingFailureReasons } from "../../../features/model-pricing/presentation.ts"
import {
  callWords,
  outOfRange,
  resolveModel,
  superlative,
  unsupportedDimension,
  type AggregateReply,
  type CostComparisonChartSpec,
  type CostRankMode,
  type GrowthDirection,
  type Translate,
} from "./aggregateTypes.ts"
import {
  comparisonTitleKey,
  costDelta,
  formatGrowthPercent,
  inspectCostEvidence,
  rankModelSpend,
  scaledCosts,
  type CostAnalysis,
  type ModelSpendRow,
} from "./costAnalysis.ts"
import {
  bpsToDecimal,
  enrichCostIntent,
  parseCostIntent,
  type ParsedCostIntent,
  type RankRequest,
} from "./costParser.ts"
import type { Datum } from "./plot.ts"

type Period = CostAnalysis["periods"][number]
type Model = Period["models"][number]
type Format = (amount: string) => { amount: string | null; currency: string }

function resolveDriverRanking(
  parsed: ParsedCostIntent,
  result: CostAnalysis
): RankRequest {
  if (parsed.modeSwitch) return parsed.modeSwitch
  if (parsed.ranking && parsed.ranking.mode !== "current") return parsed.ranking
  if (!parsed.asksChange && result.delta?.sign === "−") {
    return { mode: "decrease" }
  }
  return { mode: "increase" }
}

function samePrimaryMetric(
  mode: CostRankMode,
  growthDirection: GrowthDirection | undefined,
  a: ModelSpendRow,
  b: ModelSpendRow
): boolean {
  if (mode === "current") {
    const { left, right } = scaledCosts(a.afterAmount, b.afterAmount)
    return left === right
  }
  if (mode === "increase" || mode === "decrease" || mode === "movement") {
    const { left, right } = scaledCosts(a.deltaAmount, b.deltaAmount)
    return left === right
  }
  const sa = scaledCosts(a.beforeAmount, a.afterAmount)
  const sb = scaledCosts(b.beforeAmount, b.afterAmount)
  if (sa.left === 0n || sb.left === 0n) return false
  const diffA = sa.right - sa.left
  const diffB = sb.right - sb.left
  if (growthDirection === "decrease" || growthDirection === "absolute") {
    const absA = diffA < 0n ? -diffA : diffA
    const absB = diffB < 0n ? -diffB : diffB
    return absA * sb.left === absB * sa.left
  }
  return diffA * sb.left === diffB * sa.left
}

const bareContextFollowUp =
  /^(?:(?:what|how)\s+about|and(?:\s+for)?|for|in|from|那|那么|换|看下?|看看|では|じゃあ)?\s*(?:the\s+)?(?:(?:previous|prior|last|current|this)\s+(?:period|window|range)|now|上(?:一|个|一个)?(?:期|时段|周期|时间段)|前一时段|前期|本期|当前|这(?:个|一)?时段|今期|今回|現在|前の期間|前回|直前|it|its|that\s+model|this\s+model|that\s+one|它|该模型|这个模型|那个模型|これ|それ|そのモデル)(?:\s+(?:in\s+(?:the\s+)?(?:previous|prior|last|current|this)\s+(?:period|window|range)|上(?:一|个|一个)?(?:期|时段|周期|时间段)|前期|本期|当前|今期|前の期間))?[\s的は呢吗？?。!！]*$/i

const bareWhyFollowUp =
  /^(?:why(?:\s+(?:is\s+that|was\s+that|did\s+(?:it|that)(?:\s+happen)?))?|what\s+(?:drove|caused)\s+(?:it|that)|为什么|为何|原因是什么|なぜ|どうして|理由は)[\s？?。!！]*$/i

function intent(
  q: string,
  parsed: ParsedCostIntent,
  previous?: AggregateReply
) {
  if (parsed.billingRoute === "measurement") return "unsupported"
  if (parsed.usageClause.kind === "hypothetical") return "savings"
  if (parsed.gaps) return "gaps"
  if (parsed.coverage) return "coverage"
  if (parsed.modeSwitch)
    return parsed.modeSwitch.mode === "current" ? "rank" : "drivers"
  const spend = parsed.billingRoute === "cost"
  const allCalls =
    /(?:模型|所有|全部)调用|モデル呼び出し|\b(?:all|model) calls\b/i.test(q)
  const allowsHistoricalUsage =
    parsed.usageClause.kind === "historical_premise" &&
    spend &&
    parsed.asksChange
  if (
    (callWords.test(q) && (!allCalls || parsed.rankedTarget || !spend)) ||
    /\btokens?\b/i.test(q) ||
    (parsed.mentionsUsage && !allowsHistoricalUsage) ||
    (q.includes("%") && !spend && !parsed.rankedTarget) ||
    (parsed.rankedTarget &&
      !spend &&
      !parsed.asksWhy &&
      !parsed.asksChange &&
      !parsed.hasFastestGrowth)
  )
    return "unsupported"
  // A percentage or usage premise in a historical question checks against the
  // measured totals rather than producing a forecast.
  if (
    (q.includes("%") || parsed.usageClause.kind === "historical_premise") &&
    !parsed.rankedTarget &&
    parsed.asksChange
  )
    return "change"
  if (parsed.asksWhy && !parsed.asksChange && previous?.topic === "gaps")
    return "gaps"
  if (
    parsed.asksWhy &&
    (spend ||
      parsed.asksChange ||
      (previous?.supported && bareWhyFollowUp.test(q.trim())))
  )
    return "drivers"
  if (parsed.asksChange || parsed.hasFastestGrowth || parsed.hasRelative)
    return parsed.rankedTarget ? "drivers" : "change"
  if (parsed.rankedTarget) return "rank"
  if (spend) return "total"
  if (
    previous &&
    (parsed.priorPeriod || parsed.currentPeriod || parsed.refersPrevious) &&
    bareContextFollowUp.test(q.trim())
  ) {
    if (
      !parsed.refersPrevious &&
      ["coverage", "gaps", "rank"].includes(previous.topic)
    )
      return previous.topic
    return "total"
  }
}

function chart(
  title: string,
  rows: Datum[],
  initial = 0
): AggregateReply["chart"] {
  if (rows.length >= 2 && rows.every((r) => Number.isFinite(r.value)))
    return { kind: "column", title, rows, initial }
}

export function answerCost(
  result: CostAnalysis,
  question: string,
  previous: AggregateReply | undefined,
  t: Translate,
  locale: string,
  format: Format = (amount) => ({
    amount: formatDecimalAmount(amount, "USD", locale),
    currency: "USD",
  })
): AggregateReply {
  const tr = (key: string, options?: Record<string, unknown>) =>
    t("traceAssistant.costQA." + key, options)
  const money = (amount: string, currency = "USD") => {
    if (currency !== "USD") return currency + " " + amount
    const shown = format(amount)
    return shown.amount === null
      ? "USD " + amount
      : shown.currency + " " + shown.amount
  }
  const displayCurrency = (currency: string) =>
    currency === "USD" ? format("1").currency : currency
  const amountRow = (
    label: string,
    amount: string,
    i: number,
    currency = "USD"
  ): Datum => ({
    label,
    value: Number(amount),
    display: money(amount, currency),
    tick: String(i + 1),
  })
  const { periods } = result
  const window = result.kind === "window"
  // Single authoritative local billing parse shared with Q&A routing;
  // enrich this same parsed intent with the resolved model ID below.
  const baseParsed = parseCostIntent(question, {
    allowBareScenarioFollowUp: previous?.topic === "savings",
    allowModelTokens: true,
  })
  const hasDebitFraming =
    baseParsed.asksBillingCharge || baseParsed.asksBillingPay
  const refuse = (key: string): AggregateReply => ({
    topic: "unsupported",
    supported: false,
    text:
      key === "unsupported" && hasDebitFraming
        ? tr("payment") + " " + tr(key)
        : tr(key),
    followUps: [tr("askTotal"), tr("askCoverage")],
  })
  // Trace costs do not establish a payment, even when a total is available.
  if (baseParsed.billingRoute === "payment") {
    return {
      ...refuse("unsupported"),
      text: tr("payment") + " " + tr("unsupported"),
    }
  }
  const comparePeriods =
    baseParsed.asksChange ||
    baseParsed.asksWhy ||
    (baseParsed.ranking !== null && baseParsed.ranking.mode !== "current")
  const usePrevious =
    baseParsed.priorPeriod ||
    (!baseParsed.currentPeriod &&
      baseParsed.refersPrevious &&
      previous?.period === "previous")
  const targets = comparePeriods
    ? periods
    : [periods[usePrevious ? 0 : periods.length - 1]]
  const {
    model: mentioned,
    masked,
    clarification,
  } = resolveModel(
    question,
    targets.flatMap((p) => p.models.map((m) => m.label)),
    t
  )
  const q = masked.replaceAll("％", "%")
  const parsed = enrichCostIntent(baseParsed, mentioned, q)
  const ranked = parsed.rankedTarget
  const maskedTargetText = parsed.targetText
  if (outOfRange(q))
    return window
      ? {
          ...refuse("unsupported"),
          text:
            (hasDebitFraming ? tr("payment") + " " : "") +
            t("traceAssistant.rangeQA.scope"),
        }
      : refuse("unsupported")
  if (
    unsupportedDimension(q) ||
    (result.kind !== "trace" && /轨迹|トレース|\btraces?\b/i.test(q)) ||
    (result.kind !== "session" && /会话|セッション|\bsessions?\b/i.test(q)) ||
    (superlative.test(maskedTargetText) && !ranked) ||
    /当前页|本页|每[次日小时]|按[小时用户]|本ページ|this page|budget|share of|输入|输出|平均|单价|预测|耗时|失败|错误|趋势|エラー|推移|単価|平均|時間別|trend|average|hours?|per (token|user)|by user|latency|error|failed|forecast|input|output/i.test(
      q
    )
  )
    return refuse("unsupported")
  if (clarification) return clarification
  const bare =
    /^(?:那|那么|では|じゃあ|what about|how about)?[\s的は呢？?。]*$/i.test(
      q.trim()
    )
  const topic =
    intent(q, parsed, previous) ?? (mentioned && bare ? "total" : "unsupported")
  if (topic === "unsupported" || (topic !== "coverage" && /占比|割合/.test(q)))
    return refuse("unsupported")
  if (
    mentioned === null ||
    parsed.scope === "ambiguous" ||
    (window &&
      !ranked &&
      parsed.refersPrevious &&
      !previous?.model &&
      !mentioned)
  )
    return refuse("target")

  const plan = topic === "savings" ? parsed.usageClause.plan : null
  if (topic === "savings" && !plan) return refuse("reduction")
  const compare = topic === "drivers" || topic === "change"
  const overall = parsed.overallScope
  const inherit =
    !ranked &&
    (parsed.refersPrevious ||
      (!overall &&
        (compare ||
          topic === "savings" ||
          parsed.priorPeriod ||
          parsed.currentPeriod)))
  let model = mentioned ?? (inherit ? previous?.model : undefined)
  if (!window && (compare || parsed.priorPeriod || ranked || model))
    return refuse("scope")
  const period =
    !compare &&
    (parsed.priorPeriod ||
      (!parsed.currentPeriod && inherit && previous?.period === "previous"))
      ? "previous"
      : "current"
  const index = period === "previous" ? 0 : periods.length - 1
  const selected = periods[index]
  const scope = window
    ? t("traceAssistant.period." + period)
    : t("traceAssistant.cost." + result.kind)
  const label = (m: Pick<Model, "label">) =>
    m.label ?? t("traceAssistant.window.unknownModel")
  const periodsNames = [
    t("traceAssistant.period.previous"),
    t("traceAssistant.period.current"),
  ]
  const percentText = (value: number) =>
    value.toLocaleString(locale, { maximumFractionDigits: 2 }) + "%"

  const buildCoverageReply = (
    targetPeriod: Period,
    targetIndex: number,
    targetModel: string | undefined,
    targetScope: string,
    targetMeasurement: { coverage: Period["coverage"]; total: string | null },
    markUnsupported: boolean
  ): AggregateReply => {
    const { coverage: mc, total: mt } = targetMeasurement
    const sentences = [
      tr("coverage", {
        scope: targetScope,
        name: targetModel ?? tr("all"),
        known: mc.knownCostCalls,
        total: mc.billableCalls,
        percent: percentText((100 * mc.knownCostCalls) / mc.billableCalls),
      }),
    ]
    if (markUnsupported) sentences.push(tr("incomplete"))
    if (mt === null) {
      sentences.push(
        mc.knownCostCalls && mc.knownSubtotal
          ? tr("subtotal", { amount: money(mc.knownSubtotal, mc.currency) })
          : tr("unknown")
      )
      const reasons = pricingFailureReasons(mc.unknownReasons)
      const details = reasons
        .filter(({ code }) =>
          [
            "price_not_configured",
            "price_not_effective",
            "price_bucket_missing",
            "tariff_condition_missing",
            "invalid_metered_usage",
            "invalid_reported_cost",
            "usage_missing",
            "subscription_billing",
          ].includes(code)
        )
        .slice(0, 2)
        .map(
          ({ code, count }) =>
            t("modelPricing.reasons." + code) +
            " (" +
            t("traceAssistant.insights.calls", { n: count }) +
            ")"
        )
      if (details.length) sentences.push("\n" + details.join(" · ") + "\n")
    }
    const out: AggregateReply = {
      topic,
      model: targetModel,
      period: targetIndex === 0 && window ? "previous" : "current",
      supported: !markUnsupported,
      text: "",
    }
    const missing = targetModel
      ? []
      : targetPeriod.models.slice(0, 5).filter((m) => m.missing)
    if (missing.length) {
      const first = missing[0]
      sentences.push(
        tr("missing", { model: label(first), calls: first.missing })
      )
      // An example of missing coverage is not the subject of a total.
      if (topic === "gaps" && missing.length === 1)
        out.model = first.label ?? undefined
      out.chart = chart(
        tr("gaps"),
        missing.map((m, i) => ({
          label: label(m),
          tick: String(i + 1),
          value: m.missing,
          display: t("traceAssistant.insights.calls", { n: m.missing }),
        }))
      )
    }
    if (
      !out.chart &&
      window &&
      !targetModel &&
      periods.every((p) => p.percent !== null && p.coverage.additive)
    ) {
      out.chart = chart(
        t("traceAssistant.cost.coverage"),
        periods.map((p, i) => ({
          label: periodsNames[i],
          tick: String(i + 1),
          value: p.percent!,
          display: percentText(p.percent!),
        })),
        targetIndex
      )
    }
    out.text = sentences.join(" ")
    out.followUps =
      !mc.unknownCalls && mt !== null
        ? [tr("askTotal")]
        : window && !targetModel && topic !== "gaps"
          ? [tr("askGaps")]
          : []
    return out
  }

  const handleRankingGuardrail = (
    check: Exclude<ReturnType<typeof rankModelSpend>, { status: "ready" }>
  ): AggregateReply => {
    if (check.status === "empty")
      return { ...refuse("unsupported"), text: t("traceAssistant.cost.empty") }
    if (check.status === "overlap")
      return { ...refuse("incomplete"), text: t("traceAssistant.cost.overlap") }
    if (check.status === "currency_mismatch")
      return {
        ...refuse("incomplete"),
        text: tr("currencyMismatch", {
          currencies: check.currencies.join(", "),
        }),
      }
    const bad = check.incompletePeriods[0]
    const badIndex = periods.indexOf(bad)
    const badScope = window
      ? t("traceAssistant.period." + (badIndex === 0 ? "previous" : "current"))
      : scope
    return buildCoverageReply(
      bad,
      badIndex >= 0 ? badIndex : index,
      undefined,
      badScope,
      bad,
      true
    )
  }

  const formatZeroNames = (
    ranking: Extract<ReturnType<typeof rankModelSpend>, { status: "ready" }>
  ) =>
    ranking.zeroBaselineModels
      .slice(0, 3)
      .map(
        (m) =>
          `${label(m)} (${m.deltaSign}${money(m.deltaAmount, ranking.currency)})`
      )
      .join(", ")

  const formatEmptyRankingText = (
    request: RankRequest,
    ranking: Extract<ReturnType<typeof rankModelSpend>, { status: "ready" }>,
    zeroNames: string
  ) => {
    if (request.mode === "growth") {
      if (
        ranking.eligibleCount === 0 &&
        ranking.zeroBaselineModels.length > 0
      ) {
        return tr("noGrowthBaseline", { models: zeroNames })
      }
      const dirKey =
        request.growthDirection === "decrease"
          ? "noGrowthDecrease"
          : request.growthDirection === "absolute"
            ? "noGrowthAbsolute"
            : "noGrowthIncrease"
      return (
        tr(dirKey) +
        (ranking.zeroBaselineModels.length > 0
          ? " " + tr("zeroBaselineExcluded", { models: zeroNames })
          : "")
      )
    }
    const emptyKey =
      request.mode === "decrease"
        ? "noFall"
        : request.mode === "movement"
          ? "noMovement"
          : "noRise"
    return tr(emptyKey)
  }

  // Combined ranking + usage scenario: resolve the requested ranking criterion
  // from the unified parser before applying the usage multiplier.
  if (topic === "savings" && ranked && !model && !overall && plan) {
    const targetRanking = parsed.ranking
    if (!targetRanking || parsed.ambiguousRanking) return refuse("target")
    const ranking = rankModelSpend(result, targetRanking.mode, {
      periodIndex: index,
      growthDirection: targetRanking.growthDirection,
    })
    if (ranking.status !== "ready") return handleRankingGuardrail(ranking)
    if (!ranking.rows.length) {
      const zeroNames = formatZeroNames(ranking)
      return {
        ...refuse("target"),
        text: formatEmptyRankingText(targetRanking, ranking, zeroNames),
        followUps:
          targetRanking.mode === "growth"
            ? [tr("askDrivers"), tr("askByMovement")]
            : [tr("askRank"), tr("askChange")],
      }
    }
    const first = ranking.rows[0]
    const tied = ranking.rows.filter((row) =>
      samePrimaryMetric(
        targetRanking.mode,
        targetRanking.growthDirection,
        first,
        row
      )
    )
    if (tied.length > 1) {
      const tiedNamed = tied.filter(
        (row): row is ModelSpendRow & { label: string } => Boolean(row.label)
      )
      const scenarioQuestionFor = (targetModel: string) => {
        const scopePrefix = period === "previous" ? "previous period " : ""
        if (plan.kind === "reduceTo")
          return `What if we reduce ${scopePrefix}${targetModel} usage to ${plan.percentText}?`
        if (plan.kind === "increaseBy")
          return `What if we increase ${scopePrefix}${targetModel} usage by ${plan.percentText}?`
        return `What if we reduce ${scopePrefix}${targetModel} usage by ${plan.percentText}?`
      }
      return {
        topic: "unsupported",
        supported: false,
        text: tr("tiedTarget", {
          models: tied
            .slice(0, 5)
            .map((r) => label(r))
            .join(", "),
        }),
        choices: tiedNamed.slice(0, 5).map((r) => ({
          label: r.label,
          question: scenarioQuestionFor(r.label),
        })),
      }
    }
    if (!first.label) return refuse("target")
    model = first.label
  }

  const name = model ?? tr("amounts")
  const reply: AggregateReply = {
    topic,
    model,
    period,
    supported: true,
    text: "",
  }
  const price = (p: Period) =>
    model ? p.models.find((m) => m.label === model)?.price : p

  // Two-period rankings evaluate both periods together so overlap, currency
  // mismatches, and incomplete pricing in *either* period are caught cleanly,
  // and models present only in the previous period still appear in decreases.
  if (topic === "drivers" && !model) {
    if (parsed.ambiguousRanking) {
      const rankChoice = (mode: CostRankMode, prompt: string) => ({
        label: t("traceAssistant.cost.rankModes." + mode),
        question: prompt,
        reset: true,
      })
      const growthRankChoice = (
        direction: Exclude<GrowthDirection, "signed">,
        prompt: string
      ) => ({
        label: tr("percentageRankChoices." + direction),
        question: prompt,
        reset: true,
      })
      const percentageChoices = [
        growthRankChoice(
          "increase",
          "Which model had the highest percentage increase in cost?"
        ),
        growthRankChoice(
          "decrease",
          "Which model had the largest percentage decrease in cost?"
        ),
        growthRankChoice(
          "absolute",
          "Which model had the largest percentage change in cost?"
        ),
      ]
      const monetaryChoices = [
        rankChoice("increase", "Rank by increase"),
        rankChoice("decrease", "Rank by decrease"),
        rankChoice("movement", "Rank by absolute movement"),
      ]
      return {
        topic: "unsupported",
        supported: false,
        text: tr("ambiguousRank"),
        choices: parsed.hasCurrentSpend
          ? [
              rankChoice("current", "Rank by current spend"),
              ...(parsed.hasRelative
                ? [rankChoice("growth", "Rank by growth rate")]
                : monetaryChoices),
            ]
          : parsed.hasRelative
            ? percentageChoices
            : monetaryChoices,
      }
    }
    const request = resolveDriverRanking(parsed, result)
    const ranking = rankModelSpend(result, request.mode, {
      growthDirection: request.growthDirection,
    })
    if (ranking.status !== "ready") return handleRankingGuardrail(ranking)
    reply.rankMode = request.mode
    reply.rankDirection =
      request.mode === "growth"
        ? (request.growthDirection ?? "signed")
        : undefined
    const top = ranking.rows.slice(0, 5)
    const zeroNames = formatZeroNames(ranking)
    if (!top.length) {
      return {
        ...reply,
        text: formatEmptyRankingText(request, ranking, zeroNames),
        followUps:
          request.mode === "growth"
            ? [tr("askDrivers"), tr("askByMovement")]
            : [tr("askRank"), tr("askChange")],
      }
    }
    const first = top[0]
    reply.model = first.label ?? undefined
    const deltaText =
      first.deltaSign + money(first.deltaAmount, ranking.currency)
    const beforeText = money(first.beforeAmount, ranking.currency)
    const afterText = money(first.afterAmount, ranking.currency)
    const callSummary = tr("calls", {
      before: first.beforeCalls,
      after: first.afterCalls,
    })
    if (request.mode === "increase") {
      reply.text =
        tr("rise", {
          model: label(first),
          amount: money(first.deltaAmount, ranking.currency),
        }) +
        " " +
        (first.growthPercent
          ? tr("changePct", { percent: first.growthPercent })
          : tr("zeroBaselineShort")) +
        " " +
        callSummary
    } else if (request.mode === "decrease") {
      reply.text =
        tr("fall", {
          model: label(first),
          amount: money(first.deltaAmount, ranking.currency),
        }) +
        (first.growthPercent
          ? " " + tr("changePct", { percent: first.growthPercent })
          : "") +
        " " +
        callSummary
    } else if (request.mode === "movement") {
      reply.text =
        tr("movement", {
          model: label(first),
          before: beforeText,
          after: afterText,
          delta: deltaText,
        }) +
        " " +
        (first.growthPercent
          ? tr("changePct", { percent: first.growthPercent })
          : tr("zeroBaselineShort")) +
        " " +
        callSummary
    } else {
      const growthKey =
        request.growthDirection === "decrease"
          ? "growthFall"
          : request.growthDirection === "absolute"
            ? "growthChange"
            : "growth"
      reply.text =
        tr(growthKey, {
          model: label(first),
          percent: first.growthPercent!,
          before: beforeText,
          after: afterText,
          delta: deltaText,
        }) +
        " " +
        callSummary
      if (ranking.zeroBaselineModels.length > 0) {
        reply.text += " " + tr("zeroBaselineExcluded", { models: zeroNames })
      }
    }
    const comparison: CostComparisonChartSpec = {
      title: tr(
        "comparisonTitle." +
          comparisonTitleKey(
            request.mode as Exclude<CostRankMode, "current">,
            request.growthDirection
          )
      ),
      baselineLabel: periodsNames[0],
      currentLabel: periodsNames[1],
      unit: displayCurrency(ranking.currency),
      rows: top.map((row: ModelSpendRow) => ({
        label: label(row),
        baselineValue: Number(row.beforeAmount),
        currentValue: Number(row.afterAmount),
        baselineDisplay: money(row.beforeAmount, ranking.currency),
        currentDisplay: money(row.afterAmount, ranking.currency),
        deltaSign: row.deltaSign,
        deltaDisplay: row.deltaSign + money(row.deltaAmount, ranking.currency),
        growthDisplay: row.growthPercent,
        zeroBaseline: row.zeroBaseline,
      })),
      note:
        request.mode === "growth" && ranking.zeroBaselineModels.length > 0
          ? tr("zeroBaselineExcluded", { models: zeroNames })
          : undefined,
    }
    reply.comparison = comparison
    reply.followUps = [
      tr("askPrevious"),
      tr("askSavings"),
      request.mode === "growth" ? tr("askByMovement") : tr("askByGrowth"),
    ]
    return reply
  }

  if (topic === "rank" && !model) {
    const ranking = rankModelSpend(result, "current", { periodIndex: index })
    if (ranking.status !== "ready") return handleRankingGuardrail(ranking)
    const top = ranking.rows.slice(0, 5)
    if (!top.length)
      return { ...refuse("unsupported"), text: t("traceAssistant.cost.empty") }
    const first = top[0]
    reply.rankMode = "current"
    reply.rankDirection = undefined
    reply.text = tr("rank", {
      scope,
      model: label(first),
      amount: money(first.afterAmount, ranking.currency),
    })
    reply.model = first.label ?? undefined
    reply.chart = chart(
      tr("models", { scope }),
      top.map((m, i) => amountRow(label(m), m.afterAmount, i, ranking.currency))
    )
    reply.followUps = [tr("askPrevious"), tr("askSavings"), tr("askByGrowth")]
    return reply
  }

  // Two-period single-model or total comparison: check overlap, currency, and
  // zero-baseline semantics across both periods before inspecting one period.
  if (compare) {
    const bothCheck = inspectCostEvidence(periods, Boolean(model))
    if (bothCheck.status === "empty")
      return { ...refuse("unsupported"), text: t("traceAssistant.cost.empty") }
    if (bothCheck.status === "overlap")
      return { ...refuse("incomplete"), text: t("traceAssistant.cost.overlap") }
    if (bothCheck.status === "currency_mismatch")
      return {
        ...refuse("incomplete"),
        text: tr("currencyMismatch", {
          currencies: bothCheck.currencies.join(", "),
        }),
      }
    const [beforeRaw, afterRaw] = periods.map(price)
    if (model && !beforeRaw && !afterRaw)
      return { ...refuse("target"), text: tr("absent", { scope }) }
    const resolveSide = (
      side: ReturnType<typeof price>,
      sidePeriod: Period
    ) => {
      if (side) return side
      if (!sidePeriod.coverage.additive) return null
      if (
        sidePeriod.coverage.billableCalls > 0 &&
        (sidePeriod.total === null || sidePeriod.coverage.unknownCalls > 0)
      )
        return null
      return {
        coverage: {
          ...sidePeriod.coverage,
          billableCalls: 0,
          knownCostCalls: 0,
          unknownCalls: 0,
          currency:
            bothCheck.status === "ready"
              ? bothCheck.currency
              : sidePeriod.coverage.currency,
        },
        total: "0",
      }
    }
    const before = resolveSide(beforeRaw, periods[0])
    const after = resolveSide(afterRaw, periods[1])
    if (!before || !after || before.total === null || after.total === null) {
      // Prefer reporting the requested model's own incomplete pricing if
      // present; never pair a period-wide fallback with the absent model label.
      const beforeIncompleteModel = Boolean(
        beforeRaw && beforeRaw.total === null
      )
      const afterIncompleteModel = Boolean(afterRaw && afterRaw.total === null)
      const badIndex = afterIncompleteModel
        ? periods.length - 1
        : beforeIncompleteModel
          ? 0
          : !after || after.total === null
            ? periods.length - 1
            : 0
      const badPeriod = periods[badIndex]
      const badRaw = badIndex === 0 ? beforeRaw : afterRaw
      const badScope = t(
        "traceAssistant.period." + (badIndex === 0 ? "previous" : "current")
      )
      if (model && !badRaw) {
        if (!badPeriod.coverage.billableCalls) {
          return {
            ...refuse("incomplete"),
            model,
            text: tr("absentIncomplete", { model, scope: badScope }),
          }
        }
        const periodReply = buildCoverageReply(
          badPeriod,
          badIndex,
          undefined,
          badScope,
          badPeriod,
          true
        )
        return {
          ...periodReply,
          model,
          text:
            tr("absentIncomplete", { model, scope: badScope }) +
            " " +
            periodReply.text,
        }
      }
      const badMeasurement = badRaw ?? badPeriod
      if (!badMeasurement.coverage.billableCalls) return refuse("incomplete")
      return buildCoverageReply(
        badPeriod,
        badIndex,
        model,
        badScope,
        badMeasurement,
        true
      )
    }
    if (before.coverage.currency !== after.coverage.currency) {
      return {
        ...refuse("incomplete"),
        text: tr("currencyMismatch", {
          currencies: [before.coverage.currency, after.coverage.currency]
            .sort()
            .join(", "),
        }),
      }
    }
    const currency = after.coverage.currency
    const delta = costDelta(before, after)
    if (!delta) return refuse("incomplete")
    const growthPercent = formatGrowthPercent(before.total, after.total)
    reply.chart = chart(
      tr("chart", { name }),
      [
        amountRow(periodsNames[0], before.total, 0, currency),
        amountRow(periodsNames[1], after.total, 1, currency),
      ],
      index
    )
    reply.text =
      tr("change", {
        name,
        before: money(before.total, currency),
        after: money(after.total, currency),
        delta: delta.sign + money(delta.amount, currency),
      }) +
      " " +
      (growthPercent
        ? tr("changePct", { percent: growthPercent })
        : tr("noBase"))
    if (topic === "change" && parsed.asksWhy)
      reply.text += " " + t("traceAssistant.rangeQA.noCause")
    if (parsed.usageClause.hasUsagePremise)
      reply.text += " " + tr("usagePremiseUnverified")
    if (parsed.asksBillingCharge) reply.text += " " + tr("payment")
    if (topic === "drivers")
      reply.text +=
        " " +
        tr("calls", {
          before: before.coverage.billableCalls,
          after: after.coverage.billableCalls,
        })
    if (reply.model) reply.followUps = [tr("askPrevious"), tr("askSavings")]
    else reply.followUps = [tr("askDrivers"), tr("askRank"), tr("askByGrowth")]
    return reply
  }

  const measurement = price(selected)
  if (!measurement)
    return { ...refuse("target"), text: tr("absent", { scope }) }
  const { coverage: c, total } = measurement
  if (!c.billableCalls)
    return { ...refuse("unsupported"), text: t("traceAssistant.cost.empty") }
  if (!selected.coverage.additive || !c.additive)
    return { ...refuse("incomplete"), text: t("traceAssistant.cost.overlap") }

  if (topic === "coverage" || topic === "gaps" || total === null) {
    return buildCoverageReply(
      selected,
      index,
      model,
      scope,
      measurement,
      topic !== "coverage" && topic !== "gaps"
    )
  }

  if (topic === "savings" && plan) {
    const baseline = money(total, c.currency)
    // Explicitly distinguish a complete zero baseline from missing pricing.
    if (scaledCosts(total, "0").left === 0n) {
      reply.text = tr("zeroBaselineScenario", {
        scope,
        name,
        amount: baseline,
      })
      return reply
    }
    const scale = (bps: number) =>
      multiplyDecimalStrings(total, bpsToDecimal(bps))!
    if (plan.kind === "reduceBy") {
      const saved = scale(plan.bps)
      const after = scale(10000 - plan.bps)
      const key =
        plan.bps === 0
          ? "scenarioNoChange"
          : plan.bps === 10000
            ? "scenarioZeroUsage"
            : "savings"
      reply.text = tr(key, {
        name,
        scope,
        amount: baseline,
        saved: money(saved, c.currency),
        after: money(after, c.currency),
        percent: plan.percentText,
      })
      reply.chart = chart(
        tr("estimate", { percent: plan.percentText }),
        [
          amountRow(tr("before"), total, 0, c.currency),
          amountRow(tr("after"), after, 1, c.currency),
        ],
        1
      )
      return reply
    }
    if (plan.kind === "reduceTo") {
      const after = scale(plan.bps)
      const saved = scale(10000 - plan.bps)
      const key =
        plan.bps === 10000
          ? "scenarioNoChange"
          : plan.bps === 0
            ? "scenarioZeroUsage"
            : "scenarioReduceTo"
      reply.text = tr(key, {
        name,
        scope,
        amount: baseline,
        saved: money(saved, c.currency),
        after: money(after, c.currency),
        percent: plan.percentText,
      })
      reply.chart = chart(
        tr("estimateReduceTo", { percent: plan.percentText }),
        [
          amountRow(tr("before"), total, 0, c.currency),
          amountRow(tr("after"), after, 1, c.currency),
        ],
        1
      )
      return reply
    }
    const added = scale(plan.bps)
    const after = scale(10000 + plan.bps)
    const key = plan.bps === 0 ? "scenarioNoChange" : "scenarioIncrease"
    reply.text = tr(key, {
      name,
      scope,
      amount: baseline,
      added: money(added, c.currency),
      after: money(after, c.currency),
      percent: plan.percentText,
    })
    reply.chart = chart(
      tr("estimateIncrease", { percent: plan.percentText }),
      [
        amountRow(tr("before"), total, 0, c.currency),
        amountRow(tr("after"), after, 1, c.currency),
      ],
      1
    )
    return reply
  }

  reply.text = tr("total", { scope, name, amount: money(total, c.currency) })
  if (parsed.asksBillingCharge) reply.text += " " + tr("payment")
  const [before, after] = periods.map(price)
  const delta =
    before && after && periods.every((p) => p.coverage.additive)
      ? costDelta(before, after)
      : null
  if (before?.total && after?.total && delta) {
    reply.chart = chart(
      tr("chart", { name }),
      [
        amountRow(periodsNames[0], before.total, 0, c.currency),
        amountRow(periodsNames[1], after.total, 1, c.currency),
      ],
      index
    )
  }
  if (reply.model)
    reply.followUps = [
      period === "current" ? tr("askPrevious") : tr("askTotal"),
      tr("askSavings"),
    ]
  else
    reply.followUps = window
      ? [tr("askDrivers"), tr("askRank")]
      : [tr("askCoverage"), tr("askOverallSavings")]
  return reply
}
