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
export function outOfRange(question: string, model?: string | null) {
  const time = model
    ? question.toLowerCase().replaceAll(model.toLowerCase(), "")
    : question
  return /(?:昨|今|明|前)天|昨日|今日|一昨日|(?:这|本|上|下|近|先|今)(?:周|个?月|季度|年|週)|(?:过去|最近|近|直近|過去)\s*[\d一二三四五六七八九十]+\s*(?:天|日|周|週|个月|小时|時間|分钟)|\d{4}[-/.年]\d{1,2}|\d{1,2}月\d{1,2}日|\d{1,2}:\d\d|\b(?:today|yesterday|tomorrow|(?:past|last|this|next|previous)\s+(?:\d+\s+)?(?:minutes?|hours?|days?|weeks?|months?|quarters?|years?))\b/i.test(
    time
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
