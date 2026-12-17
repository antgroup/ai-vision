import { z } from "zod"
import type { modelRows, Scope } from "../analysis"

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
}
type Pairs = {
  dimension: "record"
  metric: "tokensDuration"
  data: { key: string; tokens: number; durationMs: number }[]
}
export type AnalysisTable = (Series | Pairs) & {
  covered: number
  overlapping?: boolean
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
  scope: Scope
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
    const overlap = scope === "spans" ? { overlapping: true } : {}
    if (metric === "tokensDuration") {
      const data = rows.flatMap(({ ref, tokens, duration_ms }) =>
        tokens === null || duration_ms === null
          ? []
          : [{ key: "r" + ref, tokens, durationMs: duration_ms }]
      )
      if (data.length < 2) return
      return { dimension, metric, data, covered: data.length, ...overlap }
    }
    const data = rows.flatMap((row) => {
      const value = metric === "tokens" ? row.tokens : row.duration_ms
      return value === null ? [] : [{ key: "r" + row.ref, value }]
    })
    if (data.length < 2) return
    return { dimension, metric, data, covered: data.length, ...overlap }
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
