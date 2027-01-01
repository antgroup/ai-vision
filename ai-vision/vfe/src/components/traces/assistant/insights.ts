import {
  asksForComparison,
  errorTerms,
  requestedRefs,
  type Analysis,
  type ConsecutiveToolFailureRun,
  type GroupKind,
  type GroupStats,
  type Scope,
} from "./analysis.ts"
import type { Answer } from "./answers"
import { formatDurationMs } from "../../traces-otel/format.ts"

type Translate = (key: string, values?: Record<string, unknown>) => string
type Sort = "rate" | "errors" | "latency" | "tokens" | "count"
export type Insight =
  | `${GroupKind}-${Sort}`
  | "coverage"
  | "peak"
  | "longTail"
  | "tool-consecutive"
export type Breakdown = {
  kind: GroupKind
  sort: Sort
  groups: GroupStats[]
}
export type ConsecutiveFailuresView = {
  runs: ConsecutiveToolFailureRun[]
  totals: Record<string, { errors: number; knownStatus: number; total: number }>
}
const kinds = ["tool", "model", "mcp", "skill", "media"] as const
const byKind: Record<GroupKind, RegExp> = {
  tool: /\btools?\b|工具|ツール/i,
  model: /\b(?:models?|llms?)\b|模型|モデル/i,
  mcp: /mcp/i,
  skill: /skills?|技能|スキル/i,
  media: /\bmedia\b|附件|多媒体|媒体类型|添付|メディア/i,
}
const groupRequest =
  /\b(?:by|each|per)\s+(?:tool|model|llm|mcp|skill|media)|\b(?:grouped|breakdown|break down|repeatedly|keep failing|repeated failures)\b|按\s*(工具|模型|技能|媒体|附件|MCP|Skill)|分组|分别|各个?|重复|反复|別|ごと|グループ|繰り返/i
const errorRate =
  /\b(?:failure|error|exception)[\s-]+rates?\b|(?:失败|错误|报错|出错|异常|失敗|エラー|例外)\s*率/i
const consecutiveToolFailures =
  /\b(?:consecutive|back[- ]to[- ]back|adjacent|in a row)\b.*\b(?:fail\w*|error\w*|exception\w*)\b|\b(?:fail\w*|error\w*|exception\w*)\b.*\b(?:consecutive|back[- ]to[- ]back|adjacent|in a row)\b|连续.{0,8}(?:失败|错误|报错|出错|异常)|(?:失败|错误|报错|出错|异常).{0,6}连续|連続.{0,8}(?:失敗|エラー|例外)/i

// Explicit record references, filters and ordinary top-call rankings retain
// their existing semantics. Only grouped requests aggregate across labels.
export function insightFor(question: string): Insight | undefined {
  if (requestedRefs(question).size) return
  if (consecutiveToolFailures.test(question)) return "tool-consecutive"
  if (
    /data (?:quality|coverage)|missing (?:measurements|fields)|数据质量|数据覆盖|哪些指标缺失|データの網羅率|未計測の項目/i.test(
      question
    )
  )
    return "coverage"
  const rate = errorRate.test(question)
  if (!rate && (!groupRequest.test(question) || asksForComparison(question)))
    return
  const matches = kinds.filter((kind) => byKind[kind].test(question))
  if (matches.length !== 1) return
  const kind = matches[0]
  const sort = rate
    ? "rate"
    : errorTerms.test(question)
      ? "errors"
      : /tokens?|令牌|トークン/i.test(question)
        ? "tokens"
        : /slow|duration|latency|p95|耗时|时长|延迟|慢|所要時間|レイテンシ/i.test(
              question
            )
          ? "latency"
          : "count"
  return `${kind}-${sort}`
}

export function insightQuestion(id: Insight, t: Translate) {
  if (id === "tool-consecutive")
    return t("traceAssistant.insights.consecutiveAsk")
  if (id === "coverage" || id === "peak" || id === "longTail")
    return t("traceAssistant.insights." + id)
  const [kind, sort] = id.split("-")
  return t("traceAssistant.insights.ask." + sort, {
    dimension: t("traceAssistant.insights.kind." + kind),
  })
}

export function groupScore(group: GroupStats, sort: Sort) {
  if (sort === "rate")
    return group.knownStatus ? group.errors / group.knownStatus : -1
  if (sort === "errors") return group.knownStatus ? group.errors : -1
  if (sort === "latency") return group.p95Ms ?? -1
  if (sort === "tokens") return group.tokenSum ?? -1
  return group.total
}

function citations(group: GroupStats, sort: Sort) {
  if (sort === "errors" || sort === "rate") return group.errorRefs
  if (sort === "latency") return group.latencyRefs
  if (sort === "tokens") return group.tokenRefs
  return group.refs
}

export function insightAnswer(
  question: string,
  scope: Scope,
  stats: Analysis,
  t: Translate
): Answer | undefined {
  const id = insightFor(question)
  if (!id) return
  const base = { question, refs: [], topic: null }
  const key = "traceAssistant.insights."
  if (id === "coverage") {
    const { total, profile, summary } = stats
    const coverage = {
      duration: total - profile.missingDuration,
      status: total - profile.missingStatus,
      tokens: total - profile.missingTokens,
    }
    const timing =
      profile.p50Ms === null
        ? ""
        : t(key + "distribution", {
            median: formatDurationMs(profile.p50Ms),
            p95: formatDurationMs(summary.duration_p95_ms),
            max: formatDurationMs(profile.maxMs),
          })
    const text = [
      t(key + "scope", { total }),
      timing,
      coverage.duration > 0 && coverage.duration < 20 ? t(key + "small") : "",
    ]
      .filter(Boolean)
      .join(" ")
    return { ...base, text, coverage }
  }
  if (scope !== "spans")
    return { ...base, text: t("traceAssistant.callScope"), supported: false }
  const toolTotals = (runs: ConsecutiveToolFailureRun[]) => {
    const names = new Set(runs.map((run) => run.tool))
    const totals: ConsecutiveFailuresView["totals"] = {}
    for (const group of stats.groups) {
      if (group.kind === "tool" && names.has(group.label)) {
        totals[group.label] = {
          errors: group.errors,
          knownStatus: group.knownStatus,
          total: group.total,
        }
      }
    }
    return totals
  }
  if (id === "tool-consecutive") {
    const runs = stats.consecutiveToolFailures
    const cause = /\bwhy\b|cause|原因|为什么|为何|なぜ|根因/i.test(question)
    if (!runs.length) {
      const text = [
        t(key + "noConsecutive"),
        stats.unknownCallTypes
          ? t("traceAssistant.unknownCallTypes", {
              unknown: stats.unknownCallTypes,
            })
          : "",
        cause ? t("traceAssistant.causeLimit") : "",
      ]
        .filter(Boolean)
        .join(" ")
      return {
        ...base,
        text,
        supported: !cause,
        consecutiveFailures: { runs: [], totals: {} },
      }
    }
    const refs = [
      ...new Set(
        runs.flatMap((run) =>
          run.immediateSuccessRef !== undefined
            ? [...run.refs, run.immediateSuccessRef]
            : run.refs
        )
      ),
    ]
    const tools = new Set(runs.map((run) => run.tool)).size
    const hasImmediateSuccess = runs.some(
      (run) => run.immediateSuccessRef !== undefined
    )
    const text = [
      t(key + "consecutiveSummary", { runs: runs.length, tools }),
      hasImmediateSuccess ? t(key + "consecutiveRecoveryNote") : "",
      stats.unknownCallTypes
        ? t("traceAssistant.unknownCallTypes", {
            unknown: stats.unknownCallTypes,
          })
        : "",
      cause ? t("traceAssistant.causeLimit") : "",
    ]
      .filter(Boolean)
      .join(" ")
    return {
      ...base,
      text,
      refs,
      supported: !cause,
      consecutiveFailures: { runs, totals: toolTotals(runs) },
    }
  }
  const [kind, sort] = id.split("-") as [GroupKind, Sort]
  const groups = stats.groups
    .filter((g) => g.kind === kind)
    .sort((a, b) => groupScore(b, sort) - groupScore(a, sort))
  const dimension = t(key + "kind." + kind)
  if (!groups.length)
    return {
      ...base,
      text: t(key + "noGroups", { dimension }),
      supported: false,
    }
  const selected = groups.slice(0, 5)
  const selectedNames = new Set(selected.map((g) => g.label))
  const matchingRuns =
    kind === "tool" && (sort === "errors" || sort === "rate")
      ? stats.consecutiveToolFailures.filter((run) =>
          selectedNames.has(run.tool)
        )
      : []
  const refs = [...new Set(selected.flatMap((g) => citations(g, sort)))].slice(
    0,
    5
  )
  const measured = groupScore(groups[0], sort) >= 0
  const cause = /\bwhy\b|cause|原因|为什么|为何|なぜ|根因/i.test(question)
  const text = [
    t(key + "breakdown", {
      dimension,
      shown: selected.length,
      total: groups.length,
    }),
    measured ? t(key + "order." + sort) : t(key + "unavailable"),
    matchingRuns.some((run) => run.immediateSuccessRef !== undefined)
      ? t(key + "consecutiveRecoveryNote")
      : "",
    kind === "skill" || kind === "media" ? t(key + kind) : "",
    (kind === "tool" || kind === "model") && stats.unknownCallTypes
      ? t("traceAssistant.unknownCallTypes", {
          unknown: stats.unknownCallTypes,
        })
      : "",
    cause ? t("traceAssistant.causeLimit") : "",
  ]
    .filter(Boolean)
    .join(" ")
  return {
    ...base,
    text,
    refs,
    supported: measured && !cause,
    breakdown: { kind, sort, groups: selected },
    ...(matchingRuns.length
      ? {
          consecutiveFailures: {
            runs: matchingRuns,
            totals: toolTotals(matchingRuns),
          },
        }
      : {}),
  }
}

// These are leads for the current sample, never claims about causation.
// Keep record names and counts out of the reusable prompt and saved question.
export function leads(stats: Analysis, scope: Scope, t: Translate) {
  const output: { id: Insight; hint: string; label?: string }[] = []
  const key = "traceAssistant.insights."
  const { groups, profile, summary } = stats
  const dimensions =
    scope === "spans"
      ? kinds.filter((kind) => groups.some((g) => g.kind === kind))
      : []
  if (scope === "session" && summary.tokens_count >= 2 && stats.tokens[0]) {
    output.push({
      id: "peak",
      hint: t(key + "peakHint", {
        n: stats.tokens[0],
        measured: summary.tokens_count,
        total: stats.total,
      }),
    })
  }
  const labelOf = (group: GroupStats) =>
    group.kind === "media"
      ? t("traceAssistant.kinds." + group.label)
      : group.label
  const hasConsecutiveToolRun =
    scope === "spans" && stats.consecutiveToolFailures.length > 0
  if (hasConsecutiveToolRun) {
    const topRun = [...stats.consecutiveToolFailures].sort(
      (a, b) => b.refs.length - a.refs.length || a.refs[0] - b.refs[0]
    )[0]
    output.push({
      id: "tool-consecutive",
      label: topRun.service
        ? `${topRun.service} / ${topRun.tool}`
        : topRun.tool,
      hint: t(key + "consecutiveHint", {
        n: topRun.refs.length,
        start: topRun.refs[0],
        end: topRun.refs[topRun.refs.length - 1],
      }),
    })
  }
  for (const kind of dimensions) {
    if (kind === "tool" && hasConsecutiveToolRun) continue
    const repeated = groups
      .filter((g) => g.kind === kind && g.errors >= 2)
      .sort((a, b) => b.errors - a.errors)[0]
    if (repeated) {
      output.push({
        id: `${kind}-errors`,
        label: labelOf(repeated),
        hint: t(key + "repeated", {
          n: repeated.errors,
          total: repeated.knownStatus,
        }),
      })
      break
    }
  }
  // Below 20 observations nearest-rank P95 is just the maximum.
  if (
    scope !== "spans" &&
    summary.duration_count >= 20 &&
    profile.p50Ms !== null &&
    summary.duration_p95_ms !== null &&
    summary.duration_p95_ms > 0 &&
    summary.duration_p95_ms >= 3 * profile.p50Ms
  ) {
    output.push({
      id: "longTail",
      hint: t(key + "overallTail", {
        median: formatDurationMs(profile.p50Ms),
        p95: formatDurationMs(summary.duration_p95_ms),
      }),
    })
  }
  for (const kind of dimensions) {
    const group = groups
      .filter((g) => g.kind === kind)
      .sort((a, b) => groupScore(b, "latency") - groupScore(a, "latency"))
      .slice(0, 5)
      .find(
        (g) =>
          g.measured >= 20 &&
          g.p50Ms !== null &&
          g.p95Ms !== null &&
          g.p95Ms > 0 &&
          g.p95Ms >= 3 * g.p50Ms
      )
    if (group) {
      output.push({
        id: `${kind}-latency`,
        label: labelOf(group),
        hint: t(key + "tail", {
          median: formatDurationMs(group.p50Ms),
          p95: formatDurationMs(group.p95Ms),
        }),
      })
      break
    }
  }
  if (
    profile.missingDuration ||
    profile.missingStatus ||
    (profile.missingTokens && summary.tokens_count)
  ) {
    const field = profile.missingDuration
      ? "duration"
      : profile.missingStatus
        ? "status"
        : "tokens"
    const missing =
      field === "duration"
        ? profile.missingDuration
        : field === "status"
          ? profile.missingStatus
          : profile.missingTokens
    output.push({
      id: "coverage",
      hint: t(key + "missing", {
        field: t(key + "field." + field),
        n: missing,
        total: stats.total,
      }),
    })
  }
  const skill = groups
    .filter((g) => g.kind === "skill" && g.total > 1)
    .sort((a, b) => b.total - a.total)[0]
  if (scope === "spans" && skill)
    output.push({
      id: "skill-count",
      label: skill.label,
      hint: t(key + "reads", { n: skill.total }),
    })
  if (
    scope === "spans" &&
    groups.filter((g) => g.kind === "model" && g.tokenSum !== null).length >= 2
  )
    output.push({
      id: "model-tokens",
      hint: t(key + "reported", {
        n: stats.byType.model.summary.tokens_count,
        total: stats.byType.model.total,
      }),
    })
  return { featured: output.slice(0, 2), dimensions }
}

// Text in saved answers is intentionally label-free. References are positions
// in the original sample, never a database key or a resource name.
export function groupMeasures(group: GroupStats, t: Translate) {
  const key = "traceAssistant.insights."
  const values = []
  if (group.knownStatus) {
    values.push(
      t(key + "failures", {
        n: group.errors,
        total: group.knownStatus,
        rate: Number(((group.errors * 100) / group.knownStatus).toFixed(1)),
      })
    )
  } else values.push(t("traceAssistant.insights.noStatus"))
  if (group.measured)
    values.push(
      t(key + "times", {
        n: group.measured,
        total: group.total,
        median: formatDurationMs(group.p50Ms),
        p95: formatDurationMs(group.p95Ms),
      })
    )
  else values.push(t("traceAssistant.noDuration"))
  if (group.knownTokens)
    values.push(
      group.tokenSum === null
        ? t(key + "overlap")
        : t(key + "subtotal", {
            value: group.tokenSum.toLocaleString(),
            n: group.knownTokens,
            total: group.total,
          })
    )
  return values
}

export function archivedMeasures(answer: Answer, total: number, t: Translate) {
  if (answer.coverage)
    return Object.entries(answer.coverage).map(
      ([field, value]) =>
        t("traceAssistant.insights.field." + field) + " " + value + "/" + total
    )
  const lines: string[] = []
  const { breakdown, consecutiveFailures } = answer
  if (breakdown) {
    lines.push(
      ...breakdown.groups.map((group) => {
        const ref = citations(group, breakdown.sort)[0] ?? group.refs[0]
        return [
          "[" + ref + "]",
          t("traceAssistant.insights.calls", { n: group.total }),
          ...groupMeasures(group, t),
        ].join(" · ")
      })
    )
  }
  if (consecutiveFailures?.runs.length) {
    lines.push(
      ...consecutiveFailures.runs.map((run) => {
        const parts = [
          t("traceAssistant.insights.consecutiveRange", {
            n: run.refs.length,
            start: run.refs[0],
            end: run.refs[run.refs.length - 1],
          }),
        ]
        if (run.immediateSuccessRef !== undefined) {
          parts.push(
            t("traceAssistant.insights.immediateSuccess") +
              " [" +
              run.immediateSuccessRef +
              "]"
          )
        }
        return parts.join(" · ")
      })
    )
  }
  return lines
}
