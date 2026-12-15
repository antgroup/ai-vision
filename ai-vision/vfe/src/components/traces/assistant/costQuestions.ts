import {
  formatDecimalAmount,
  multiplyDecimalStrings,
} from "../../../features/model-pricing/currency.ts"
import { pricingFailureReasons } from "../../../features/model-pricing/presentation.ts"
import {
  modelMention,
  outOfRange,
  type AggregateReply,
  type Translate,
} from "./aggregateTypes.ts"
import { costDelta, scaledCosts, type CostAnalysis } from "./costAnalysis.ts"
import type { Datum } from "./plot.ts"

type Period = CostAnalysis["periods"][number]
type Model = Period["models"][number]
type Format = (amount: string) => { amount: string | null; currency: string }

const prior =
  /上(?:一|个|一个)?(?:期|时段|周期|时间段)|前一时段|前期|前の期間|前回|直前|\b(previous|last|prior|before)\b/i
const current =
  /本期|当前|这(?:个|一)?时段|今期|今回|現在|\b(current|now|this)\b/i
const change =
  /增长|增[量加幅]|[环相对]比|变[化动]|涨|降[低幅]|比较|对比|比上|比前|相差|多了|差[额异]|変化|増|前期比|比較|差額|変わ|変動|chang|increas|grew|growth|rise|rose|more than|compar|differe|versus|\bvs\b/i
const down = /降|减少|节约了|少了|減少|下が|decreas|drop|declin|fell|less than/i
const refers =
  /它|该模型|这个模型|那个模型|其中|该项|これ|それ|そのモデル|\b(it|its|that model|this model|that one)\b/i
const why =
  /为什么|为何|原因|なぜ|理由|why|drove|driver|contribut|贡献|拉动|推动/i
const coverage = /覆盖|已知|计价率|判明|カバー|coverage|known costs/i
const gaps =
  /[缺漏]|未知|[没未][^。！？?]{0,16}[价費]|定价|配置|不明|未設定|未計上|unpriced|unknown|un[- ]?priced|missing|no pric|not priced/i
const rank =
  /[哪各按]个?模型|哪些模型|分模型|排行|排名|最多|最大|最贵|最高|大头|最も|モデル別|どのモデル|高いモデル|最大のモデル|models\b|by model|which model|expensive|most|highest|\brank|breakdown|\btop\b/i
const cut =
  /节省|省多少|节约|如果|假[设如]|削减|缩减|砍|削減|節約|\b(save|saved|savings|cut|if|reduce)\b/i
const spend =
  /费用|多少钱|开销|花[了费]|账单|成本|总额|費用|いくら|料金|コスト|課金|cost|spend|spent|price|bill|how much/i

function intent(q: string, previous?: AggregateReply) {
  if (cut.test(q) || (down.test(q) && q.includes("%"))) return "savings"
  if (gaps.test(q)) return "gaps"
  if (coverage.test(q)) return "coverage"
  if (why.test(q) && !change.test(q) && previous?.topic === "gaps")
    return "gaps"
  if (why.test(q)) return "drivers"
  if (change.test(q) || down.test(q)) return rank.test(q) ? "drivers" : "change"
  if (rank.test(q)) return "rank"
  if (spend.test(q)) return "total"
  if (prior.test(q) || current.test(q) || refers.test(q)) {
    if (
      !refers.test(q) &&
      previous &&
      ["coverage", "gaps", "rank"].includes(previous.topic)
    )
      return previous.topic
    return "total"
  }
}

function compareAmounts(a: string, b: string) {
  const { left, right } = scaledCosts(a, b)
  return left === right ? 0 : left > right ? -1 : 1
}

// The validated group counts exhaust the window. An absent model has
// no calls in that window. A present model with a missing cost is unknown.
function drivers(before: Period, after: Period, decrease: boolean) {
  const models = (p: Period) => new Map(p.models.map((m) => [m.label, m]))
  const a = models(before),
    b = models(after)
  const rows = []
  for (const label of new Set([...a.keys(), ...b.keys()])) {
    const old = a.get(label),
      now = b.get(label)
    const delta = costDelta(
      old ? old.price! : { ...before, total: "0" },
      now ? now.price! : { ...after, total: "0" }
    )
    if (delta?.sign === (decrease ? "−" : "+"))
      rows.push({
        label,
        amount: delta.amount,
        before: old?.calls ?? 0,
        after: now?.calls ?? 0,
      })
  }
  return rows.sort((a, b) => compareAmounts(a.amount, b.amount))[0]
}

function comparable(p: Period) {
  return (
    p.total !== null &&
    p.coverage.currency === "USD" &&
    p.models.every(
      ({ price }) =>
        price && price.total !== null && price.coverage.currency === "USD"
    )
  )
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
  const money = (amount: string) => {
    const shown = format(amount)
    return shown.amount === null
      ? "USD " + amount
      : shown.currency + " " + shown.amount
  }
  const amountRow = (label: string, amount: string, i: number): Datum => ({
    label,
    value: Number(amount),
    display: money(amount),
    tick: String(i + 1),
  })
  const { periods } = result
  const window = result.kind === "window"
  const labels = periods.flatMap((p) => p.models.map((m) => m.label))
  const mentioned = modelMention(question, labels)
  const q = (
    mentioned
      ? question.toLowerCase().replaceAll(mentioned.toLowerCase(), " ")
      : question
  ).replaceAll("％", "%")
  const topic = intent(q, previous) ?? (mentioned ? "total" : "unsupported")
  const refuse = (key: string): AggregateReply => ({
    topic,
    supported: false,
    text: tr(key),
    followUps: [tr("askTotal"), tr("askCoverage")],
  })
  if (
    outOfRange(question, mentioned) ||
    topic === "unsupported" ||
    (topic !== "coverage" && /占比|割合/.test(q)) ||
    /当前页|本页|每[个次日小时]|按[天日周小时用户]|增幅最大|本ページ|this page|per trace|per session|budget|share of|输入|输出|平均|单价|预测|耗时|失败|错误|趋势|最[少低]|エラー|推移|単価|平均|時間別|cheapest|lowest|trend|average|daily|hourly|per (call|token|user)|by (user|day|hour)|latency|error|failed|forecast|input|output/i.test(
      q
    )
  )
    return refuse("unsupported")
  if (
    mentioned === null ||
    (window && refers.test(q) && !previous?.model && !mentioned)
  )
    return refuse("target")

  const compare = topic === "drivers" || topic === "change"
  const overall =
    /全[部体]|合计|总费用|总成本|合計|総費用|overall|total|all models/i.test(q)
  const inherit =
    refers.test(q) ||
    (!overall &&
      !rank.test(q) &&
      (compare || topic === "savings" || prior.test(q) || current.test(q)))
  let model = mentioned ?? (inherit ? previous?.model : undefined)
  if (!window && (compare || prior.test(q) || rank.test(q) || model))
    return refuse("scope")
  const period =
    !compare &&
    (prior.test(q) ||
      (!current.test(q) && inherit && previous?.period === "previous"))
      ? "previous"
      : "current"
  const index = period === "previous" ? 0 : periods.length - 1
  const selected = periods[index]
  if (topic === "savings" && rank.test(q) && !model && !overall) {
    if (!comparable(selected)) return refuse("incomplete")
    const first = selected.models[0]
    if (
      !first?.label ||
      !/最贵|最高|花费最多|最も高|most expensive|highest spend/i.test(q)
    )
      return refuse("target")
    model = first.label
  }
  const scope = window
    ? t("traceAssistant.period." + period)
    : t("traceAssistant.cost." + result.kind)
  const name = model ?? tr("amounts")
  const label = (m: Pick<Model, "label">) =>
    m.label ?? t("traceAssistant.window.unknownModel")
  const reply: AggregateReply = {
    topic,
    model,
    period,
    supported: true,
    text: "",
  }
  const periodsNames = [
    t("traceAssistant.period.previous"),
    t("traceAssistant.period.current"),
  ]
  const price = (p: Period) =>
    model ? p.models.find((m) => m.label === model)?.price : p
  const measurement = price(selected)
  if (!measurement)
    return { ...refuse("target"), text: tr("absent", { scope }) }
  const { coverage: c, total } = measurement
  if (!c.billableCalls)
    return { ...refuse("unsupported"), text: t("traceAssistant.cost.empty") }
  if (!selected.coverage.additive || !c.additive)
    return { ...refuse("incomplete"), text: t("traceAssistant.cost.overlap") }

  if (
    topic === "coverage" ||
    topic === "gaps" ||
    total === null ||
    c.currency !== "USD"
  ) {
    const percent = (value: number) =>
      value.toLocaleString(locale, { maximumFractionDigits: 2 }) + "%"
    const sentences = [
      tr("coverage", {
        scope,
        name: model ?? tr("all"),
        known: c.knownCostCalls,
        total: c.billableCalls,
        percent: percent((100 * c.knownCostCalls) / c.billableCalls),
      }),
    ]
    if (topic !== "coverage" && topic !== "gaps") {
      reply.supported = false
      sentences.push(tr("incomplete"))
    }
    if (total === null || c.currency !== "USD") {
      sentences.push(
        c.knownCostCalls && c.knownSubtotal && c.currency === "USD"
          ? tr("subtotal", { amount: money(c.knownSubtotal) })
          : tr("unknown")
      )
      const reasons = pricingFailureReasons(c.unknownReasons)
      const details = reasons
        .filter(({ code }) =>
          [
            "price_not_configured",
            "price_not_effective",
            "price_bucket_missing",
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
    const missing = model
      ? []
      : selected.models.slice(0, 5).filter((m) => m.missing)
    if (missing.length) {
      const first = missing[0]
      sentences.push(
        tr("missing", { model: label(first), calls: first.missing })
      )
      // An example of missing coverage is not the subject of a total.
      if (topic === "gaps" && missing.length === 1)
        reply.model = first.label ?? undefined
      reply.chart = chart(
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
      !reply.chart &&
      window &&
      !model &&
      periods.every((p) => p.percent !== null && p.coverage.additive)
    ) {
      reply.chart = chart(
        t("traceAssistant.cost.coverage"),
        periods.map((p, i) => ({
          label: periodsNames[i],
          tick: String(i + 1),
          value: p.percent!,
          display: percent(p.percent!),
        })),
        index
      )
    }
    reply.text = sentences.join(" ")
    reply.followUps =
      !c.unknownCalls && total !== null
        ? [tr("askTotal")]
        : window && !model && topic !== "gaps"
          ? [tr("askGaps")]
          : []
    return reply
  }

  if (topic === "savings") {
    const rates = [...q.matchAll(/(\d+(?:\.\d+)?)\s*%/g)]
    if (
      rates.length !== 1 ||
      !/^\d{1,3}$/.test(rates[0][1]) ||
      /[-.]\s*\d+\s*%|增加|多用|减少到|降至|減らさず|increase|more|double|to\s+\d+%/i.test(
        q
      )
    )
      return refuse("reduction")
    const rate = Number(rates[0][1])
    if (rate < 1 || rate > 100) return refuse("reduction")
    const multiply = (n: number) =>
      multiplyDecimalStrings(total, (n / 100).toFixed(2))!
    const percent = rate + "%",
      saved = multiply(rate),
      after = multiply(100 - rate)
    reply.text = tr("savings", {
      name,
      scope,
      amount: money(total),
      saved: money(saved),
      percent,
    })
    reply.chart = chart(
      tr("estimate", { percent }),
      [amountRow(tr("before"), total, 0), amountRow(tr("after"), after, 1)],
      1
    )
    return reply
  }

  if (topic === "rank" && !model) {
    if (!comparable(selected)) return refuse("incomplete")
    const ranked = selected.models
      .slice(0, 5)
      .map((m) => ({ ...m, amount: m.price!.total! }))
    const first = ranked[0]
    reply.text = tr("rank", {
      scope,
      model: label(first),
      amount: money(first.amount),
    })
    reply.model = first.label ?? undefined
    reply.chart = chart(
      tr("models", { scope }),
      ranked.map((m, i) => amountRow(label(m), m.amount, i))
    )
  } else if (topic === "drivers" && !model) {
    if (!periods.every(comparable)) return refuse("incomplete")
    const decrease =
      down.test(q) || (!change.test(q) && result.delta?.sign === "−")
    const driver = drivers(periods[0], periods[1], decrease)
    if (!driver) return { ...reply, text: tr(decrease ? "noFall" : "noRise") }
    reply.model = driver.label ?? undefined
    reply.text =
      tr(decrease ? "fall" : "rise", {
        model: label(driver),
        amount: money(driver.amount),
      }) +
      " " +
      tr("calls", { before: driver.before, after: driver.after })
    const amounts = periods.map(
      (p) => p.models.find((m) => m.label === driver.label)?.price?.total ?? "0"
    )
    reply.chart = chart(
      tr("chart", { name: label(driver) }),
      amounts.map((value, i) => amountRow(periodsNames[i], value, i)),
      1
    )
  } else {
    reply.text = tr("total", { scope, name, amount: money(total) })
    const [before, after] = periods.map(price)
    const delta =
      before && after && periods.every((p) => p.coverage.additive)
        ? costDelta(before, after)
        : null
    if (compare && !delta) return refuse("incomplete")
    if (before?.total && after?.total && delta) {
      reply.chart = chart(
        tr("chart", { name }),
        [
          amountRow(periodsNames[0], before.total, 0),
          amountRow(periodsNames[1], after.total, 1),
        ],
        index
      )
      if (compare) {
        const { left, right } = scaledCosts(before.total, after.total)
        const diff = right > left ? right - left : left - right
        const hundredths = left && (diff * 10000n + left / 2n) / left
        const percent =
          delta.sign +
          (hundredths / 100n).toString() +
          "." +
          (hundredths % 100n).toString().padStart(2, "0") +
          "%"
        reply.text =
          tr("change", {
            name,
            before: money(before.total),
            after: money(after.total),
            delta: delta.sign + money(delta.amount),
          }) +
          " " +
          (left ? tr("changePct", { percent }) : tr("noBase"))
        if (topic === "drivers")
          reply.text +=
            " " +
            tr("calls", {
              before: before.coverage.billableCalls,
              after: after.coverage.billableCalls,
            })
      }
    }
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
