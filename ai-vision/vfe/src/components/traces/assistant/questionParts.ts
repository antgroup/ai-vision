// Identify percentile values without treating e.g. P99 as an unknown model.
const percentile =
  /(?:\bp[ -]?(\d+(?:\.\d+)?)\b|(?<![\d.])(\d+(?:\.\d+)?)(?:st|nd|rd|th)?\s*(?:percentiles?\b|百分位|分位|パーセンタイル))/gi
export function requestedPercentiles(question: string) {
  return [
    ...new Set(Array.from(question.matchAll(percentile), (m) => m[1] ?? m[2])),
  ]
}

// Only mask identifiers with a namespace or an embedded release date.
// A bare date must remain visible to the calendar parser.
export function protectIds(question: string) {
  return question.replace(
    /[a-z][\w.:+-]*(?:\/[\w.:-]+)+|[a-z][\w.:+-]*-\d{4}-\d\d-\d\d[\w.-]*/gi,
    (id) => " ".repeat(id.length)
  )
}

// A short correction can qualify an unconfirmed month without committing it.
const compactId = /\b[a-z][\w./+-]*\d[\w./+-]*\b/i
export function modelCorrection(text: string) {
  const id = text.match(compactId)?.[0]
  if (!id || requestedPercentiles(text).length) return
  const rest = text.replace(compactId, " ").trim()
  if (
    !/^(?:那|那么|只看|では|じゃあ|what about|how about)?\s*(?:呢|は)?[?？]?$/i.test(
      rest
    )
  )
    return
  return (question: string) =>
    compactId.test(question)
      ? question.replace(compactId, id)
      : id + " " + question
}
