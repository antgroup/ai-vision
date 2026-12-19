// A billing period ("in the last 24 hours") or a billed item ("on input
// tokens") doesn't say what was spent. Only exempt explicit measurements.
const englishTokens = "(?:(?:input|output|reasoning) )?tokens?"
const spendUnit = `(?:time|hours?|minutes?|seconds?|milliseconds?|ms|${englishTokens})`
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
  count: string,
  after: string,
  context: boolean
) {
  if (countedNoun.test(unit + after)) return false
  if (unit === "元") return context || !/^[一二三四五六七八九几点]$/.test(count)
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

function asksAmount(action: string, quantity: string, unit: string) {
  if (action.startsWith("花费") || action.endsWith("付钱")) return true
  if (payment.test(action)) return !!quantity || /^[吗呢]$/.test(unit)
  if (quantity === "多少")
    return /^(?:$|来着|左右|[呢吗吧啊呀对才算合够能可要还都这:])/.test(unit)
  return (
    !!quantity && !action.includes("金额") && /^[呢吗吧啊呀对]{0,2}$/.test(unit)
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
  const action = match[0]
  const tail = match.input.slice(match.index + action.length).trimStart()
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
  if (/^钱(?!包)/.test(unit)) return "cost"
  if (match.groups?.debit) {
    if (!account.test(match.input)) return "unknown"
    // A balance deduction asks for money unless the unit identifies a count.
    if (quantity === "多少")
      return countedNoun.test(unit) ? "measurement" : "cost"
  }
  // Only a recognized unit can continue an amount question across whitespace.
  const attached = suffix.split(/\s/, 1)[0]
  return asksAmount(action, quantity, attached) ? "cost" : "unknown"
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
