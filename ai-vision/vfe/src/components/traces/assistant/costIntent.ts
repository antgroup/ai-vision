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

// Keep pricing questions and any pending excerpt consent on the local path.
export function asksCost(question: string) {
  if (/\bhow much (?:could|would|can) we save\b.*\busage\b/i.test(question))
    return true
  if (
    /费用|成本|总额|价格|定价|计费|计价|缺价|单价|账单|多少钱|省多少钱|最贵|开销|人民币|(?:美|欧|日)元|花(?:了|费)[^？?]*(?:钱|元|块)|[能可]省多少|費用|料金|コスト|課金|いくら|何円|請求額/i.test(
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
  if (/花费|花了\s*(?:多少|几)/.test(question))
    return !/(?:花费[了的]?|花了)\s*(?:多少|多长|几|\d+)?\s*(?:时间|多久|秒|毫秒|分钟|小时|(?:输入|输出)?\s*(?:tokens?|令牌))/i.test(
      question
    )
  return (
    /\b(?:spend(?:ing)?|spent)\b/i.test(question) &&
    !measuredSpend.test(question.replace(/\s+/g, " "))
  )
}
