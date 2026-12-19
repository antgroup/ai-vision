// A billing period ("in the last 24 hours") or a billed item ("on input
// tokens") doesn't say what was spent. Only exempt explicit measurements.
const spendUnit =
  "(?:time|hours?|minutes?|seconds?|milliseconds?|ms|(?:(?:input|output|reasoning) )?tokens?)"
const measuredSpend = new RegExp(
  [
    `\\bhow (?:long|(?:many|much) ${spendUnit})\\b`,
    `\\b${spendUnit} (?:(?:was|were|is|are) )?spent\\b`,
    `\\b(?:spend(?:ing)?|spent) (?:(?:the most|the least|more|less|fewer|\\d+) )?${spendUnit}\\b`,
  ].join("|"),
  "i"
)

type SpendIntent = "measurement" | "cost" | "payment" | "unknown"

const numeral =
  /[零〇一二两三四五六七八九十百千万亿]+(?:几[十百千万亿]?)?|\d+(?:,\d{3})*(?:\.\d+)?[百千万亿k]?/i
const count = `(?:多长|半|点|这么多|那么多|好多|不少|上[百千万亿]|(?:多少|好几|几|数)[十百千万亿k]?|${numeral.source})多?`
const leadingCount = new RegExp(`^${count}`, "i")
const duration = /^(?:时间|多久|(?:个[半多]?)?(?:毫秒|秒|分钟|小时|钟头|星期))/
const tokenCount =
  /^(?:[个枚])?(?:输入(?:和输出)?|输出|推理|模型|总|缓存(?:命中|读取|写入)?)?(?:tokens?\b|令牌|词元)/i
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
const amounts = new RegExp(
  `(?:([¥$]|${currency})\\s*)?(${count})(?:\\s*(${currency}|[个块分角毛]?钱(?!包)|[元块毛角]))?`,
  "gi"
)

// A unit may be part of a longer non-monetary word (二元组, 两块 GPU).
// Bare 元 or 块 needs a price context when it could mean a count.
function moneyUnit(
  unit: string,
  count: string,
  after: string,
  context: boolean
) {
  if (unit === "元") {
    if (/^(?:素|数据|组|特征|索引|运算|分类|表达式)/.test(after)) return false
    return context || !/^[一二三四五六七八九几点]$/.test(count)
  }
  if (unit === "块" && /^(?:[a-z]|磁盘|显卡|硬盘|显存|内存)/i.test(after))
    return false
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
  const [text, prefix, number, unit] = match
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

function asksAmount(action: string, quantity: string, unit: string) {
  if (action.startsWith("花费") || action.endsWith("付钱")) return true
  if (payment.test(action)) return !!quantity || /^[吗呢]$/.test(unit)
  if (quantity === "多少")
    return /^(?:$|来着|左右|[呢吗吧啊呀对才算合够能可要还都这:])/.test(unit)
  return (
    !!quantity && !action.includes("金额") && /^[呢吗吧啊呀对]{0,2}$/.test(unit)
  )
}

function isMeasurement(quantity: string, unit: string) {
  const full = unit.includes("\n") ? compact(unit) : unit
  if (duration.test(full) || tokenCount.test(full)) return true
  return !!quantity && otherCount.test(full)
}

function compact(text: string) {
  return text.replace(/\s+/g, " ").replace(/(?<![a-z]) | (?!\w)/gi, "")
}

// Only a recognized unit can continue on the next line. In
// "账户余额扣了多少\n请给出明细", the first line still asks for an amount.
function actionIntent(match: RegExpExecArray): SpendIntent {
  const action = match[0]
  const tail = match.input.slice(match.index + action.length).trimStart()
  const quantity = tail.match(leadingCount)?.[0] ?? ""
  const unit = tail.slice(quantity.length)
  if (isMeasurement(quantity, unit)) return "measurement"
  if (/^钱(?!包)/.test(unit)) return "cost"
  if (match.groups?.debit && !account.test(match.input)) return "unknown"
  const line = unit.split("\n", 1)[0]
  return asksAmount(action, quantity, line) ? "cost" : "unknown"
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

// Keep pricing questions and any pending excerpt consent on the local path.
export function costIntent(question: string): SpendIntent {
  const intent = chineseIntent(question)
  if (intent === "payment" || intent === "cost") return intent
  if (/\bhow much (?:could|would|can) we save\b.*\busage\b/i.test(question))
    return "cost"
  if (
    /费用|成本|总额|价格|定价|计费|计价|缺价|单价|账单|多少钱|省多少钱|最贵|开销|人民币|(?:美|欧|日)元|[能可]省多少|費用|料金|コスト|課金|いくら|何円|請求額/i.test(
      question
    )
  )
    return "cost"
  if (
    /\b(?:costs?|prices?|pricing|unpriced|bills?|billed|billing|charges?|expensive|savings|save money|money spent|dollars?|usd|cny|jpy|eur)\b/i.test(
      question
    )
  )
    return "cost"
  if (
    /花钱|(?:怎么|如何|按什么|是否)收费|收费(?:吗|标准)|(?:^|[\s\p{P}])(?:总|合计|结算|消费)?金额[呢啊呀吗]?[？?]/u.test(
      question
    )
  )
    return "cost"
  if (
    /\b(?:spend(?:ing)?|spent)\b/i.test(question) &&
    !measuredSpend.test(question.replace(/\s+/g, " "))
  )
    return "cost"
  return intent
}

export function asksCost(question: string) {
  const intent = costIntent(question)
  return intent === "cost" || intent === "payment"
}
