import { formatDurationMs } from "../../traces-otel/format.ts"
import { normalizeP95, percentileTerms } from "./aggregateTypes.ts"
import {
  asksForLatency,
  errorTerms,
  localTopic,
  matchesCallType,
  mediaOutcome,
  mediaRefs,
  millisecondTerms,
  requestedCallType,
  requestedMedia,
  requestedRefs,
  skillFailureRefs,
  statusRanking,
  type Analysis,
  type CallMetrics,
  type Scope,
  type Topic,
} from "./analysis.ts"
import { archivedMeasures, insightAnswer } from "./insights.ts"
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
  topic: Exclude<Topic, MetricTopic>,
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
    case "media":
      return t("traceAssistant." + topic, {
        matched: topic === "skills" ? summary.skill_count : summary.media_count,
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
  const asksWhy = /\bwhy\b|cause|原因|为什么|为何|なぜ|根因/i.test(question)
  if (callType && topic && scope !== "spans")
    return missing(topic === "errors" ? "rootStatus" : "callScope")
  const stats = callType ? snapshot.byType[callType] : snapshot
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
    const ranking =
      !explicit.size && metric ? statusRanking(question) : undefined
    const asksStatus = !!ranking || /状态|status|状態/i.test(question)
    const target = pronounTarget(question)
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
      return {
        question,
        text,
        topic: null,
        refs: [ref],
        supported:
          supported && !asksWhy && (!asksStatus || row.status !== "unknown"),
      }
    }
  }
  if (!topic) return missing("unsupported")
  const canCompare = !!stats.okMeasured && !!stats.errorMeasured
  let refs = topic === "overview" ? [] : stats[topic]
  if (topic === "compare" && !canCompare) refs = []
  let text = metric
    ? metricAnswer(topic, stats, t, callType)
    : localAnswer(topic, stats, scope, t)
  if (topic === "media" && !suggestion) {
    const requested = requestedMedia(question)
    const outcome = mediaOutcome(question)
    if (outcome === null) return missing("unsupportedMediaOutcome")
    if (statusRanking(question)) return missing("unsupported")
    if (requested.length || outcome) {
      const hits = mediaRefs(rows, callType, requested, outcome)
      refs = hits.slice(0, 5)
      const kinds = requested.length
        ? requested.map((kind) => t("traceAssistant.kinds." + kind)).join(" / ")
        : t("traceAssistant.anyMedia")
      text = outcome
        ? t("traceAssistant.mediaOutcome", {
            matched: hits.length,
            kinds,
            status: t("traceAssistant.status." + outcome),
          })
        : t("traceAssistant.mediaMatch", { matched: hits.length, kinds })
    }
  }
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
  return { question, text, topic, refs, supported: supported && !asksWhy }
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

// History freezes local measurements as text. Never archive row names or IDs.
export function archiveLocalAnswer(
  answer: Answer,
  rows: EvidenceRow[],
  t: Translate
): Answer {
  const ranking = answer.refs.flatMap((ref) => {
    const row = rows[ref - 1]
    if (!row) return []
    if (answer.topic === "tokens" && row.tokens !== null)
      return [
        "[" +
          ref +
          "] · " +
          t("traceLabels.tokenCountValue", { count: row.tokens }),
      ]
    if (answer.topic === "latency" && row.durationMs !== null)
      return ["[" + ref + "] · " + formatDurationMs(row.durationMs)]
    return []
  })
  ranking.push(...archivedMeasures(answer, rows.length, t))
  return ranking.length
    ? { ...answer, text: [answer.text, ...ranking].join("\n") }
    : answer
}
