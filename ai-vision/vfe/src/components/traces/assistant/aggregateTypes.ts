import type { ChartKind, Datum } from "./plot.ts"

export type Translate = (
  key: string,
  options?: Record<string, unknown>
) => string
export type AggregateReply = {
  topic: string
  text: string
  supported: boolean
  model?: string
  period?: "current" | "previous"
  chart?: { title: string; kind: ChartKind; rows: Datum[]; initial?: number }
  followUps?: string[]
}

// The database read covers only the selected and preceding equal windows.
// Never silently reinterpret an explicit calendar period as one of them.
// Check after masking any matched model ID (IDs can contain release dates).
export function outOfRange(q: string) {
  const year =
    /(?:^|[^a-z0-9])\d{4}(?![a-z0-9]|\s*(?:次|件|条|个|calls?|missing|tokens?|ms|%))/i
  return (
    year.test(q) ||
    /(?:昨|今|明|前)天|昨日|今日|一昨日|(?:去|明|前|昨|来|后)年|(?:这|本|上|下|近|先|今)(?:周|个?月|季度|年|週)|(?:过去|最近|近|直近|過去)\s*[\d一二三四五六七八九十]+\s*(?:天|日|周|週|个月|小时|時間|分钟)|\d{1,2}月\d{1,2}日|\d{1,2}:\d\d|\b(?:today|yesterday|tomorrow|(?:past|last|this|next|previous)\s+(?:\d+\s+)?(?:minutes?|hours?|days?|weeks?|months?|quarters?|years?))\b/i.test(
      q
    )
  )
}

// Both views have model groups, not a distinct-model count or individual
// events. Check the requested population before using a previous turn.
export function unsupportedDimension(q: string) {
  const countModels =
    /(?:多少|几)\s*(?:种|个|款|类)?(?:不同的?)?模型(?!调用)|模型(?:总?数|种类|有多少种|有几个)|モデル(?:数|の数|は何(?:種類|個|件))|何(?:種|個|件).*モデル|\b(?:how many|number of|count of)\s+(?:(?:different|distinct|unique)\s+)?(?:models|llms)\b|\b(?:model|llm) count\b/i
  const individual =
    /哪一?次模型调用|(?:哪(?:一?[次条个笔]|些)?|每[次条个笔]|单[次条个笔]|按)(?:调用|轨迹|请求|会话)|どの(?:呼び出し|トレース|リクエスト|セッション)|(?:呼び出し|トレース|リクエスト|セッション)(?:別|ごと|あたり)|\b(?:which|what|per|each|by)\s+(?:individual |model )?(?:calls?(?! count)|traces?|requests?|sessions?|spans?)\b/i
  const calendar =
    /哪一?[天日周月]|每天|按[天日周月]|日別|何日|どの日|\b(?:days?|weeks?|months?|daily|weekly|monthly)\b/i
  const minimum =
    /最[少低安小]|最も(?:少な|安)|\b(?:least|lowest|minimum|min|fewest|cheapest)\b/i
  return (
    countModels.test(q) ||
    individual.test(q) ||
    calendar.test(q) ||
    minimum.test(q)
  )
}

export const modelWords = /模型|モデル|\b(?:models?|llms?)\b/i
export const callWords = /调用|呼び出|\bcalls?\b/i
export const superlative =
  /最[多贵高大快慢长]|最も|\b(?:most|top|highest|largest|maximum|max|greatest|longest|busiest)\b/i

export function byModel(q: string) {
  return (
    modelWords.test(q) &&
    (superlative.test(q) ||
      /哪(?:个|些)模型|(?:[各每]个?|按|分)模型|排行|排名|分布|モデル別|どのモデル|大きいモデル|各モデル|\b(?:(?:which|each|by|across|per)\s+(?:models?|llms?)|rank\w*|breakdown)\b/i.test(
        q
      ))
  )
}

// Match IDs literally (never as user-supplied regular expressions). Prefer
// the longest overlapping ID. Null means a target was ambiguous or absent
// from the data, undefined means the question does not name a model.
export function modelMention(question: string, labels: (string | null)[]) {
  const input = question.toLowerCase()
  const matches = new Set<string>()
  const idChar = /[a-z0-9_/@:+-]/
  let rest = input
  for (const label of labels
    .filter((s): s is string => !!s)
    .sort((a, b) => b.length - a.length)) {
    const id = label.toLowerCase()
    let start = rest.indexOf(id)
    while (start >= 0) {
      const end = start + id.length
      if (
        !idChar.test(rest[start - 1] ?? "") &&
        !idChar.test(rest[end] ?? "") &&
        !(rest[end] === "." && idChar.test(rest[end + 1] ?? ""))
      ) {
        if (
          labels.some((other) => other !== label && other?.toLowerCase() === id)
        )
          return null
        matches.add(label)
        rest = rest.slice(0, start) + " ".repeat(id.length) + rest.slice(end)
      }
      start = rest.indexOf(id, end)
    }
  }
  const residual = rest
    .replace(/["“「\x60]\s+["”」\x60]/g, " ")
    .replace(
      /\b(?:year-over-year|period-over-period|per-model|hour-by-hour|what-if|top-\d+|p-?95|un[- ]?priced|non-billable)\b/g,
      " "
    )
  if (
    matches.size > 1 ||
    /[a-z0-9][/_:@-][a-z0-9]|["“「\x60][^"”」\x60]+["”」\x60]/.test(residual)
  )
    return null
  const explicit = residual.match(
    /(?:模型|モデル|\bmodel\b)\s*[:：]?\s*([a-z][\w.]*)/i
  )?.[1]
  if (
    !matches.size &&
    explicit &&
    !/^(?:is|was|has|had|did|are|do|does|with|in|for|by|on|at|the|and|that|last|this|each|from|or|to|costs?|contribut\w*|increas\w*|chang\w*|drove|grew|spent|spend\w*|usage|tokens?|charges?|calls?|account\w*|most|p95|latency|pricing|prices?|rank\w*|breakdown|volume|comparison|trend|growth|total|usd|id|driver\w*|needs?|lacks?|missing|generated|makes?|used|uses?|saw|added|would|can|saved|lead\w*)$/.test(
      explicit
    )
  )
    return null
  return matches.values().next().value
}
