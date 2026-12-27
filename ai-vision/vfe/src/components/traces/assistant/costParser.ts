import {
  maskModelInText,
  nonModelHyphenated,
  relativeRank,
  superlative,
  type CostRankMode,
  type GrowthDirection,
} from "./aggregateTypes.ts"

export type SpendIntent = "measurement" | "cost" | "payment" | "unknown"

export type CostScope =
  | "all_models"
  | "ranked_model"
  | "previous_model"
  | "named_model"
  | "implicit"
  | "ambiguous"

export type CostMeasure =
  | "total_spend"
  | "spend_change"
  | "current_spend"
  | "coverage"
  | "gaps"
  | "usage_scenario"
  | "none"

export type ChangeDirection = "increase" | "decrease" | "undirected" | "none"

export type CostBasis = "monetary" | "percentage" | "none"

export type UsageMode = "hypothetical" | "observed_premise" | "none"

export type ScenarioKind = "reduceBy" | "reduceTo" | "increaseBy"

export type ScenarioPlan = {
  kind: ScenarioKind
  bps: number
  percentText: string
}

export type RankRequest = {
  mode: CostRankMode
  growthDirection?: GrowthDirection
}

export type UsageClauseKind = "hypothetical" | "historical_premise" | "none"

export type ParsedUsageClause = {
  kind: UsageClauseKind
  plan: ScenarioPlan | null
  /** True when the question explicitly frames a hypothetical usage/savings simulation, even if bounds or phrasing are invalid. */
  hasHypotheticalFrame: boolean
  /** True when a hypothetical frame asks about savings, billing pay, or usage scaling that must stay on the local Cost path. */
  routesToCost: boolean
  /** True when a historical/observed question mentions usage as an unverified premise. */
  hasUsagePremise: boolean
  /** True when the matched usage-scaling clause itself specifies an all-models population (e.g. "overall usage", "usage across all models"). */
  allModelsInClause: boolean
}

export type ParsedCostIntent = {
  /** Authoritative local billing route shared by Q&A routing (costIntent.ts) and Cost answering (costQuestions.ts). */
  billingRoute: SpendIntent
  /** True whenever Q&A must keep this question on the local Cost path with zero model requests. */
  routesToCost: boolean
  /** True when the question asks in terms of charges, bills, or payments so recorded spend replies distinguish from an actual account debit. */
  asksBillingCharge: boolean

  // Orthogonal semantic fields
  scope: CostScope
  measure: CostMeasure
  direction: ChangeDirection
  basis: CostBasis
  usageMode: UsageMode
  ranking: RankRequest | null
  modeSwitch: RankRequest | null
  ambiguousRanking: boolean

  // Supporting signals derived from the same parse
  coverage: boolean
  gaps: boolean
  asksWhy: boolean
  asksBillingPay: boolean
  priorPeriod: boolean
  currentPeriod: boolean
  refersPrevious: boolean
  /** True only when population scope is explicitly all-models (never triggered by a measure modifier like "total spend" on a single/ranked model). */
  overallScope: boolean
  explicitAllModels: boolean
  hasTotalModifier: boolean
  mentionsUsage: boolean
  asksChange: boolean
  hasRelative: boolean
  hasFastestGrowth: boolean
  hasCurrentSpend: boolean
  rankedTarget: boolean
  usageClause: ParsedUsageClause
  /** Question text with any matched usage-scenario clause masked out so target/ranking cues do not collide with the scenario verb or percentage. */
  targetText: string
  /** Resolved model ID populated by enrichCostIntent() after model matching, without re-parsing. */
  resolvedModel?: string
  /** Masked question text (matched model ID removed) populated by enrichCostIntent(). */
  maskedQuestion?: string
}

// ============================================================================
// 1. Authoritative Chinese & multilingual spend/payment/measurement classifier
// ============================================================================

// A billing period ("in the last 24 hours") or a billed item ("on input
// tokens") doesn't say what was spent. Only exempt explicit measurements.
const englishTokens = "(?:(?:input|output|reasoning) )?tokens?"
const spendUnit = `(?:time|duration|hours?|minutes?|seconds?|milliseconds?|ms|${englishTokens})`
const measuredSpend = new RegExp(
  [
    `\\bhow (?:long|(?:many|much) (?:[a-z]+ )?${spendUnit})\\b`,
    `\\b${spendUnit} (?:(?:was|were|is|are|been) )?spent\\b`,
    `\\b(?:spend(?:ing)?|spent) (?:(?:the most|the least|more|less|fewer) |\\d+(?:\\.\\d+)?\\s*)?${spendUnit}\\b`,
  ].join("|"),
  "i"
)

const numeral =
  /[零〇一二两三四五六七八九十百千万亿]+(?:几[十百千万亿]?)?|\d+(?:,\d{3})*(?:\.\d+)?[百千万亿k]?/i
const count = `(?:多长|半|点|这么多|那么多|好多|不少|上[百千万亿]|(?:多少|好几|几|数)[十百千万亿k]?|${numeral.source})多?`
const leadingCount = new RegExp(`^${count}`, "i")
const duration = /^(?:时间|多久|(?:个[半多]?)?(?:毫秒|秒|分钟|小时|钟头|星期))/
const tokenCount = new RegExp(
  `^[个枚]?(?:输入(?:和?输出)?|输出|推理|模型|总|缓存(?:命中|读取|写入)?)?(?:${englishTokens}\\b|令牌|词元)`,
  "i"
)
// A token unit can qualify a charge (Token 的调用费). Only inspect the
// adjacent noun, keeping verbs like 耗费 and 费时 out of the fee match.
const tokenCharge =
  /^的?(?:金额|款|钱(?!包)|(?:[a-z]+\s*)?\p{Script=Han}{0,3}(?<![免浪耗消])费(?![时力了]|接口|模块))/iu
const otherCount =
  /^(?:天|个[半多]?月|次|笔|条|元素|元数据|分(?!钱)|[个枚]?(?:百分点|积分|配额|字节|[kmgt]?b\b)|%)/i

const payment = /实际付款?|付款|实付|扣款|扣费/
const account = /账户|余额/
const transfer = `${payment.source}|支付|付[了钱]|(?<debit>(?<!折)扣[除减掉]?)`
const spending = "花费|花了|耗资|收费|折合"
const amountQuestion =
  /(?:^|:|请问|实际|总共|它的|调用的?)(?:总|合计|结算|消费)?金额/m
const qualifiers =
  "(?:金额|是不是|是否|[了的是为约近要:]|大约|大概|超过|不到|一共|总共|整整)*"
const action = `(?:(?<payment>${transfer})|${spending}|${amountQuestion.source})${qualifiers}`
const actions = new RegExp(action, "gm")
const beforeAmount = new RegExp(action + "$")
const currency = "人民币|[美欧日]元|美金|美分|港币|USD|RMB|CNY"
const currencyUnit = `${currency}|[个块分角毛]?钱(?!包)|[元块毛角]`
const amounts = new RegExp(
  `(?:([¥$]|${currency})\\s*)?(${count})` +
    `(?:\\s*(?:(${currencyUnit})|\\(\\s*(${currencyUnit})\\s*\\)))?`,
  "gi"
)

// 个 alone cannot distinguish 个钱 from 个字符. 元 and 块 can also start
// non-monetary units such as 二元组 and 两块 GPU.
const countedNoun =
  /^(?:个(?:字符|商品)|元(?:素|数据|组|特征|索引|运算|分类|表达式)|块(?:[a-z]|磁盘|显卡|硬盘|显存|内存))/i

// Bare 元 or 块 needs a price context when it could mean a count.
function moneyUnit(
  unit: string,
  countText: string,
  after: string,
  context: boolean
) {
  if (countedNoun.test(unit + after)) return false
  if (unit === "元")
    return context || !/^[一二三四五六七八九几点]$/.test(countText)
  return unit.length > 1 || unit === "钱" || context
}

// An integer $1 can be a shell parameter or regex capture, even in a
// question about a payment API. Require a price or a direct spending verb.
function dollarAction(before: string, after: string, debit: boolean) {
  if (debit) return true
  const verb = before.match(beforeAmount)
  if (!verb) return false
  return !verb.groups?.debit || /^[吗呢]?$/.test(after)
}

function standaloneAmount(before: string, unit: string, after: string) {
  if (!/^(?:合计|一共|总共|共)?$/.test(before)) return false
  // 两块五 and 两块半 can stand alone. 两块 5GB still has a unit after the digit.
  const rest =
    unit === "块" ? after.replace(/^[半一二三四五六七八九0-9]/, "") : after
  return /^(?:$|左右|还是|是?从|以[上下]|[了呢吗吧啊呀对够整钱多])/.test(rest)
}

function isMoney(match: RegExpExecArray, paid: boolean) {
  const [text, prefix, number, bareUnit, parenthesizedUnit] = match
  const unit = bareUnit ?? parenthesizedUnit
  if (!prefix && !unit) return false
  const { input, index } = match
  const before = input.slice(input.lastIndexOf("\n", index) + 1, index)
  const after = input.slice(index + text.length).split("\n", 1)[0]
  if (standaloneAmount(before, unit, after)) return true
  if (prefix)
    return (
      prefix !== "$" ||
      number.includes(".") ||
      dollarAction(before, after, paid && account.test(input))
    )
  const context = paid || beforeAmount.test(before)
  return moneyUnit(unit, number, after, context)
}

function asksAmount(act: string, quantity: string, unit: string) {
  if (act.endsWith("付钱")) return true
  if (act.startsWith("花费") && !quantity) return true
  if (payment.test(act)) return !!quantity || /^[吗呢]$/.test(unit)
  if (quantity === "多少")
    return /^(?:$|来着|左右|[呢吗吧啊呀对才算合够能可要还都这:])/.test(unit)
  return (
    !!quantity && !act.includes("金额") && /^[呢吗吧啊呀对]{0,2}$/.test(unit)
  )
}

function compact(text: string) {
  // Keep the boundary in both 多少 Token and 多少 请给出明细.
  return text.replace(/\s+/g, " ").replace(/(?<![a-z]|多少) /gi, "")
}

function followingUnit(suffix: string) {
  // A unit can span lines or be enclosed in parentheses after NFKC.
  const rest = suffix.trimStart()
  const text = rest.includes("\n") ? compact(rest) : rest
  const end = text.startsWith("(") ? text.indexOf(")") : -1
  if (end < 0) return text
  // Keep any fee noun after the closing parenthesis separate from the unit.
  return text.slice(1, end).trim() + " " + text.slice(end + 1)
}

function actionIntent(match: RegExpExecArray): SpendIntent {
  const act = match[0]
  const tail = match.input.slice(match.index + act.length).trimStart()
  const quantity = tail.match(leadingCount)?.[0] ?? ""
  const suffix = tail.slice(quantity.length)
  const unit = followingUnit(suffix)
  const tokens = unit.match(tokenCount)?.[0]
  if (tokens)
    return tokenCharge.test(unit.slice(tokens.length).trimStart())
      ? "cost"
      : "measurement"
  if (duration.test(unit)) return "measurement"
  if (quantity && otherCount.test(unit)) return "measurement"
  if (tokenCharge.test(unit)) return "cost"
  if (match.groups?.debit) {
    if (!account.test(match.input)) return "unknown"
    // A balance deduction asks for money unless the unit identifies a count.
    if (quantity === "多少")
      return countedNoun.test(unit) ? "measurement" : "cost"
  }
  // Only a recognized unit can continue an amount question across whitespace.
  const attached = suffix.split(/\s/, 1)[0]
  return asksAmount(act, quantity, attached) ? "cost" : "unknown"
}

// A bare verb in a field name such as 支付接口 is not a payment.
function paymentAction(match: RegExpExecArray, kind: SpendIntent) {
  const verb = match.groups?.payment
  if (!verb) return false
  if (match[0] !== verb || kind === "cost" || account.test(match.input))
    return true
  const tail = match.input.slice(match.index + verb.length).trimStart()
  return !tail || tail.search(amounts) === 0
}

// A transfer verb alone might describe a deduction of tokens or records.
// Collect evidence for a payment and for money independently of word order.
function clauseEvidence(clause: string) {
  let measured = false
  let paid = false
  let money = false
  for (const match of clause.matchAll(actions)) {
    const kind = actionIntent(match)
    if (kind === "measurement") measured = true
    else if (paymentAction(match, kind)) paid = true
    if (kind === "cost") money = true
  }
  if (Array.from(clause.matchAll(amounts)).some((m) => isMoney(m, paid))) {
    money = true
    // A trace total cannot establish the amount of a business record.
    if (clause.includes("金额") && !amountQuestion.test(clause)) paid = true
  }
  return { measured, paid, money }
}

function chineseIntent(question: string): SpendIntent {
  if (!/\p{Script=Han}/u.test(question)) return "unknown"
  const text = question.normalize("NFKC").split(/\r?\n/).map(compact).join("\n")
  // Preserve decimal points and thousands separators in 1,000.50.
  const clauses = text
    .split(/[。!?;]|(?<!\d),|,(?!\d{3}(?!\d))|\.(?!\d)/)
    .map(clauseEvidence)
  if (clauses.some((c) => c.money))
    return clauses.some((c) => c.paid) ? "payment" : "cost"
  return clauses.some((c) => c.measured) ? "measurement" : "unknown"
}

// Mask non-billing idioms and technical service/operational names before
// evaluating active/passive billing verbs (charge/charged/bill/billed/pay/paid).
const enNonBillingIdioms =
  /\b(?:in|take|took|taking|put)\s+charge\b|\bfree\s+of\s+charge\b|\b(?:battery|phone|laptop|device|tablet|watch|car|vehicle|ev|headphones?|earbuds?|controller|power\s*bank|capacitor|cell)\b[^?.!]{0,24}\bcharg(?:e|es|ed|ing)\b|\bcharg(?:e|es|ed|ing)\b[^?.!]{0,24}\b(?:battery|phone|laptop|device|tablet|watch|car|vehicle|ev|headphones?|earbuds?|controller|power\s*bank|capacitor|cell)\b|\b(?:electric(?:al)?|positive|negative|static|net|surface|ion)\s+charges?\b|\bcharge\s+(?:level|state|cycle|capacity|density|carrier)\b|\bcharged\s+with\b|\bcharg(?:e|es|ed|ing)\s+(?:ahead|forward)\b|\b(?:(?:the|a|this|that|our|my|their|credit\s+card|card|stripe|api)\s+)?(?:billing|charge|payment)(?:\s+(?:check|step|sync|hook|validation|verification))?\s+(?:(?:is|was|are|were|been)\s+)?(?:fail(?:ed|s|ing)?|succeed(?:ed|s|ing)?|timed?\s+out|error(?:ed)?|crash(?:ed|es|ing)?|declin(?:ed|es)|reject(?:ed|s)|pend(?:ing|ed)|retri(?:ed|es)|process(?:ed|ing)?|complet(?:ed|es))\b|\bbill\s+of\s+(?:materials|lading|rights|sale|health|exchange)\b|\bpay(?:ing|s)?\s+attention\b|\bpaid\s+attention\b|\bpay(?:ing|s)?\s+off\b|\bpaid\s+off\b|\b(?:billing|charge|payment)[-_ ]?(?:api|service|endpoint|module|webhook|worker|job|task|error|failure|exception|timeout|bug|issue|crash|outage|handler|flow|pipeline|system|status|code)s?\b/gi

const cjkNonBillingIdioms =
  /(?:課金|請求|支払[い]?|決済)\s*(?:API|サービス|エンドポイント|モジュール|システム|エラー|障害|失敗|タイムアウト|処理|Webhook)|(?:计费|收费|扣费|账单|支付|付款)\s*(?:API|接口|服务|模块|系统|报错|失败|错误|超时|异常)/gi

// Single source of truth for English change/rate stems so level-based
// currentSpendPattern stays structurally disjoint from every change noun.
const enIncreaseStem =
  "increas\\w*|grew|growth|grow(?:s|ing)?|ris(?:e|es|en|ing)|rose|jump\\w*|surg\\w*|spik\\w*|gain\\w*"
const enDecreaseStem =
  "decreas\\w*|drop\\w*|declin\\w*|fell|fall\\w*|reduc\\w*|cut\\w*|lower\\w*|shrink\\w*|shrank"
const enUndirectedStem =
  "chang\\w*|movement|swing\\w*|shift\\w*|differenc\\w*|delta|varianc\\w*|fluctuat\\w*"

const enDirectCostKeywords = new RegExp(
  `\\b(?:cost(?:s|ing)?|prices?|pricing|(?:not(?:\\s+yet)?|aren['’]t|isn['’]t|un[- ]?)\\s*priced|expensive|savings|save money|money spent|dollars?|monetary\\s+(?:${enIncreaseStem}|${enDecreaseStem}|${enUndirectedStem})|usd|cny|jpy|eur)\\b`,
  "i"
)

const enBillNounOrVerb =
  /\b(?<![a-z0-9_-])(?:bills?|billed|billing)(?![a-z0-9_-])\b/i

// Active & passive English billing verbs for charge / bill / pay.
const enActivePassiveBillingVerb = new RegExp(
  [
    `\\bhow\\s+much\\b[^?.!]*\\b(?:(?:over)?charg(?:e|es|ed|ing)|bill(?:s|ed|ing)?|pay(?:s|ing)?|paid)\\b`,
    `\\b(?:what|which)\\b[^?.!]*\\b(?:(?:over)?charg(?:e|es|ed|ing)|bill(?:s|ed|ing)?|pay(?:s|ing)?|paid)\\b`,
    `\\b(?:were|was|are|is|did|do|does|will|would|can|could|have|has|had|got|get)\\b[^?.!]{0,40}\\b(?:(?:over)?charg(?:e|ed|ing)|bill(?:ed|ing)|pay(?:ing)?|paid)\\b`,
    `\\b(?:over)?charg(?:e|es|ed|ing)\\s+(?:us|me|you|them|for\\b|per\\b|\\$|\\d)`,
    `\\b(?:amount|total|sum|fee|fees)\\s+(?:charged|billed|paid)\\b`,
    `\\b(?:charged|billed|paid)\\s+(?:amount|total|fee|fees|for\\b|\\$|\\d)`,
    `\\b(?:total|model|api|token|usage|trace|session|provider|vendor|extra|additional|hidden|unknown|missing|known|reported|estimated|actual|final|monthly|daily|any|the|our|my|their|these|those|this)\\s+charges?\\b`,
    `\\bcharges?\\s+(?:for|on|of|in|from|per|were|was|are|is|total|amount|breakdown|summary|increase|decrease|change|drop|rise|spike)\\b`,
  ].join("|"),
  "i"
)

const enBillingPayPattern =
  /\bhow\s+much\b[^?.!]*\b(?:pay|paid|paying|charg(?:e|es|ed|ing)|bill(?:s|ed|ing)?)\b|\b(?:what\b[^?.!]*|will|would|did|do|can|could|were|was|are|have|has)\s+(?:we|i|they)\s+(?:be(?:ing)?\s+)?(?:pay|paid|paying|charg(?:e|ed|ing)|bill(?:ed|ing))\b/i

const cjkCostKeywords =
  /费用|成本|总额|价格|定价|计费|计价|缺价|单价|账单|多少钱|省多少钱|最贵|开销|人民币|(?:美|欧|日)元|[能可]省多少|費用|料金|価格|単価|未計上|コスト|課金|いくら|何円|請求(?:額|金額|され|された)|支払(?:い)?金額|支払った(?:金額|費用|額)|(?:どのくらい|どれくらい)(?:請求|支払|払|課金)|増加額|減少額/i

const zhFeeQuestionPattern =
  /花钱|(?:怎么|如何|按什么|是否)收费|收费(?:吗|标准)|被收了多少(?:钱|费)?(?!\s*[条个件次份笔])|收了(?:我们|我)多少钱?|(?:^|[\s\p{P}])(?:总|合计|结算|消费)?金额[呢啊呀吗]?[？?]/u

const cjkBillingChargePattern =
  /账单|(?:怎么|如何|按什么|是否)收费|收费(?:多少|吗|标准)|收了(?:我们|我)?多少(?:费用|费|钱)(?![时力了]|接口|模块)|收了(?:我们|我)多少(?!\s*[条个件次份笔包])|被收了(?:我们|我)?多少(?:费用|费|钱)?(?!\s*[条个件次份笔包])|(?:被)?扣(?:除|减|掉)?了?(?:我们|我)?多少(?:费用|费|钱)(?![时力了]|接口|模块)|(?:被)?扣费(?:了)?多少|請求(?:額|金額|され|された|は|が)|課金(?:額|され|された)|支払(?:い)?金額|支払った(?:金額|費用|額)|(?:いくら|どのくらい|どれくらい)(?:払|支払|請求|課金)/i

function classifyBillingRoute(
  question: string,
  usageClause: ParsedUsageClause,
  enSanitized: string,
  asksBillingPay: boolean
): {
  billingRoute: SpendIntent
  asksBillingPay: boolean
  asksBillingCharge: boolean
} {
  const cjkSanitized = question.replace(cjkNonBillingIdioms, " ")
  const enChargeOrBill =
    enBillNounOrVerb.test(enSanitized) ||
    enActivePassiveBillingVerb.test(enSanitized)
  const asksBillingCharge =
    enChargeOrBill || cjkBillingChargePattern.test(cjkSanitized)

  const zh = chineseIntent(cjkSanitized)
  if (zh === "payment" || zh === "cost") {
    return { billingRoute: zh, asksBillingPay, asksBillingCharge }
  }
  if (usageClause.routesToCost || asksBillingPay) {
    return { billingRoute: "cost", asksBillingPay, asksBillingCharge }
  }
  if (
    cjkCostKeywords.test(cjkSanitized) ||
    zhFeeQuestionPattern.test(cjkSanitized)
  ) {
    return { billingRoute: "cost", asksBillingPay, asksBillingCharge }
  }
  if (enDirectCostKeywords.test(enSanitized) || asksBillingCharge) {
    return { billingRoute: "cost", asksBillingPay, asksBillingCharge }
  }
  if (/\b(?:spend(?:ing)?|spent)\b/i.test(enSanitized)) {
    const compactEn = enSanitized.replace(/\s+/g, " ")
    if (!measuredSpend.test(compactEn)) {
      return { billingRoute: "cost", asksBillingPay, asksBillingCharge }
    }
    return { billingRoute: "measurement", asksBillingPay, asksBillingCharge }
  }
  if (measuredSpend.test(enSanitized.replace(/\s+/g, " "))) {
    return { billingRoute: "measurement", asksBillingPay, asksBillingCharge }
  }
  return { billingRoute: zh, asksBillingPay, asksBillingCharge }
}

// ============================================================================
// 2. Orthogonal scope, measure, direction, basis, and usage-modality patterns
// ============================================================================

// Boundary-safe model noun matcher so identifier tokens like "model-a" or
// "model-c" never trigger single-model ranking selectors before model masking.
const standaloneModelWords =
  /模型|モデル|(?<![a-z0-9_/@:-])\b(?:models?|llms?)\b(?![-/_:@][a-z0-9])/i

function byStandaloneModel(text: string): boolean {
  return (
    standaloneModelWords.test(text) &&
    (superlative.test(text) ||
      /哪(?:个|些)模型|(?:[各每]个?|按|分)模型|排行|排名|分布|モデル別|どのモデル|大きいモデル|各モデル|\b(?:(?:which|each|by|across|per)\s+(?:models?|llms?)|rank\w*|breakdown)\b/i.test(
        text
      ))
  )
}

const priorPattern =
  /上(?:一|个|一个)?(?:期|时段|周期|时间段)|前一时段|前期|前の期間|前回|直前|(?<![a-z0-9_/@:-])\b(?:previous|last|prior|before)\b(?![-/_:@][a-z0-9])/i
const currentPattern =
  /本期|当前|这(?:个|一)?时段|今期|今回|現在|(?<![a-z0-9_/@:-])\b(?:current|now|this\s+(?:period|window|range|time))\b(?![-/_:@][a-z0-9])/i
const refersPattern =
  /它|该模型|这个模型|那个模型|其中|该项|これ|それ|そのモデル|(?<![a-z0-9_/@:-])\b(?:it|its|that model|this model|that one)\b(?![-/_:@][a-z0-9])/i

function hasSyntacticModelToken(text: string): boolean {
  const cleaned = text.replace(nonModelHyphenated, " ")
  return (
    /\b[a-z]+\d[a-z0-9._-]*\b/i.test(cleaned) ||
    /\b\d+(?:\.\d+)?[-/_:][a-z][a-z0-9._:/-]*\b/i.test(cleaned) ||
    /\b[a-z][a-z0-9]*[/_:-][a-z0-9][a-z0-9._:/-]*\b/i.test(cleaned)
  )
}

// Explicit all-models population scope vs summary/total measure modifiers.
// "total" / "总" / "合計" modify the measure (e.g. "highest total spend growth
// percentage" or "model-c's actual total cost change") and only imply
// all-models scope when NO single-model target or ranking selector is present.
const explicitAllModelsPattern =
  /全部模型|所有模型|全モデル|すべてのモデル|\b(?:all\s+models|across\s+all\s+models|every\s+model)\b/i
const allModelsUsageClausePattern =
  /全部模型|所有模型|整体(?:用量|利用量|使用量)|总体(?:用量|利用量|使用量)|全モデル|すべてのモデル|全体の?(?:利用|使用)量|\b(?:all\s+models|across\s+all\s+models|every\s+model|overall\s+usage)\b/i
const totalModifierPattern =
  /全[部体]|整体|总体|合计|总费用|总成本|总花费|总支出|总(?:用量|利用量|使用量)|合計|総費用|総コスト|総(?:利用|使用)量|合計(?:利用|使用)量|全体|\b(?:overall|total|entire\s+(?:period|window|range))\b/i

const whyPattern =
  /为什么|为何|原因|なぜ|理由|why|drove|driver|contribut|贡献|拉动|推动/i
const coveragePattern = /覆盖|已知|计价率|判明|カバー|coverage|known costs/i
const gapsPattern =
  /[缺漏]|未知|[没未][^。！？?]{0,16}[价費]|定价|配置|不明|未設定|未計上|unpriced|unknown|un[- ]?priced|missing|no pric|(?:not(?:\s+yet)?|aren['’]t|isn['’]t)\s+priced/i

const usageWord = /用量|利用量|使用量|\busage\b/i
const costTopicWord =
  /费用|花费|成本|支出|账单|收费|金额|多少钱|費用|コスト|料金|価格|請求|増加額|減少額|\b(?:cost(?:s|ing)?|spend(?:ing)?|spent|prices?|priced|pricing|un[- ]?priced|bills?|billed|billing|charges?|charged|charging|pay|paid|paying|savings|dollars?|monetary|usd|cny|jpy|eur)\b/i

const fastestGrowthPattern =
  /\b(?:fastest[- ]growing|grew\s+(?:the\s+)?fastest|fastest\s+(?:(?:total|overall)\s+)?(?:cost\s+|spend(?:ing)?\s+)?growth)\b|增长最快|增速最快|涨得最快|伸び率が最も高い|最も伸びた/i
const rankCuePattern =
  /\b(?:rank(?:ed|ing)?|sort(?:ed|ing)?|order(?:ed|ing)?|switch|view)\s+by\b|\b(?:what|how)\s+about\s+by\b|^(?:by|now\s+by)\s+|按.{0,12}(?:排序|排名|排行|看|呢|比较)|换按|改为按|(?:増加率|減少率|変化率|増減率|絶対変動|増加額|減少額|現在の費用)(?:順|では|で比較|で並べ替)/i

const enRateStem = "rate|percent\\w*|relative"
const enNotLevelFollow = `(?!\\s+(?:${enIncreaseStem}|${enDecreaseStem}|${enUndirectedStem}|${enRateStem}|absolute|negative|positive))`

const absoluteModifierPattern = /\babsolute\b|绝对|絶対/i

const enChangeModifier =
  "(?:cost|spend(?:ing)?|total|overall|absolute|percent(?:age)?|relative|dollars?|monetary|usd|cny|jpy|eur)"

// Negative-sign growth compounds ("negative growth rate", "负增长率",
// "マイナス成長") express a decrease direction, so mask them before checking
// increase stems to avoid false increase+decrease collision.
const negativeGrowthCompoundPattern = new RegExp(
  `\\bnegative\\s+(?:${enChangeModifier}\\s+)*(?:growth|increase|gain|rise)\\b|负(?:向|的)?(?:费用|花费|成本|支出|金额|人民币|(?:美|欧|日)元)?(?:绝对|百分比|相对)?(?:增长|增加|增幅|涨幅|增速)(?:率)?|マイナス(?:の)?(?:費用|コスト|料金|金額)?(?:絶対|パーセント|割合|相対)?(?:増加|成長|伸び)(?:率)?`,
  "gi"
)

const enPositiveChangeCue = `positive\\s+(?:${enChangeModifier}\\s+)*(?:change|delta|difference|movement|swing|shift|growth|rate)`
const enNegativeChangeCue = `negative\\s+(?:${enChangeModifier}\\s+)*(?:change|delta|difference|movement|swing|shift|growth|rate)`

const increaseDirectionPattern = new RegExp(
  `增[长加量幅速]|涨|上升|提高|变高|变多|多了|多花|更多|上扬|正(?:向|的)?(?:费用|花费|成本|支出|金额|人民币|(?:美|欧|日)元)?(?:绝对|百分比|相对)?(?:变[化动]|增长|差额|变化率|变动率|增长率)|増加|増え|増額|伸び|上昇|引き上げ|上がっ|プラス(?:の)?(?:費用|コスト|料金|金額)?(?:絶対|パーセント|割合|相対)?(?:変化|変動|差額|変化率|増減率|成長)|\\b(?:${enIncreaseStem}|${enPositiveChangeCue}|more\\s+(?:cost|spend\\w*)|cost\\s+more|spent\\s+more|higher\\s+(?:than|growth)|fastest)\\b`,
  "i"
)
const decreaseDirectionPattern = new RegExp(
  `降[低幅落]|减少|减幅|下降|下滑|回落|缩减|削减|少了|少花|变少|节约了|跌|负(?:向|的)?(?:费用|花费|成本|支出|金额|人民币|(?:美|欧|日)元)?(?:绝对|百分比|相对)?(?:变[化动]|增长|增加|增幅|涨幅|增速|差额|变化率|变动率|增长率)|減少|減額|減っ|削減|低下|下落|下がっ|下がり|縮小|マイナス(?:の)?(?:費用|コスト|料金|金額)?(?:絶対|パーセント|割合|相対)?(?:変化|変動|差額|変化率|増減率|増加|成長|伸び)(?:率)?|\\b(?:${enDecreaseStem}|${enNegativeChangeCue}|cost\\s+less|spent\\s+less|less\\s+than)\\b`,
  "i"
)
const undirectedChangePattern = new RegExp(
  `变[化动]|差[额异]|波动|浮动|起伏|変化|変動|増減|差額|差分|変わ|\\b(?:${enUndirectedStem})\\b`,
  "i"
)
const compareOnlyPattern =
  /比上|比前|环比|同比|相比|比较|对比|相差|前期比|比較|\b(?:compar\w*|versus|vs)\b/i
const sortVerbPattern =
  /\b(?:rank\w*|sort\w*|compare|order\w*)\b|排序|排名|排行|比較|並べ替/i

// Allow optional "total"/"overall"/"总"/"合計"/"総" inside level-based spend
// ranking while staying structurally disjoint from any change/growth/rate noun.
const currentSpendPattern = new RegExp(
  `当前(?:总)?(?:费用|花[费销]|支出|成本)|本期(?:总)?(?:费用|花[费销]|支出|成本)|最贵|(?:总)?(?:花费|费用|支出|成本)(?:最多|最高)|花得最多|現在の(?:合計|総)?費用|今期の(?:合計|総)?費用|(?:(?:合計|総)?費用|コスト|料金)(?:が|の)?(?:最も|一番)高い|\\b(?:current\\s+(?:(?:total|overall)\\s+)?(?:spend(?:ing)?|cost)${enNotLevelFollow}|spend\\s+level|most\\s+expensive|(?:highest|largest|biggest)[- ]+(?:(?:total|overall)[- ]+)?(?:spend(?:ing)?|cost)${enNotLevelFollow}|cost(?:s|ing)?(?:\\s+us)?\\s+the\\s+most|spent\\s+the\\s+most)\\b`,
  "i"
)

const verificationIfPattern =
  /\b(?:check|verify|confirm|see|find\s+out|determine|investigate|validate|know|tell\s+(?:me|us))\s+(?:if|whether)\b|\bwhether\b|(?:检查|核查|核实|确认|验证|排查|核对|判断)[^。！？?]{0,24}(?:是否|有没有|是不是|有没)|(?:是否|有没有|是不是)[^。！？?]{0,24}(?:增加|增长|上涨|提高|涨|减少|降低|下降|降|变[化动])|(?:増加|減少|変化|変動|増え|減っ|上がっ|下がっ)(?:した|た)(?:かどうか|か(?:確認|検証|チェック|教えて|？|\?))|かどうか/i

// Declarative observed premises ("We saw model-c usage rise by 20%",
// "Observed 20% usage growth on model-c", "我们看到 ... 用量上涨了 20%",
// "...の利用量が 20% 増えたのを見ました").
const observedPremisePattern =
  /\b(?:we|i|team|logs?|metrics?|traces?|monitoring|dashboard)\s+(?:saw|noticed|observed|recorded|measured|reported|logged)\b|\b(?:observed|noticed|saw|recorded|measured)\s+(?:a\s+)?(?:\d+(?:\.\d{1,2})?\s*%\s+)?(?:[\w./:@-]+\s+){0,4}usage\b|(?:我们|我|监控|日志|指标)?(?:看到|观察到|观测到|注意到|发现|记录到)|(?:を見ました|を見た|を観測|が観察され|に気づき|が見られ)/i

// Match genuine past/observed change questions rather than bare adjectives like
// "actual" or "observed" that also appear in hypothetical forecasts ("what would
// the actual cost be?", "from observed spend", "实际费用会是多少").
const pastObservedQuestionPattern =
  /\b(?:what|how\s+much)\s+(?:was|were|did)\b|\b(?:why|how)\s+did\b|\bdid\s+(?:[\w./:@-]+\s+){0,4}(?:(?:total|overall)\s+)?(?:cost|spend|spending|usage)\s+(?:change|increase|decrease|drop|rise|grow|fall|go\s+up|go\s+down)\b|(?:为什么|为何)[^。！？?]{0,24}(?:下降|降低|减少|上涨|增长|增加|涨|降|变[化动])|(?:なぜ|どうして)[^。！？?]{0,24}(?:減少|増加|変化|変動|下がっ|上がっ|増え|減っ)|(?:変化|変動|増加|減少|増え|減っ|上がっ|下がっ|変わ)(?:した|た|りました|しました|ました)(?:か[？?]?|のか|のですか)/i

// Observed historical change measure, allowing optional measure modifiers
// ("total", "overall", "net", "总", "合计", "合計", "総").
const observedChangeMeasurePattern =
  /\b(?:actual|measured|observed|historical)\s+(?:(?:total|overall|net)\s+)?(?:(?:cost|spend(?:ing)?)\s+)?(?:change|delta|difference|increase|decrease|drop|rise|movement)\b|\b(?:actual|measured|observed|historical)\s+(?:change|delta|difference|increase|decrease|drop|rise|movement)\s+in\s+(?:(?:total|overall|net)\s+)?(?:cost|spend(?:ing)?)\b|\bwhat\s+(?:is|was)\s+(?:the\s+)?(?:(?:actual|measured|observed|historical|total|overall|net)\s+)*(?:(?:cost|spend(?:ing)?)\s+)?(?:change|delta|difference|increase|decrease|drop|rise|movement)\b|(?:实际|实测|真实)(?:上)?(?:的)?(?:总|总体|合计)?(?:费用|花费|成本|支出)?(?:的)?(?:变化|变动|差额|增[长加幅量]|降[低幅]|减少|变了)|(?:总|总体|合计)?(?:费用|花费|成本|支出)(?:的)?(?:实际|实测|真实)(?:变化|变动|差额)|実際(?:の|に)(?:合計|総)?(?:費用|コスト|料金)?(?:の)?(?:変化|変動|差額|増加|減少|どう変わ)/i

// A bare declarative past-tense cost/usage statement ("Total spend decreased
// 10%?", "model-c usage rose by 20%", "model-c 用量上涨 20% 了",
// "model-c の利用量が 20% 増加しました") is a historical premise only when
// the prompt is NOT an explicit hypothetical scenario.
const declarativePastStatementPattern =
  /\b(?:cost|spend|spending|usage)\s+(?:dropped|decreased|fell|shrank|increased|rose|grew|changed|went\s+up|went\s+down|scaled\s+(?:up|down))\b|(?:用量|利用量|使用量)[^。！？?]{0,8}(?:上涨|增加|增长|提高|上升|减少|降低|下降|降到|减到)(?:[^。！？?]{0,12})?了|(?:利用|使用)量(?:が|は)[^。！？?]{0,16}(?:増えた|増えました|増加した|増加しました|減った|減りました|減少した|減少しました|上がった|上がりました|下がった|下がりました)(?!ら)/i

const futureConditionalModalPattern =
  /\b(?:would|will|could)\b|会(?:花|付|变成|达到|省|是多少)|すると|したら|すれば|になりますか/i

const enVerificationIfMask =
  /\b(?:check|verify|confirm|see|find\s+out|determine|investigate|validate|know|tell\s+(?:me|us))\s+if\b/gi

const explicitSavingsAskPattern =
  /\b(?:could|would|can)\s+(?:we\s+)?save\b|\b(?:could|would)\s+save\b|能省|可[以能]?节省|节约多少|節約でき/i

const explicitHypotheticalCuePattern =
  /\b(?:what\s+if|suppose|assuming|assume|hypothetical)\b|\b(?:would|will|could|can)\s+(?:we\s+)?(?:save|pay|cost|spend|be\s+charged|be\s+billed)\b|\bwhat\s+(?:would|will)\s+(?:it|that|this|(?:the|our|its)\s+[^?.!]{0,40}?\b(?:cost|spend(?:ing)?|bill|charge)|(?:(?:actual|estimated|new|projected|total|overall)\s+)*(?:cost|spend(?:ing)?|bill|charge))(?:\s+(?:for|of)\s+[^?.!]{1,32}?)?\s+(?:cost|be)\b|\bhow\s+much\s+(?:would|will|could)\s+(?:we|i|they|it|[\w./:@-]+)\s+(?:pay|spend|cost|save|be\s+(?:charged|billed))\b|\b(?:could|would)\s+save\b|\bwith\s+\d+(?:\.\d{1,2})?\s*%\s+(?:more|less)\s+usage\b|^\s*(?:cut|reduce|decrease|lower|increase|raise|scale)\b|如果|假[设如]|要是|倘若|能省|可[以能]?节省|预计|估算|会(?:花|付|变成|达到|省|是多少)|(?:把|将)[^。！？?]{0,24}(?:用量|利用量|使用量)[^。！？?]{0,12}(?:减少|降低|削减|缩减|降[到至为]|减[到至为]|增加|提高|上涨|涨)|もし|仮に|すると|したら|すれば|場合|節約でき|見込み|推定/i

const hypotheticalFramePattern =
  /\b(?:what\s+if|suppose|assuming|assume|hypothetical|(?:could|would|can)\s+(?:we\s+)?save|(?:could|would)\s+save)\b|\bif\s+(?:we|you|it|usage|our\s+usage|its\s+usage|the\s+usage|prices?|pricing|(?:[^,.;:?!]{1,60}?\s+)?usage)\b|^\s*(?:cut|reduce|decrease|lower|increase|raise|scale)\b|如果|假[设如]|要是|倘若|能省|可[以能]?节省|(?:用量|利用量|使用量)[^。！？?]{0,12}(?:减少|降低|下降|削减|缩减|降[到至为]?|减[到至为]?|上涨|增加|增长|提高|涨|增|削減|減ら|減少|増加|増や|増え|引き上げ)[^。！？?]{0,12}\d|(?:利用|使用)量(?:を|が)?\s*(?:(?:ベースライン|現在|元|今)の\s*)?\d+(?:\.\d+)?\s*%\s*(?:に(?:する|した|すれ)?|まで|削減|減ら|減少|増加|増や)|もし|仮に|すると|したら|すれば|場合|節約でき/i

const enPreUsageVerbConflict =
  /(?:^|\b(?:and|or|then)\s+)(?:cuts?|reduc(?:e|es|ed)|decreas(?:e|es|ed)|lowers?|lowered|trims?|trimmed|drops?|dropped|shrinks?|shrank|increas(?:e|es|ed)|rais(?:e|es|ed)|grows?|grew|boosts?|boosted)\b/i

const enPrecedingCoordinatedVerb =
  /\b(?:cuts?|reduc(?:e|es|ed)|decreas(?:e|es|ed)|lowers?|lowered|trims?|trimmed|drops?|dropped|shrinks?|shrank|increas(?:e|es|ed)|rais(?:e|es|ed)|grows?|grew|boosts?|boosted|scal(?:e|es|ed)\s+(?:up|down))\s+(?:and|or|then)\s+$/i

function parsePercentBps(raw: string): number | null {
  const match = raw.match(/^(\d{1,4})(?:\.(\d{1,2}))?$/)
  if (!match) return null
  const whole = Number(match[1])
  const frac = Number((match[2] ?? "").padEnd(2, "0"))
  return whole * 100 + frac
}

export function bpsToDecimal(bps: number): string {
  const whole = Math.floor(bps / 10000)
  const rem = String(bps % 10000)
    .padStart(4, "0")
    .replace(/0+$/, "")
  return rem ? `${whole}.${rem}` : String(whole)
}

type ScenarioMatch = {
  plan: ScenarioPlan
  residual: string
  allModelsInClause: boolean
  hasTotalModifierInClause: boolean
}

function maskRange(text: string, start: number, length: number, keep = " ") {
  return text.slice(0, start) + keep + text.slice(start + length)
}

// Strip letter-leading (gpt-4o, gpt-4.1, o3, QWEN2.5-MAX) and digit-leading
// (3.5-turbo, 4o-mini) model tokens without removing bare numbers or durations.
const scenarioModelTokenPattern =
  /[a-z][a-z0-9_/@:.+-]*\d[a-z0-9_/@:.+-]*|\b\d+(?:\.\d+)?[-/_:][a-z][a-z0-9_/@:.+-]*|\b\d+(?:\.\d+)?(?!(?:ms|s|m|h|hr|hrs|d|w|k|mb|gb|kb|tb)\b)[a-z][a-z0-9_/@:.+-]*/gi

// Parse explicit usage-scaling scenarios once for both routing and answering:
// - reduceBy: 0-100% reduction *by* P% of baseline
// - reduceTo: 0-100% reduction *to* P% of baseline
// - increaseBy: 0-1000% increase *by* P% of baseline (allows > 100%)
// Reject negative percentages, ranges, negations, price changes, and
// contradictory asks (such as "save with more usage").
function matchUsageScenario(
  normalized: string,
  options: { allowBareFollowUp?: boolean; allowModelTokens?: boolean }
): ScenarioMatch | null {
  if (/(?:^|[^a-z0-9_/@:.])[-−]\s*\d/i.test(normalized)) return null
  // When invoked before resolveModel() has masked model IDs, strip
  // alphanumeric model tokens before checking that only one percentage is present.
  const numberCheck = options.allowModelTokens
    ? normalized.replace(scenarioModelTokenPattern, " ")
    : normalized
  const rateMatch = numberCheck.match(/^[^\d%]*(\d+(?:\.\d{1,2})?)\s*%[^\d%]*$/)
  if (!rateMatch) return null
  const rateText = rateMatch[1]
  const bps = parsePercentBps(rateText)
  if (bps === null) return null

  const phrase = normalized.replace(/\d+(?:\.\d{1,2})?\s*%/, "%")
  // Preserve "growth rate" / "rate of change" in combined ranking+scenario asks
  // while continuing to reject pricing-rate modifications ("if rates drop 20%").
  const withoutAnalyticalRates = phrase.replace(
    /\b(?:(?:growth|change|increase|decrease)\s+rates?|rates?\s+of\s+(?:growth|change|increase|decrease))\b/gi,
    " "
  )
  if (
    /\b(?:not|never|without|doubl(?:e|ed|es|ing)|tripl(?:e|ed|es|ing)|halv(?:e|ed|es|ing)|prices?|pricing|rates?|fees?)\b|n['’]t\b|不减少|不降|不增|不提高|价格|单价|翻倍|しない|せず|さず|単価|価格/i.test(
      withoutAnalyticalRates
    )
  )
    return null

  const percentText = rateText + "%"
  const asksSavings = /\b(?:save|savings)\b|省多少|节省|节约|節約/i.test(phrase)
  // Allow version dots inside model IDs (e.g. gpt-4.1) while stopping at
  // clause punctuation. For pre-usage slots, also prevent a verb in an earlier
  // relative clause (e.g. "whose spend increased the most reduces usage") from
  // skipping across the governing usage verb.
  const enSubj = "((?:[^,.;:?!%]|\\.(?=\\w)){0,80}?)"
  const enPreUsageForbidden =
    "(?<![a-z0-9_/@:-])\\b(?:cuts?|reduc(?:e|es|ed)|decreas(?:e|es|ed)|lowers?|lowered|trims?|trimmed|drops?|dropped|shrinks?|shrank|shrunk|falls?|fell|increas(?:e|es|ed)|rais(?:e|es|ed)|grows?|grew|ris(?:e|es)|rose|boosts?|boosted|scal(?:e|es|ed)|brings?|brought|adds?|added|went|goes|who|whose|which|that|if|suppose)\\b(?![-/_:@][a-z0-9])"
  const enPreUsage = `((?:(?!${enPreUsageForbidden})(?:[^,.;:?!%]|\\.(?=\\w))){0,80}?)`
  const enUsageQual = "((?:(?:total|overall|current|our|its|the)\\s+){0,2})"

  const enReduceToTrans =
    "cuts?|reduc(?:e|es|ed)|decreas(?:e|es|ed)|lowers?|lowered|trims?|trimmed|shrinks?|shrank|scal(?:e|es|ed)(?:\\s+down)?|brings?(?:\\s+down)?|brought(?:\\s+down)?|drops?|dropped"
  const enReduceByTrans =
    "cuts?|reduc(?:e|es|ed)|decreas(?:e|es|ed)|lowers?|lowered|trims?|trimmed|shrinks?|shrank|drops?|dropped|scal(?:e|es|ed)\\s+down|brings?\\s+down|brought\\s+down"
  const enReduceSplit = "scal(?:e|es|ed)|brings?|brought"
  const enReduceIntrans =
    "drops?|dropped|decreas(?:e|es|ed)|falls?|fell|shrinks?|shrank|shrunk|goes\\s+down|went\\s+down|scal(?:e|es|ed)\\s+down|(?:is|was|were)\\s+(?:reduced|cut|lowered|decreased|trimmed|dropped|scaled\\s+down|brought\\s+down)|reduced|lowered|trimmed"
  const enIncreaseTrans =
    "increas(?:e|es|ed)|rais(?:e|es|ed)|grows?|grew|scal(?:e|es|ed)\\s+up|boosts?|boosted"
  const enIncreaseSplit = "scal(?:e|es|ed)"
  const enIncreaseIntrans =
    "increas(?:e|es|ed)|ris(?:e|es)|rose|grows?|grew|goes\\s+up|went\\s+up|(?:is|was|were)\\s+(?:increased|raised|boosted|scaled\\s+up)|scal(?:e|es|ed)\\s+up|raised|boosted"

  type PatternRule = {
    re: RegExp
    keepGroups?: number[]
    /** Only check compound verb conflicts (e.g. "reduce and increase usage") on pre-usage slots. */
    checkPreUsageConflictGroup?: number
  }

  const tryPatterns = (
    patterns: PatternRule[],
    kind: ScenarioKind,
    maxBps: number
  ): ScenarioMatch | null => {
    for (const { re, keepGroups, checkPreUsageConflictGroup } of patterns) {
      const m = re.exec(phrase)
      if (!m) continue
      if (enPrecedingCoordinatedVerb.test(phrase.slice(0, m.index))) {
        return null
      }
      if (checkPreUsageConflictGroup !== undefined) {
        const pre = m[checkPreUsageConflictGroup] ?? ""
        if (
          !standaloneModelWords.test(pre) &&
          enPreUsageVerbConflict.test(pre)
        ) {
          return null
        }
      }
      if (kind === "increaseBy" && asksSavings) return null
      if (bps > maxBps) return null
      const kept = (keepGroups ?? [])
        .map((idx) => m[idx]?.trim() ?? "")
        .filter(Boolean)
        .join(" ")
      const residual = maskRange(
        phrase,
        m.index,
        m[0].length,
        kept ? ` ${kept} ` : " "
      )
      return {
        plan: { kind, bps, percentText },
        residual,
        allModelsInClause: allModelsUsageClausePattern.test(m[0]),
        hasTotalModifierInClause: totalModifierPattern.test(m[0]),
      }
    }
    return null
  }

  const zhUsageQual = "(?:(?:(?:全部|所有)模型的?)?(?:整体|总体|总))?"
  const jaUsageQual = "(?:(?:(?:全|すべての)モデルの?)?(?:全体の?|総|合計))?"

  // 1. reduceTo (must precede reduceBy so "reduce usage to 120%" fails closed
  //    rather than falling through)
  const reduceToPatterns: PatternRule[] = [
    {
      re: new RegExp(
        `\\b(?:${enReduceToTrans})\\s+${enUsageQual}usage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+(?:down\\s+)?to\\s+%(?:\\s+of\\s+(?:its\\s+|our\\s+|the\\s+)?(?:baseline|current(?:\\s+usage)?))?`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\b(?:${enReduceToTrans})\\s+(?:${enPreUsage}\\s+)?usage\\s+(?:down\\s+)?to\\s+%(?:\\s+of\\s+(?:its\\s+|our\\s+|the\\s+)?(?:baseline|current(?:\\s+usage)?))?`,
        "i"
      ),
      keepGroups: [1],
      checkPreUsageConflictGroup: 1,
    },
    {
      re: new RegExp(
        `${enUsageQual}\\busage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+(?:${enReduceIntrans})\\s+(?:down\\s+)?to\\s+%(?:\\s+of\\s+(?:its\\s+|our\\s+|the\\s+)?(?:baseline|current(?:\\s+usage)?))?`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\busage\\s+(?:${enReduceIntrans})\\s+(?:down\\s+)?to\\s+%(?:\\s+of\\s+(?:its\\s+|our\\s+|the\\s+)?(?:baseline|current(?:\\s+usage)?))?`,
        "i"
      ),
    },
    {
      re: new RegExp(
        `${zhUsageQual}(?:用量|利用量|使用量)\\s*(?:减少|降低|下降|削减|缩减|调降|降|减)(?:到|至|为)(?:(?:原(?:来|有|本)?|当前|目前)?(?:基线)?的?)?\\s*%(?:\\s*的?基线)?`
      ),
    },
    {
      re: new RegExp(
        `${jaUsageQual}(?:利用|使用)量(?:を|が)?\\s*(?:(?:ベースライン|現在|元|今)の\\s*)?%\\s*(?:に|まで)\\s*(?:削減|減ら|減少|下げ|下が|落と|抑え)|${jaUsageQual}(?:利用|使用)量を\\s*(?:(?:ベースライン|現在|元|今)の\\s*)?%\\s*に(?:する|した|すれ)`
      ),
    },
  ]
  if (options.allowBareFollowUp) {
    reduceToPatterns.push({
      re: /^(?:what\s+about\s+|how\s+about\s+|and\s+)?(?:reduc(?:e|ing)|cut(?:ting)?|down)\s+to\s+%|^(?:那|如果|换成)?(?:减少|降低|削减|降|减)(?:到|至|为)(?:基线的?)?\s*%|^(?:では|じゃあ|もし)?\s*(?:(?:ベースライン|今)の\s*)?%\s*(?:に|まで)\s*(?:削減|減ら|下げ|する|した)/i,
    })
  }
  for (const { re } of reduceToPatterns) {
    if (re.test(phrase)) {
      return tryPatterns(reduceToPatterns, "reduceTo", 10000)
    }
  }

  // 2. increaseBy
  const increasePatterns: PatternRule[] = [
    { re: /\bwith\s+%\s+more\s+usage[?.!？]?\s*$/i },
    {
      re: new RegExp(
        `\\b(?:${enIncreaseTrans})\\s+${enUsageQual}usage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\b(?:${enIncreaseSplit})\\s+${enUsageQual}usage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+up\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\b(?:${enIncreaseSplit})\\s+(?:${enPreUsage}\\s+)?usage\\s+up\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1],
      checkPreUsageConflictGroup: 1,
    },
    {
      re: new RegExp(
        `\\b(?:${enIncreaseTrans}|adds?|added)\\s+(?:${enPreUsage}\\s+)?usage\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1],
      checkPreUsageConflictGroup: 1,
    },
    {
      re: new RegExp(
        `${enUsageQual}\\busage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+(?:${enIncreaseIntrans})\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\busage\\s+(?:${enIncreaseIntrans})\\s+(?:by\\s+)?%`,
        "i"
      ),
    },
    { re: /\b(?:use|uses|used)\s+%\s+more\b/i },
    {
      re: new RegExp(
        `${zhUsageQual}(?:用量|利用量|使用量)\\s*(?:上涨|增加|增长|提高|上升|多用|上调|提升|涨|增)了?\\s*%`
      ),
    },
    {
      re: new RegExp(
        `(?:增加|提高|多用|上调)\\s*((?:[^，。！？?,.;:%]|\\.(?=\\w)){0,30}?)\\s*%\\s*的?${zhUsageQual}(?:用量|利用量|使用量)`
      ),
      keepGroups: [1],
    },
    {
      re: new RegExp(
        `${jaUsageQual}(?:利用|使用)量(?:を|が)?\\s*%\\s*(?:増加|増や|増え|引き上げ|上昇|上が|上乗せ)`
      ),
    },
  ]
  if (options.allowBareFollowUp) {
    increasePatterns.push({
      re: /^(?:what\s+about\s+|how\s+about\s+|and\s+)?(?:increas(?:e|ing)|up)\s+by\s+%|^(?:那|如果|换成)?(?:上涨|增加|增长|提高|涨)\s*%|^(?:では|じゃあ|もし)?\s*%\s*(?:増加|増や|増え)/i,
    })
  }
  for (const { re } of increasePatterns) {
    if (re.test(phrase)) {
      return tryPatterns(increasePatterns, "increaseBy", 100000)
    }
  }

  // 3. reduceBy
  // End at "less usage" so "less usage fees" cannot imply a volume cut.
  const reduceByPatterns: PatternRule[] = [
    { re: /\bwith\s+%\s+less\s+usage[?.!？]?\s*$/i },
    {
      re: new RegExp(
        `\\b(?:${enReduceByTrans})\\s+${enUsageQual}usage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\b(?:${enReduceSplit})\\s+${enUsageQual}usage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+down\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(
        `\\b(?:${enReduceSplit})\\s+(?:${enPreUsage}\\s+)?usage\\s+down\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1],
      checkPreUsageConflictGroup: 1,
    },
    {
      re: new RegExp(
        `\\b(?:${enReduceByTrans})\\s+(?:${enPreUsage}\\s+)?usage\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1],
      checkPreUsageConflictGroup: 1,
    },
    {
      re: new RegExp(
        `${enUsageQual}\\busage\\s+(?:of|for|on|across)\\s+${enSubj}\\s+(?:${enReduceIntrans})\\s+(?:by\\s+)?%`,
        "i"
      ),
      keepGroups: [1, 2],
    },
    {
      re: new RegExp(`\\busage\\s+(?:${enReduceIntrans})\\s+(?:by\\s+)?%`, "i"),
    },
    { re: /\b(?:use|uses|used)\s+%\s+less\b/i },
    {
      re: new RegExp(
        `${zhUsageQual}(?:用量|利用量|使用量)\\s*(?:减少|降低|下降|削减|缩减|调降|减|降)了?\\s*%`
      ),
    },
    {
      re: new RegExp(
        `(?:减少|降低|削减|缩减)\\s*((?:[^，。！？?,.;:%]|\\.(?=\\w)){0,30}?)\\s*%\\s*的?${zhUsageQual}(?:用量|利用量|使用量)`
      ),
      keepGroups: [1],
    },
    {
      re: new RegExp(
        `${jaUsageQual}(?:利用|使用)量(?:を|が)?\\s*%\\s*(?:削減|減ら|減っ|減少|下げ|下が|落と|抑え)`
      ),
    },
  ]
  if (options.allowBareFollowUp) {
    reduceByPatterns.push({
      re: /^(?:what\s+about\s+|how\s+about\s+|and\s+)?(?:reduc(?:e|ing)|cut(?:ting)?|down)\s+by\s+%|^(?:那|如果|换成)?(?:减少|降低|削减|缩减|减|降)\s*%|^(?:では|じゃあ|もし)?\s*%\s*(?:削減|減ら|減少|下げ)/i,
    })
  }
  for (const { re } of reduceByPatterns) {
    if (re.test(phrase)) {
      return tryPatterns(reduceByPatterns, "reduceBy", 10000)
    }
  }

  return null
}

// Separate a pure observed-usage premise clause (e.g. "We saw model-c usage
// rise by 20%.") from the cost-measure question clause ("What is the actual
// total cost change?") so premise verbs/percentages never pollute the
// requested measure's direction or basis.
function extractObservedMeasureText(normalized: string): string {
  const clauses = normalized
    .split(/(?:[.?!。！？;；，]+|,(?=\s))/)
    .map((c) => c.trim())
    .filter(Boolean)
  if (clauses.length < 2) return normalized
  const costClauses = clauses.filter(
    (c) => costTopicWord.test(c) && !usageWord.test(c)
  )
  const hasPureUsagePremise = clauses.some(
    (c) => usageWord.test(c) && !costTopicWord.test(c)
  )
  if (hasPureUsagePremise && costClauses.length > 0) {
    return costClauses.join(" ")
  }
  return normalized
}

function classifyRanking(
  text: string,
  isModeSwitch: boolean
): {
  direction: ChangeDirection
  basis: CostBasis
  hasRelative: boolean
  hasFastestGrowth: boolean
  hasCurrentSpend: boolean
  asksChange: boolean
  ranking: RankRequest | null
  ambiguousRanking: boolean
} {
  // Strip numeric percentage literals (e.g. "20%", "10%") so a premise value
  // is never misread as a relative/percentage ranking basis.
  const withoutNumericPercent = text.replace(/\d+(?:\.\d{1,2})?\s*%/g, " ")
  const hasFastestGrowth = fastestGrowthPattern.test(text)
  const hasRelative =
    relativeRank.test(withoutNumericPercent) || hasFastestGrowth
  const hasAbsoluteModifier = absoluteModifierPattern.test(text)

  // Keep direction strictly orthogonal from scale/basis ("absolute" / "绝对" /
  // "絶対" specifies monetary/absolute basis and NEVER overrides explicit
  // increase or decrease direction).
  const hasDecrease = decreaseDirectionPattern.test(text)
  const hasIncrease = increaseDirectionPattern.test(
    text.replace(negativeGrowthCompoundPattern, " ")
  )
  const hasUndirectedChange = undirectedChangePattern.test(text)
  const hasCompareOnly = compareOnlyPattern.test(text)
  const hasCurrentSpend = currentSpendPattern.test(text)

  let direction: ChangeDirection = "none"
  if (hasIncrease && !hasDecrease) {
    direction = "increase"
  } else if (hasDecrease && !hasIncrease) {
    direction = "decrease"
  } else if (hasIncrease && hasDecrease) {
    direction = "undirected"
  } else if (
    hasUndirectedChange ||
    hasCompareOnly ||
    (hasAbsoluteModifier && !hasCurrentSpend)
  ) {
    direction = "undirected"
  }

  const asksChange =
    hasIncrease ||
    hasDecrease ||
    hasUndirectedChange ||
    hasCompareOnly ||
    hasRelative ||
    hasAbsoluteModifier

  const basis: CostBasis = hasRelative
    ? "percentage"
    : asksChange || hasCurrentSpend
      ? "monetary"
      : "none"

  const conflictingDirections =
    hasIncrease &&
    hasDecrease &&
    /\bor\b|还是|或者|或|または|もしくは/i.test(text)
  const ambiguousRanking =
    conflictingDirections ||
    (hasCurrentSpend &&
      (hasRelative || hasIncrease || hasDecrease || hasUndirectedChange))

  if (ambiguousRanking) {
    return {
      direction,
      basis,
      hasRelative,
      hasFastestGrowth,
      hasCurrentSpend,
      asksChange,
      ranking: null,
      ambiguousRanking: true,
    }
  }

  let ranking: RankRequest | null = null
  if (basis === "percentage") {
    if (direction === "decrease") {
      ranking = { mode: "growth", growthDirection: "decrease" }
    } else if (direction === "undirected") {
      ranking = { mode: "growth", growthDirection: "absolute" }
    } else if (
      isModeSwitch ||
      (sortVerbPattern.test(text) &&
        !superlative.test(text) &&
        !hasFastestGrowth)
    ) {
      ranking = { mode: "growth", growthDirection: "signed" }
    } else {
      ranking = { mode: "growth", growthDirection: "increase" }
    }
  } else if (direction === "decrease") {
    ranking = { mode: "decrease" }
  } else if (direction === "increase") {
    ranking = { mode: "increase" }
  } else if (
    direction === "undirected" &&
    (hasUndirectedChange || hasAbsoluteModifier || isModeSwitch)
  ) {
    ranking = { mode: "movement" }
  } else if (hasCurrentSpend) {
    ranking = { mode: "current" }
  }

  return {
    direction,
    basis,
    hasRelative,
    hasFastestGrowth,
    hasCurrentSpend,
    asksChange,
    ranking,
    ambiguousRanking: false,
  }
}

function resolveScope(options: {
  rankedTarget: boolean
  refersPrevious: boolean
  explicitAllModels: boolean
  hasTotalModifier: boolean
  usageClause: ParsedUsageClause
  hasNamedModel: boolean
}): CostScope {
  const {
    rankedTarget,
    refersPrevious,
    explicitAllModels,
    hasTotalModifier,
    usageClause,
    hasNamedModel,
  } = options

  if (hasNamedModel) {
    if (
      (usageClause.kind === "hypothetical" && usageClause.allModelsInClause) ||
      (explicitAllModels && !rankedTarget)
    ) {
      return "ambiguous"
    }
    return "named_model"
  }
  if (
    usageClause.kind === "hypothetical" &&
    usageClause.allModelsInClause &&
    (rankedTarget || refersPrevious)
  ) {
    return "ambiguous"
  }
  if (explicitAllModels && refersPrevious && !rankedTarget) {
    return "ambiguous"
  }
  if (rankedTarget) return "ranked_model"
  if (refersPrevious) return "previous_model"
  if (explicitAllModels || hasTotalModifier) return "all_models"
  return "implicit"
}

function analyzeTargetFields(options: {
  targetText: string
  billingRoute: SpendIntent
  usageMode: UsageMode
  usageClause: ParsedUsageClause
  hasTotalModifierFromClause: boolean
  explicitAllModelsFromClause: boolean
  hasNamedModel: boolean
}) {
  const {
    targetText,
    billingRoute,
    usageMode,
    usageClause,
    hasTotalModifierFromClause,
    explicitAllModelsFromClause,
    hasNamedModel,
  } = options

  const isModeSwitch = rankCuePattern.test(targetText)
  const ranked = classifyRanking(targetText, isModeSwitch)
  const modeSwitch = isModeSwitch ? ranked.ranking : null
  const rankedTarget =
    byStandaloneModel(targetText) ||
    (standaloneModelWords.test(targetText) && ranked.hasFastestGrowth) ||
    modeSwitch !== null

  const coverage = coveragePattern.test(targetText)
  const gaps = gapsPattern.test(targetText)
  const asksWhy = whyPattern.test(targetText)
  const ranking = rankedTarget || asksWhy ? ranked.ranking : null
  const priorPeriod = priorPattern.test(targetText)
  const currentPeriod = currentPattern.test(targetText)
  const refersPrevious = refersPattern.test(targetText)
  const explicitAllModels =
    explicitAllModelsFromClause || explicitAllModelsPattern.test(targetText)
  const hasTotalModifier =
    hasTotalModifierFromClause || totalModifierPattern.test(targetText)

  const scope = resolveScope({
    rankedTarget,
    refersPrevious,
    explicitAllModels,
    hasTotalModifier,
    usageClause,
    hasNamedModel,
  })

  let measure: CostMeasure = "none"
  if (usageMode === "hypothetical") {
    measure = "usage_scenario"
  } else if (gaps) {
    measure = "gaps"
  } else if (coverage) {
    measure = "coverage"
  } else if (
    ranked.asksChange ||
    (asksWhy && billingRoute === "cost") ||
    (ranked.ranking !== null && ranked.ranking.mode !== "current")
  ) {
    measure = "spend_change"
  } else if (
    ranked.ranking?.mode === "current" ||
    ranked.hasCurrentSpend ||
    (rankedTarget && billingRoute === "cost")
  ) {
    measure = "current_spend"
  } else if (billingRoute === "cost") {
    measure = "total_spend"
  }

  const basis: CostBasis =
    ranked.basis !== "none"
      ? ranked.basis
      : billingRoute === "cost" || usageMode === "hypothetical"
        ? "monetary"
        : "none"

  return {
    scope,
    measure,
    direction: ranked.direction,
    basis,
    ranking,
    modeSwitch,
    ambiguousRanking: ranked.ambiguousRanking,
    coverage,
    gaps,
    asksWhy,
    priorPeriod,
    currentPeriod,
    refersPrevious,
    overallScope: scope === "all_models",
    explicitAllModels,
    hasTotalModifier,
    asksChange: ranked.asksChange,
    hasRelative: ranked.hasRelative,
    hasFastestGrowth: ranked.hasFastestGrowth,
    hasCurrentSpend: ranked.hasCurrentSpend,
    rankedTarget,
    targetText,
  }
}

export function parseCostIntent(
  question: string,
  options: {
    allowBareScenarioFollowUp?: boolean
    allowModelTokens?: boolean
  } = {}
): ParsedCostIntent {
  const normalized = question.replaceAll("％", "%")
  const mentionsUsage = usageWord.test(normalized)
  const enSanitized = normalized.replace(enNonBillingIdioms, " ")
  const asksBillingPayEarly = enBillingPayPattern.test(enSanitized)

  // Distinguish observed/historical premises ("We saw model-c usage rise by
  // 20%. What is the actual total cost change?", "check if X increased by 20%")
  // from hypothetical/future scenarios (including "What if... what is the total
  // cost change?", "If we increase..., what is the cost change?", or forecasts
  // mentioning "actual cost be" / "largest actual cost change").
  const withoutVerificationIf = normalized.replace(enVerificationIfMask, " ")
  const hasVerificationIf = verificationIfPattern.test(normalized)
  const hasObservedPremise = observedPremisePattern.test(normalized)
  const hasFutureConditionalModal =
    futureConditionalModalPattern.test(normalized)
  const hasPastObservedQuestion = pastObservedQuestionPattern.test(normalized)
  const hasObservedChangeMeasure =
    observedChangeMeasurePattern.test(normalized) && !hasFutureConditionalModal
  const hasDeclarativePastStatement =
    declarativePastStatementPattern.test(normalized)
  const hasStrongHypothetical = explicitHypotheticalCuePattern.test(
    withoutVerificationIf
  )
  const hasBareIf = /\bif\b/i.test(withoutVerificationIf)

  const hasPremiseSignal =
    mentionsUsage ||
    normalized.includes("%") ||
    hasVerificationIf ||
    hasObservedPremise ||
    hasDeclarativePastStatement

  const isObservedPremise =
    hasPremiseSignal &&
    !hasStrongHypothetical &&
    (hasPastObservedQuestion ||
      hasVerificationIf ||
      ((hasObservedPremise ||
        hasObservedChangeMeasure ||
        hasDeclarativePastStatement) &&
        !hasBareIf))

  const scenarioMatch = isObservedPremise
    ? null
    : matchUsageScenario(normalized, {
        allowBareFollowUp: options.allowBareScenarioFollowUp,
        allowModelTokens: options.allowModelTokens,
      })

  const hasHypotheticalFrame =
    !isObservedPremise &&
    (scenarioMatch !== null ||
      hypotheticalFramePattern.test(withoutVerificationIf))

  let usageMode: UsageMode
  let usageClause: ParsedUsageClause
  if (isObservedPremise) {
    usageMode = "observed_premise"
    usageClause = {
      kind: "historical_premise",
      plan: null,
      hasHypotheticalFrame: false,
      routesToCost: false,
      hasUsagePremise: mentionsUsage,
      allModelsInClause: false,
    }
  } else if (scenarioMatch) {
    usageMode = "hypothetical"
    usageClause = {
      kind: "hypothetical",
      plan: scenarioMatch.plan,
      hasHypotheticalFrame: true,
      routesToCost: true,
      hasUsagePremise: false,
      allModelsInClause: scenarioMatch.allModelsInClause,
    }
  } else if (hasHypotheticalFrame) {
    usageMode = "hypothetical"
    const routesToCost =
      (mentionsUsage &&
        (explicitSavingsAskPattern.test(normalized) ||
          asksBillingPayEarly ||
          normalized.includes("%") ||
          /\b(?:doubl(?:e|ed|es|ing)|tripl(?:e|ed|es|ing)|half|halv(?:e|ed|es|ing))\b|翻倍|减半/i.test(
            normalized
          ))) ||
      /\bhow\s+much\s+(?:could|would|can)\s+we\s+save\b.*\busage\b/i.test(
        normalized
      )
    usageClause = {
      kind: "hypothetical",
      plan: null,
      hasHypotheticalFrame: true,
      routesToCost,
      hasUsagePremise: false,
      allModelsInClause: false,
    }
  } else {
    usageMode = "none"
    usageClause = {
      kind: "none",
      plan: null,
      hasHypotheticalFrame: false,
      routesToCost: false,
      hasUsagePremise: false,
      allModelsInClause: false,
    }
  }

  const { billingRoute, asksBillingPay, asksBillingCharge } =
    classifyBillingRoute(
      question,
      usageClause,
      enSanitized,
      asksBillingPayEarly
    )
  const routesToCost = billingRoute === "cost" || billingRoute === "payment"

  const targetText = scenarioMatch
    ? scenarioMatch.residual
    : usageMode === "observed_premise"
      ? extractObservedMeasureText(normalized)
      : normalized

  const preliminaryRankedTarget =
    byStandaloneModel(targetText) ||
    (standaloneModelWords.test(targetText) &&
      fastestGrowthPattern.test(targetText)) ||
    rankCuePattern.test(targetText)

  const hasNamedModelHint =
    (billingRoute === "cost" || usageMode !== "none") &&
    !preliminaryRankedTarget &&
    hasSyntacticModelToken(normalized)

  const targetFields = analyzeTargetFields({
    targetText,
    billingRoute,
    usageMode,
    usageClause,
    hasTotalModifierFromClause:
      scenarioMatch?.hasTotalModifierInClause ?? false,
    explicitAllModelsFromClause: scenarioMatch?.allModelsInClause ?? false,
    hasNamedModel: hasNamedModelHint,
  })

  return {
    billingRoute,
    routesToCost,
    asksBillingCharge,
    usageMode,
    asksBillingPay,
    mentionsUsage,
    usageClause,
    ...targetFields,
  }
}

// Enrich a single authoritative parsed intent with the resolved model ID and
// masked text: billingRoute/routesToCost/usageClause remain locked to the
// initial parse while model-mask-sensitive target fields are re-derived once on
// the model-masked targetText (preventing model IDs like "model-growth",
// "model-missing", "model-previous", or "QWEN-MAX" from colliding with keywords).
export function enrichCostIntent(
  parsed: ParsedCostIntent,
  resolvedModel: string | null | undefined,
  maskedQuestion: string
): ParsedCostIntent {
  const model = typeof resolvedModel === "string" ? resolvedModel : undefined
  if (!model) {
    const scope = resolveScope({
      rankedTarget: parsed.rankedTarget,
      refersPrevious: parsed.refersPrevious,
      explicitAllModels: parsed.explicitAllModels,
      hasTotalModifier: parsed.hasTotalModifier,
      usageClause: parsed.usageClause,
      hasNamedModel: false,
    })
    return {
      ...parsed,
      scope,
      overallScope: scope === "all_models",
      resolvedModel: undefined,
      maskedQuestion,
    }
  }
  const maskedTargetText = parsed.usageClause.plan
    ? maskModelInText(parsed.targetText, model)
    : parsed.usageMode === "observed_premise"
      ? extractObservedMeasureText(maskedQuestion)
      : maskedQuestion
  const targetFields = analyzeTargetFields({
    targetText: maskedTargetText,
    billingRoute: parsed.billingRoute,
    usageMode: parsed.usageMode,
    usageClause: parsed.usageClause,
    hasTotalModifierFromClause:
      parsed.usageClause.kind === "hypothetical" && parsed.hasTotalModifier
        ? !totalModifierPattern.test(parsed.targetText)
        : false,
    explicitAllModelsFromClause: parsed.usageClause.allModelsInClause,
    hasNamedModel: true,
  })
  return {
    ...parsed,
    ...targetFields,
    resolvedModel: model,
    maskedQuestion,
  }
}
