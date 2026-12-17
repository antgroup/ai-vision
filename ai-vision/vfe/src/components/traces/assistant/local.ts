import { formatDurationMs } from "../../traces-otel/format.ts"
import { normalizeP95, percentileTerms } from "./aggregateTypes.ts"
import {
  asksForLatency,
  errorTerms,
  localTopic,
  matchesCallType,
  mediaOutcome,
  matchingRefs,
  type CallFilters,
  millisecondTerms,
  requestedCallType,
  requestedMedia,
  requestedOrder,
  requestedRefs,
  skillFailureRefs,
  statusRanking,
  type Analysis,
  type CallMetrics,
  type Scope,
  type Topic,
} from "./analysis.ts"
import { insightAnswer } from "./insights.ts"
import type { Answer } from "./answers"
import type { EvidenceRow } from "./evidence"

type Translate = (key: string, values?: Record<string, unknown>) => string

type MetricTopic = "latency" | "tokens" | "errors"

function metricAnswer(
  topic: MetricTopic,
  { summary, total, meanMs }: CallMetrics,
  t: Translate,
  callType?: ReturnType<typeof requestedCallType>
) {
  switch (topic) {
    case "latency":
      return summary.duration_count
        ? t("traceAssistant.duration", {
            measured: summary.duration_count,
            total,
            p95: formatDurationMs(summary.duration_p95_ms),
            mean: formatDurationMs(meanMs),
          })
        : t("traceAssistant.noDuration")
    case "errors":
      if (!callType && !summary.status_count)
        return t("traceAssistant.noStatus")
      return t(
        callType === "tool"
          ? "traceAssistant.toolFailures"
          : callType === "model"
            ? "traceAssistant.modelFailures"
            : "traceAssistant.failures",
        { total, measured: summary.status_count, errors: summary.error_count }
      )
    case "tokens":
      return summary.tokens_count
        ? t("traceAssistant.usage", { measured: summary.tokens_count, total })
        : t("traceAssistant.noUsage")
  }
}

function localAnswer(
  topic: Exclude<Topic, MetricTopic | "media">,
  stats: CallMetrics,
  scope: Scope,
  t: Translate
) {
  const { total, summary } = stats
  switch (topic) {
    case "sequence":
      return stats.timed
        ? t(
            scope === "session"
              ? "traceAssistant.sessionTimeline"
              : "traceAssistant.timeline",
            {
              measured: stats.timed,
              total,
              shown: stats.sequence.length,
            }
          )
        : t("traceAssistant.noTime")
    case "skills":
      return t("traceAssistant.skills", {
        matched: summary.skill_count,
        total,
      })
    case "recovery":
      return stats.recovery.length
        ? t("traceAssistant.recovery", {
            failed: stats.recovery[0],
            later: stats.recovery[1],
          })
        : t("traceAssistant.noRecovery")
    case "compare":
      return stats.okMeasured && stats.errorMeasured
        ? t("traceAssistant.comparison", {
            ok: stats.okMeasured,
            failed: stats.errorMeasured,
            okMean: formatDurationMs(stats.okMean),
            failedMean: formatDurationMs(stats.errorMean),
          })
        : t("traceAssistant.noComparison")
    case "overview":
      return [
        metricAnswer("latency", stats, t),
        metricAnswer("errors", stats, t),
      ].join("\n")
  }
}

// "Its" can refer to a call selected earlier in this question. Look for a
// subject before the pronoun, leaving "What error did it report?" as a follow-up.
function pronounTarget(question: string) {
  const pronoun =
    /它|这次调用|这一轮|这条记录|\bits?\b|\bthat (?:call|tool|model|turn|span)\b|その(?:呼び出し|ターン|ツール|モデル)|それ(?!ぞれ)/i.exec(
      question
    )
  if (!pronoun) return
  const subject = question.slice(0, pronoun.index)
  const record =
    /\b(?:tools?|models?|llms?|calls?|spans?|steps?|records?|traces?|turns?)\b|工具|模型|调用|记录|ツール|モデル|呼び出し|ターン/i.test(
      subject
    )
  const selection =
    /哪|どの|どれ|どちら|いずれ|何番目/.test(subject) ||
    (/\b(?:which|what)\b/i.test(subject) &&
      (record || /\b(?:ones?|failed|fails?)\b/i.test(subject)))
  return selection || (record && errorTerms.test(subject))
    ? "current"
    : "previous"
}

const causeTerms = /\bwhy\b|cause|原因|为什么|为何|なぜ|根因/i
const unknownOutcome =
  /\bunknown\b|\b(?:missing|unreported) (?:status(?:es)?|outcomes?)\b|状态(?:不明|未上报)|未知(?:状态)?|(?:状態|ステータス)(?:が|は)?不明|不明な(?:状態|ステータス)/gi

// A fresh question starts a fresh search. Only explicit refinements carry
// criteria from the preceding local answer, never from a model or a journal.
const followUp =
  /^(?:(?:what|how) about\b|and\b|(?:(?:show|list) )?(?:only|just)\b|now\b|(?:sort|order)\b|其中|这些|那|只(?:看|显示|要)|仅(?:限|看|显示)|改[为成]|换成|そのうち|では|じゃあ)|\b(?:ones?|(?:among|of) (?:those|these|them|the above)|instead)\b|呢[？?]?$|だけ|は[？?]$/i

function criteria(
  question: string,
  topic: Topic | null,
  type: CallFilters["type"],
  previous?: CallFilters
): CallFilters | null | undefined {
  const prior = followUp.test(question) ? previous : undefined
  if (topic === "compare" && requestedMedia(question).length) return null
  // Parse the explicit unknown outcome before testing negation (e.g. 未知).
  const rest = question.replace(unknownOutcome, "")
  const result = mediaOutcome(rest)
  if (rest !== question && result !== undefined) return null
  // Do not invert a negation to failure, or confuse a successful root
  // mentioned in a separate clause with a choice of both outcomes.
  if (result === null) {
    const ambiguous =
      topic === "errors" &&
      rest
        .split(/[.,;:!?，。；：！？、]/)
        .some(
          (clause) => errorTerms.test(clause) && mediaOutcome(clause) === null
        )
    return topic === "media" || prior || ambiguous ? null : undefined
  }
  const outcome = rest !== question ? "unknown" : result
  // "Did the slowest image tool fail?" asks about the winner, not the
  // slowest failure. Do not silently turn a status lookup into a filter.
  const ranking = statusRanking(question)
  if (
    outcome &&
    (ranking === "latency" || ranking === "tokens") &&
    /(?:^|\band |[?.] +)(?:did|was|has|is|were|are)\b|是否|了吗|有没有|未知吗|ですか|しましたか/i.test(
      question
    )
  )
    return topic === "media" || prior ? null : undefined
  const sort =
    /\b(?:sort|order)(?:ed)? (?:those |them )?by (duration|latency|tokens?)\b/i.exec(
      question
    )
  const order = sort
    ? /^token/i.test(sort[1])
      ? "tokens"
      : "durationMs"
    : requestedOrder(question)
  const refine =
    prior &&
    (type || outcome || order) &&
    (!topic || topic === "errors" || topic === "overview" || order)
  const direct =
    (outcome === "unknown" && (!topic || order)) ||
    (outcome && topic === "overview") ||
    (!topic &&
      ((outcome && (type || /\bcalls?\b|调用|呼び出し/i.test(question))) ||
        (type &&
          /^(?:show|list)(?: me)?(?: all)? (?:tool|model)(?:s| calls?)?[.?]?$/i.test(
            question
          ))))
  if (topic !== "media" && !refine && !direct)
    return outcome === "unknown" ? null : undefined
  const clearTool =
    (type && type !== "tool") ||
    /\b(?:all|any) (?:tools?|calls?)\b|(?:所有|全部)工具|(?:すべて|全て)のツール/i.test(
      question
    )
  return {
    type: type ?? prior?.type ?? null,
    tool: clearTool ? undefined : prior?.tool,
    outcome: outcome ?? prior?.outcome,
    media: topic === "media" ? requestedMedia(question) : prior?.media,
    order: order ?? prior?.order,
  }
}

export function filteredAnswer(
  question: string,
  rows: EvidenceRow[],
  filters: CallFilters,
  t: Translate
): Answer {
  const hits = matchingRefs(rows, filters)
  const { outcome, media, order } = filters
  const asksWhy = causeTerms.test(question)
  const kinds = media?.length
    ? media.map((kind) => t("traceAssistant.kinds." + kind)).join(" / ")
    : t("traceAssistant.anyMedia")
  let text = !media
    ? t("traceAssistant.filters.match", { matched: hits.length })
    : !media.length && !filters.type && !outcome && !order
      ? t("traceAssistant.media", { matched: hits.length, total: rows.length })
      : outcome
        ? t("traceAssistant.mediaOutcome", {
            matched: hits.length,
            kinds,
            status: t("traceAssistant.status." + outcome),
          })
        : t("traceAssistant.mediaMatch", { matched: hits.length, kinds })
  if (filters.type) {
    const unknown = rows.filter(
      (row) => !row.callType || row.callType === "unknown"
    ).length
    if (unknown)
      text += "\n" + t("traceAssistant.unknownCallTypes", { unknown })
  }
  if (order) text += "\n" + t("traceAssistant.filters.measured")
  if (asksWhy) text += "\n" + t("traceAssistant.causeLimit")
  return {
    question,
    topic: media ? "media" : outcome === "error" ? "errors" : null,
    text,
    selection: { filters, total: hits.length },
    refs: hits.slice(0, 5),
    supported: hits.length > 0 && !asksWhy,
  }
}

// Only resolve a follow-up to an unambiguous citation in this snapshot.
// Ref numbers are local positions, never a database key or a span id.
export function answerLocally({
  question,
  suggestion,
  scope,
  rows,
  stats: snapshot,
  previous,
  t,
}: {
  question: string
  suggestion?: Topic
  scope: Scope
  rows: EvidenceRow[]
  stats: Analysis
  previous?: Answer
  t: Translate
}): Answer {
  const missing = (key: string): Answer => ({
    question,
    text: t("traceAssistant." + key),
    refs: [],
    topic: null,
    supported: false,
  })
  const normalized = normalizeP95(question)
  if (percentileTerms.test(normalized)) return missing("unsupportedPercentile")
  if (!suggestion) {
    const insight = insightAnswer(normalized, scope, snapshot, t)
    if (insight) return { ...insight, question }
  }
  const topic = suggestion ?? localTopic(normalized, scope)
  const metric = topic === "latency" || topic === "tokens" || topic === "errors"
  const callType = suggestion ? null : requestedCallType(question)
  const asksWhy = causeTerms.test(question)
  if (scope !== "spans" && (topic === "media" || (topic && callType)))
    return missing(topic === "errors" ? "rootStatus" : "callScope")
  const stats = callType ? snapshot.byType[callType] : snapshot
  // The error follow-up asks "Which ones?" about the current selection.
  const prior = previous?.selection?.filters
  if (scope === "spans" && suggestion === "errors" && prior)
    return filteredAnswer(question, rows, { ...prior, outcome: "error" }, t)
  if (!suggestion) {
    const explicit = requestedRefs(question, scope)
    if (!explicit.size && topic === "skills" && errorTerms.test(question)) {
      if (scope !== "spans") return missing("callScope")
      const hits = skillFailureRefs(rows, question)
      return {
        question,
        topic: "skills",
        refs: hits.slice(0, 5),
        text:
          t("traceAssistant.skillFailures", { matched: hits.length }) +
          (asksWhy ? "\n" + t("traceAssistant.causeLimit") : ""),
        supported: hits.length > 0 && !asksWhy,
      }
    }
    const target = pronounTarget(question)
    if (!explicit.size && scope === "spans" && target !== "previous") {
      const filters = criteria(question, topic, callType, prior)
      if (filters === null) return missing("unsupportedMediaOutcome")
      if (filters) return filteredAnswer(question, rows, filters, t)
    }
    const ranking =
      !explicit.size && metric ? statusRanking(question) : undefined
    const asksStatus = !!ranking || /状态|status|状態/i.test(question)
    if (ranking) {
      const [first, next] = stats[ranking]
      const tokens =
        ranking === "tokens" ||
        ranking === "failedTokens" ||
        ranking === "okTokens"
      if (!first && ranking !== "tokens" && ranking !== "latency")
        return missing("noRankedOutcome")
      if (!first) return missing(tokens ? "noUsage" : "noDuration")
      const field = tokens ? "tokens" : "durationMs"
      if (next && rows[first - 1][field] === rows[next - 1][field])
        return missing("ambiguous")
    }
    // A status check on the winner must never select an unrelated failure.
    const selected = ranking
      ? stats[ranking][0]
      : target === "current" && topic === "errors" && stats.errors.length === 1
        ? stats.errors[0]
        : undefined
    if (explicit.size > 1) return missing("singleRecord")
    if (
      explicit.size ||
      selected ||
      (target === "previous" &&
        (metric || asksStatus || topic === "skills" || topic === "media"))
    ) {
      if (
        !metric &&
        (topic || (!asksStatus && !/详情|情况|detail|詳細/i.test(question)))
      )
        return missing("singleRecord")
      const ref =
        explicit.values().next().value ??
        selected ??
        (previous?.refs.length === 1 ? previous.refs[0] : undefined)
      if (ref === undefined) return missing("ambiguous")
      const row = rows[ref - 1]
      if (!row) return missing("unknownRef")
      if (!matchesCallType(row, callType)) return missing("callTypeMismatch")
      const status = t("traceAssistant.status." + row.status)
      const tokens =
        row.tokens?.toLocaleString() ?? t("traceAssistant.unreported")
      const duration =
        row.durationMs === null
          ? t("traceAssistant.unreported")
          : millisecondTerms.test(question)
            ? row.durationMs + "ms"
            : formatDurationMs(row.durationMs)
      const text =
        t("traceAssistant.detail", { ref, status, tokens, duration }) +
        (asksWhy ? "\n" + t("traceAssistant.causeLimit") : "")
      const supported =
        topic === "latency" || (selected && asksForLatency(question))
          ? row.durationMs !== null
          : topic === "tokens"
            ? row.tokens !== null
            : topic === "errors"
              ? row.status !== "unknown"
              : true
      // Keep a single winner for status questions. A ranked outcome
      // cohort can also be expanded or refined without losing that answer.
      let selection: Answer["selection"]
      if (
        scope === "spans" &&
        ranking &&
        ranking !== "latency" &&
        ranking !== "tokens"
      ) {
        const filters: CallFilters = {
          type: callType,
          order: requestedOrder(question),
          outcome: row.status,
        }
        selection = { filters, total: matchingRefs(rows, filters).length }
      }
      return {
        question,
        text,
        topic: null,
        refs: [ref],
        selection,
        supported:
          supported && !asksWhy && (!asksStatus || row.status !== "unknown"),
      }
    }
  }
  if (!topic) return missing("unsupported")
  if (topic === "media")
    return filteredAnswer(
      question,
      rows,
      { type: null, ...prior, media: [] },
      t
    )
  const canCompare = !!stats.okMeasured && !!stats.errorMeasured
  let refs = topic === "overview" ? [] : stats[topic]
  if (topic === "compare" && !canCompare) refs = []
  let text = metric
    ? metricAnswer(topic, stats, t, callType)
    : localAnswer(topic, stats, scope, t)
  if (callType && snapshot.unknownCallTypes)
    text +=
      "\n" +
      t("traceAssistant.unknownCallTypes", {
        unknown: snapshot.unknownCallTypes,
      })
  if (asksWhy) text += "\n" + t("traceAssistant.causeLimit")
  const supported =
    topic === "overview"
      ? !!(stats.summary.duration_count || stats.summary.status_count)
      : topic === "errors"
        ? !!stats.summary.status_count
        : !!refs.length
  const selection: Answer["selection"] =
    topic === "errors" && scope === "spans" && !asksWhy
      ? {
          filters: { type: callType, outcome: "error" },
          total: stats.summary.error_count,
        }
      : undefined
  return {
    question,
    text,
    topic,
    refs,
    supported: supported && !asksWhy,
    selection,
  }
}

export function topics(rows: EvidenceRow[], scope: Scope): Topic[] {
  const available: Topic[] = []
  const failure = rows.some((r) => r.status === "error")
  if (failure) available.push("errors")
  if (scope === "session" && rows.some((r) => r.startMs !== null))
    available.push("sequence")
  if (rows.some((row) => row.durationMs !== null)) available.push("latency")
  if (rows.some((r) => r.skill)) available.push("skills")
  if (rows.some((r) => r.media?.length)) available.push("media")
  if (scope === "spans" && rows.some((r) => r.startMs !== null))
    available.push("sequence")
  if (rows.some((r) => r.tokens !== null)) available.push("tokens")
  if (
    rows.some((r) => r.status === "error" && r.durationMs !== null) &&
    rows.some((r) => r.status === "ok" && r.durationMs !== null)
  )
    available.push("compare")
  if (!failure && rows.some((r) => r.status === "ok")) available.push("errors")
  if (scope === "session" && failure && rows.some((r) => r.status === "ok"))
    available.push("recovery")
  if (available.length < 3) available.push("overview")
  return available
}
