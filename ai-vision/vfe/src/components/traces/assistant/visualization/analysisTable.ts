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
  /\b(?:compar\w+|against|vs|versus|distributions?|histograms?|box\s*plots?|violin\s*plots?)\b|对比|比较|分布|直方图|箱线图|比較|比べ|ヒストグラム|箱ひげ/i
const relationship =
  /\b(?:correlat\w+|relat(?:es?|ed|ion|ionship)|vary with|scatter\s*plots?|take longer)\b|相关|关联|关系|散点|相関|関係|散布図/i
const aggregate =
  /\b(?:by|per|each|daily|hourly|average|mean|p\d+|total|grouped)\b|按|分组|平均|总计|合計|ごと|別/i

type ChartEvidence = Pick<EvidenceRow, "tool" | "name"> &
  Partial<Pick<EvidenceRow, "parentId">>

// Match complete identifiers literally. Quoted names can contain spaces.
const identifier =
  /[`"'“「]([^`"'”」]+)[`"'”」]|\bcompared\s+(?:to|with)\b|\w+(?:[.:/-]+\w+)*/gi
const join =
  /^\s*(?:[,，、]\s*(?:and\b)?|and|or|with|against|compared\s+(?:to|with)|vs\.?|versus|[&和与と])\s*$/i
const exclude =
  /(?:\b(?:exclude|excluding|except(?: for)?|without|omit|but not)\b|排除|不含)\s*[:：]?\s*(?:the\s+)?(?:tools?\b\s*[:：]?\s*)?$/i
const allTools = /\ball tools?\b|所有工具|全部工具|すべてのツール|全ツール/i
const subset =
  /\b(?:only|just|these|those|selected|specific|named|between|first|last|two)\b|仅|只|指定|这些|这两|だけ|のみ|選択|この/i

// Resolve each list as a unit. Unknown operands make the recommendation
// uncertain, but explicit exclusions still apply to the cited measurements.
function toolLists(question: string, available: Set<string>) {
  const included = new Set<string>()
  const excluded = new Set<string>()
  const terms = Array.from(question.matchAll(identifier), (match) => ({
    name: match[1] ?? match[0],
    marked: !!match[1] || /[_.:/-]/.test(match[0]),
    start: match.index,
    end: match.index + match[0].length,
  })).filter((term) => term.marked || !join.test(term.name))
  let intent = ""
  let offset = 0
  let unresolved = false
  for (let i = 0; i < terms.length; i++) {
    const first = terms[i]
    const prefix = question.slice(offset, first.start)
    const omission = prefix.match(exclude)
    const list = [first]
    while (i + 1 < terms.length) {
      const gap = question.slice(terms[i].end, terms[i + 1].start)
      if (!join.test(gap)) break
      list.push(terms[++i])
    }
    const known = list.some((term) => available.has(term.name))
    if (omission && known) {
      for (const term of list) excluded.add(term.name)
      // Only remove a recognized tool exclusion from outcome detection.
      // "without errors" must still be treated as a negated status.
      intent += prefix.slice(0, omission.index)
      offset = terms[i].end
    } else if (
      list.some((term) => term.marked) ||
      (list.length > 1 && /^\s*tools?\b/i.test(question.slice(terms[i].end))) ||
      (known &&
        (list.length > 1 ||
          /\b(?:only|tools?)\s*$/i.test(prefix) ||
          /^\s*(?:only|tools?)\b/i.test(question.slice(first.end))))
    ) {
      for (const term of list) included.add(term.name)
    } else if (known) {
      // A measured name outside a recognized list can signal an unfamiliar
      // connector. Do not silently turn that comparison into all calls.
      unresolved = true
    } else if (
      list.length > 1 &&
      (!prefix.trim() || /\b(?:compare|of|for)\s*$/i.test(prefix))
    ) {
      // Neither operand resolved. Keep comparisons of metrics or call
      // types (e.g. tokens and latency, tools and models) available.
      const operands = question.slice(first.start, terms[i].end)
      if (!requestedCallType(operands) && !localTopic(operands, "spans"))
        unresolved = true
    }
  }
  intent += question.slice(offset)
  return { included, excluded, intent, unresolved }
}

function requestedTools(
  question: string,
  sample: Row[],
  refs: number[],
  evidence?: ChartEvidence[]
) {
  const tools = sample.filter((row) => row.call_type === "tool")
  const nameOf = (row: Row) => {
    const local = evidence?.[row.ref - 1]
    return (local?.tool ?? local?.name ?? row.name).trim()
  }
  if (!tools.length)
    return { population: sample, intent: question, canRecommend: true }
  const available = new Set(tools.map(nameOf))
  const { included, excluded, intent, unresolved } = toolLists(
    question,
    available
  )
  const callType = requestedCallType(intent)
  const all = allTools.test(intent)
  const named = [...included].some((name) => available.has(name))
  const toolsOnly = callType === "tool" || (!callType && named)
  const unresolvedNames =
    !all &&
    !named &&
    (unresolved || included.size > 0) &&
    comparison.test(intent)
  const uncertain =
    unresolvedNames ||
    (!all && !named && subset.test(intent)) ||
    ((toolsOnly || named || excluded.size > 0) &&
      [...included, ...excluded].some((name) => !available.has(name)))

  // Exclusions apply even to a fallback citation. A mixed comparison can
  // still contain model calls and other spans after excluding a tool.
  const population = sample.filter((row) => {
    if (uncertain && !refs.includes(row.ref)) return false
    if (row.call_type !== "tool") return !toolsOnly
    const name = nameOf(row)
    if (excluded.has(name)) return false
    return uncertain || all || !named || included.has(name)
  })
  return { population, intent, canRecommend: !uncertain }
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
  const { population, intent, canRecommend } =
    scope === "spans"
      ? requestedTools(question, sample, refs, evidence)
      : { population: sample, intent: question, canRecommend: true }
  const callType = requestedCallType(intent)
  const topic = localTopic(intent, scope)
  const status = mediaOutcome(intent)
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
    return { analysis: canRecommend ? provided : undefined }
  const paired =
    topic === "tokens" &&
    (asksForLatency(intent) || /\btake longer\b/i.test(intent))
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
    !requestedRefs(intent, scope).size &&
    !aggregate.test(intent) &&
    (comparison.test(intent) || (paired && relationship.test(intent)))
  const analysis = canRecommend && (provided || infer) ? table : undefined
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
