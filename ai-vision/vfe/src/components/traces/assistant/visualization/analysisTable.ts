import { z } from "zod"
import {
  asksForLatency,
  localTopic,
  mediaOutcome,
  requestedCallType,
  requestedRefs,
  type modelRows,
  type Scope,
} from "../analysis.ts"
import type { EvidenceRow } from "../evidence"
import type { LocalChart } from "./types"

const filters = {
  call_type: z.enum(["tool", "model"]).optional(),
  status: z.enum(["ok", "error"]).optional(),
}
const plan = z.union([
  z.strictObject({
    dimension: z.literal("record"),
    metric: z.enum(["tokens", "durationMs", "tokensDuration"]),
    ...filters,
  }),
  z.strictObject({
    dimension: z.enum(["day", "hour", "model", "status"]),
    metric: z.enum(["count", "errors", "tokens", "avgMs", "p95Ms"]),
    ...filters,
  }),
])

type Plan = z.infer<typeof plan>
type GroupPlan = Exclude<Plan, { dimension: "record" }>
type Row = ReturnType<typeof modelRows>[number]
type Series = {
  dimension: Plan["dimension"]
  metric: Exclude<Plan["metric"], "tokensDuration">
  data: { key: string; value: number }[]
  mayOverlap?: true
}
type Pairs = {
  dimension: "record"
  metric: "tokensDuration"
  data: { key: string; tokens: number; durationMs: number }[]
}
export type AnalysisTable = (Series | Pairs) & {
  covered: number
}

type RecordMetric = "tokens" | "durationMs"

export function recordChart(
  metric: RecordMetric,
  data: Series["data"]
): LocalChart | undefined {
  if (data.length < 2 || !data.some((point) => point.value > 0)) return
  return {
    kind: "column",
    dimension: "record",
    metric,
    data,
    covered: data.length,
  }
}

const comparison =
  /\b(?:compar\w+|vs|versus|distributions?|histograms?|box\s*plots?|violin\s*plots?)\b|对比|比较|分布|直方图|箱线图|比較|比べ|ヒストグラム|箱ひげ/i
const relationship =
  /\b(?:correlat\w+|relat(?:es?|ed|ion|ionship)|vary with|scatter\s*plots?|take longer)\b|相关|关联|关系|散点|相関|関係|散布図/i
const aggregate =
  /\b(?:by|per|each|daily|hourly|average|mean|p\d+|total|grouped)\b|按|分组|平均|总计|合計|ごと|別/i

type ChartEvidence = Pick<EvidenceRow, "tool" | "name"> &
  Partial<Pick<EvidenceRow, "parentId">>

// Resolve complete names against the sampled calls. Never interpret telemetry
// as a pattern, or expand a partially recognized list to every tool.
function requestedTools(
  question: string,
  sample: Row[],
  explicit: boolean,
  evidence?: ChartEvidence[]
) {
  const tools = sample.filter((row) => row.call_type === "tool")
  if (!tools.length && !explicit) return sample
  if (
    /\ball tools?\b|所有工具|全部工具|すべてのツール|全ツール/i.test(question)
  )
    return tools
  const nameOf = (row: Row) => {
    const local = evidence?.[row.ref - 1]
    return (local?.tool ?? local?.name ?? row.name).trim()
  }
  const available = new Set(tools.map(nameOf))
  const identifier =
    /[`"'“「]([^`"'”」]+)[`"'”」]|\w+(?:[.:/-]+\w+)*|[,，、&和与と]/g
  const names = new Set<string>()
  const words = Array.from(question.matchAll(identifier), ([word, quoted]) => {
    if (quoted || /[_.:/-]/.test(word)) names.add(quoted ?? word)
    return quoted ?? word
  })
  // A plain name can also be ordinary prose. Match it in a list or beside
  // a tool qualifier, never as part of a longer identifier.
  const join = /^(?:and|or|vs|versus|[&和与と])$/i
  const qualifier = /^(?:only|tools?|[,，、])$/i
  for (const [i, word] of words.entries()) {
    const previous = words[i - 1]
    const next = words[i + 1]
    if (
      available.has(word) &&
      (qualifier.test(previous) || qualifier.test(next))
    )
      names.add(word)
    if (!join.test(word) || !previous || !next) continue
    if (available.has(previous) || available.has(next)) {
      names.add(previous)
      names.add(next)
    }
  }
  const selected = tools.filter((row) => names.has(nameOf(row)))
  if (!selected.length) {
    if (!explicit)
      return /\bonly\b|仅|だけ|のみ/i.test(question) &&
        words.some((word) => join.test(word))
        ? null
        : sample
    const subset =
      /\b(?:only|just|these|those|selected|specific|named|between|first|last|two)\b|仅|只|指定|这些|这两|だけ|のみ|選択|この/i
    const aliases =
      /\b(?:and|vs|versus) \w+ tools?\b|\b(?:of|for) (?:the )?(?!successful\b|failed\b)\w+ (?:tools?|and|vs|versus)\b/i
    return names.size || subset.test(question) || aliases.test(question)
      ? null
      : tools
  }
  return [...names].every((name) => available.has(name)) ? selected : null
}

// Django returns text and a support flag. Infer only explicit record-level
// requests. A supplied plan cannot expand the requested population.
export function buildModelCharts(
  question: string,
  sample: Row[],
  scope: Scope,
  refs: number[],
  input?: unknown,
  evidence?: ChartEvidence[]
) {
  const topic = localTopic(question, scope)
  const callType = requestedCallType(question)
  const status = mediaOutcome(question)
  const selected =
    scope === "spans" && (!callType || callType === "tool")
      ? requestedTools(question, sample, !!callType, evidence)
      : sample
  const population =
    selected ??
    sample.filter((row) => row.call_type === "tool" && refs.includes(row.ref))
  const provided =
    input === undefined
      ? undefined
      : buildAnalysisTable(input, population, scope, evidence)
  if (input !== undefined && !provided) return { analysis: undefined }
  if (
    (topic !== "tokens" && topic !== "latency") ||
    (callType && scope !== "spans") ||
    status === null
  )
    return { analysis: selected ? provided : undefined }
  const paired =
    topic === "tokens" &&
    (asksForLatency(question) || /\btake longer\b/i.test(question))
  const metric = paired
    ? "tokensDuration"
    : topic === "tokens"
      ? "tokens"
      : "durationMs"
  const matching = population.filter((row) => {
    if (status && row.status !== status) return false
    if (callType === "both")
      return row.call_type === "tool" || row.call_type === "model"
    return !callType || row.call_type === callType
  })
  const table =
    provided ??
    buildAnalysisTable(
      { dimension: "record", metric },
      matching,
      scope,
      evidence
    )
  const infer =
    !requestedRefs(question, scope).size &&
    !aggregate.test(question) &&
    (comparison.test(question) || (paired && relationship.test(question)))
  const analysis = selected && (provided || infer) ? table : undefined
  // A fallback may show only cited records from the same measured series.
  if (
    !table ||
    table.dimension !== "record" ||
    table.metric !== metric ||
    table.metric === "tokensDuration"
  )
    return { analysis }
  const byKey = new Map(table.data.map((point) => [point.key, point]))
  const allowed = new Set(matching.map((row) => row.ref))
  const data = refs.flatMap((ref) => {
    const point = byKey.get("r" + ref)
    return point && allowed.has(ref) ? [point] : []
  })
  return {
    analysis,
    citationChart: recordChart(table.metric, data.slice(0, 5)),
  }
}

function groupKey(dimension: GroupPlan["dimension"], row: Row) {
  if (dimension === "model") return row.model
  if (dimension === "status") return row.status
  // Skip missing or out-of-range timestamps before formatting UTC buckets.
  if (
    row.start_ms === null ||
    !Number.isFinite(row.start_ms) ||
    row.start_ms < 0 ||
    row.start_ms >= Date.UTC(10000, 0)
  )
    return
  const utc = new Date(row.start_ms).toISOString()
  return dimension === "day"
    ? utc.slice(0, 10)
    : utc.slice(0, 13).replace("T", " ") + ":00"
}

// Use exactly the rows sent with this question, including uncited measurements.
export function buildAnalysisTable(
  input: unknown,
  sample: Row[],
  scope: Scope,
  evidence?: ChartEvidence[]
): AnalysisTable | undefined {
  const parsed = plan.safeParse(input)
  if (!parsed.success) return
  const { dimension, metric, call_type, status } = parsed.data
  if (call_type && scope !== "spans") return
  const rows = sample.filter(
    (r) =>
      (!call_type || r.call_type === call_type) &&
      (!status || r.status === status)
  )

  if (dimension === "record") {
    if (metric === "tokensDuration") {
      const data = rows.flatMap(({ ref, tokens, duration_ms }) =>
        tokens === null || duration_ms === null
          ? []
          : [{ key: "r" + ref, tokens, durationMs: duration_ms }]
      )
      if (data.length < 2) return
      return { dimension, metric, data, covered: data.length }
    }
    const data = rows.flatMap((row) => {
      const value = metric === "tokens" ? row.tokens : row.duration_ms
      return value === null ? [] : [{ key: "r" + row.ref, value }]
    })
    if (data.length < 2) return
    const table: AnalysisTable = {
      dimension,
      metric,
      data,
      covered: data.length,
    }
    if (scope === "spans" && metric === "tokens") {
      // A parent can include a child's tokens. A sparse or filtered sample
      // may omit intermediate spans, so only trust complete ancestor chains.
      const parents = new Map<number, number | null>()
      for (const { ref, parent_ref } of sample) {
        // The request uses null for both roots and parents missing from the trace.
        if (parent_ref === null && evidence?.[ref - 1]?.parentId) continue
        parents.set(ref, parent_ref)
      }
      const reporters = new Set(
        rows.flatMap((r) => (r.tokens === null ? [] : [r.ref]))
      )
      for (const ref of reporters) {
        const seen = new Set<number>()
        let parent = parents.get(ref)
        while (parent !== null) {
          if (parent === undefined || reporters.has(parent) || seen.has(parent))
            return { ...table, mayOverlap: true }
          seen.add(parent)
          parent = parents.get(parent)
        }
      }
    }
    return table
  }

  // Nested spans can report the same tokens more than once.
  if (metric === "tokens" && scope === "spans") return
  const groups = new Map<string, { key: string; values: number[] }>()
  for (const row of rows) {
    const group = groupKey(dimension, row)
    if (!group) continue
    // Keep free-text model names local. A sample reference resolves the label.
    let bucket = groups.get(group)
    if (!bucket) {
      bucket = {
        key: dimension === "model" ? "m" + row.ref : group,
        values: [],
      }
      groups.set(group, bucket)
    }
    const value = measurement(row, metric)
    if (value !== null) bucket.values.push(value)
  }
  const data: Series["data"] = []
  let covered = 0
  for (const { key, values } of groups.values()) {
    if (!values.length) continue
    let value: number
    if (metric === "p95Ms") {
      value = values.sort((a, b) => a - b)[Math.ceil(values.length * 0.95) - 1]
    } else {
      value = values.reduce((a, b) => a + b, 0)
      if (metric === "avgMs") value /= values.length
    }
    if (value > Number.MAX_SAFE_INTEGER) return
    covered += values.length
    data.push({ key, value })
  }
  if (data.length < 2) return
  if (dimension === "day" || dimension === "hour")
    data.sort((a, b) => a.key.localeCompare(b.key))
  return { dimension, metric, data, covered }
}

function measurement(row: Row, metric: GroupPlan["metric"]) {
  switch (metric) {
    case "count":
      return 1
    case "errors":
      return row.status === "unknown" ? null : Number(row.status === "error")
    case "tokens":
      return row.tokens
    default:
      return row.duration_ms
  }
}
