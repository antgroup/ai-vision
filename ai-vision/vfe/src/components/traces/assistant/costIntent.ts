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

const chineseQuantity =
  /多长|半|上[百千万亿]|[零〇一二两三四五六七八九十百千万亿几数]+多?|(?:多少|好几|\d+(?:,\d{3})*(?:\.\d+)?)(?:\s*[百千万亿k])?多?/
const chineseDuration =
  /时间|多久|(?:个\s*(?:[半多]\s*)?)?(?:毫秒|秒|分钟|小时|钟头|星期)/
const chineseTokenCount =
  /(?:[个枚]\s*)?(?:(?:输入|输出|推理|缓存)\s*)?(?:tokens?\b|令牌|词元)/
const chineseUnit = `${chineseDuration.source}|${chineseTokenCount.source}`
// Require a quantity before 天 and 个月 so 花费天价 still asks about money.
const chineseMeasuredSpend = new RegExp(
  `(?:花费[了的]?|花了)\\s*(?:${chineseUnit}|` +
    `(?:(?:大约|约|超过)\\s*)?(?:${chineseQuantity.source})\\s*` +
    `(?:${chineseUnit}|天|个\\s*(?:[半多]\\s*)?月))`,
  "gi"
)
const chineseMixedBilling =
  /(?:怎么|如何|按什么|是否)收费|收费(?:吗|标准|[了是为]?\s*多少)|(?:支付(?:金额)?|耗资)[了是为]?\s*多少|(?:多少|几)\s*元(?=$|[\s\p{P}])/u
const chineseAmountQuestion =
  /(?:^|[\s\p{P}])(?:总|合计|计费|账单|结算|消费)?金额(?:[是为]?\s*多少|[？?])/u
// Require an amount question so payment APIs and balance lookups stay ordinary.
const chinesePaymentQuestion =
  /(?:付款|实付|实际付|扣款|扣费|(?:账户|余额)[中里]?被?扣[除减]?)(?:金额)?(?:\s*[了是为])?\s*多少(?=$|[\s\p{P}元块呢啊呀])/u

// Keep pricing questions and any pending excerpt consent on the local path.
export function asksCost(question: string) {
  if (/\bhow much (?:could|would|can) we save\b.*\busage\b/i.test(question))
    return true
  if (
    /费用|成本|总额|价格|定价|计费|计价|缺价|单价|账单|多少钱|省多少钱|最贵|开销|人民币|(?:美|欧|日)元|花(?:了|费)[^？?]*(?:钱|(?<!词)元|块)|[能可]省多少|費用|料金|コスト|課金|いくら|何円|請求額/i.test(
      question
    )
  )
    return true
  if (
    /\b(?:costs?|prices?|pricing|unpriced|bills?|billed|billing|charges?|expensive|savings|save money|money spent|dollars?|usd|cny|jpy|eur)\b/i.test(
      question
    )
  )
    return true
  // Keep a separate billing clause local without changing standalone queries.
  const remaining = question.replace(chineseMeasuredSpend, " ")
  if (/花费|花了\s*(?:多少|几)/.test(remaining)) return true
  if (
    remaining !== question &&
    (chineseMixedBilling.test(remaining) ||
      chineseAmountQuestion.test(remaining) ||
      chinesePaymentQuestion.test(remaining))
  )
    return true
  return (
    /\b(?:spend(?:ing)?|spent)\b/i.test(question) &&
    !measuredSpend.test(question.replace(/\s+/g, " "))
  )
}
