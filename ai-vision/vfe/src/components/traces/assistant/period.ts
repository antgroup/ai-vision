import type { TraceListResponse } from "@/agents/types/langfuse"
import type { NativeTraceListResponse } from "@/components/traces-otel/types"
import type { WindowMetrics } from "./windowAnalysis"
import { analyze } from "./analysis.ts"
import { langfuseTraces, nativeTraces, type EvidenceRow } from "./evidence.ts"

type Range = { from: string; to: string }
type PageMeta = TraceListResponse["meta"]
type Loader<T> = (range: Range, signal: AbortSignal) => Promise<{ data: T }>

export type PeriodRequest = Range & { meta: PageMeta } & (
    | {
        source: "signoz"
        load: Loader<NativeTraceListResponse>
        metrics?: WindowMetrics
      }
    | { source: "langfuse"; load: Loader<TraceListResponse> }
  )

// Framework dashboard links carry epoch milliseconds. Preserve ISO offsets
// and precision from other callers, including the shared window boundary.
function periodBound(value: string): string {
  if (!/^-?\d+$/.test(value)) return value
  const date = new Date(Number(value))
  return Number.isFinite(date.getTime()) ? date.toISOString() : ""
}

export function periodWindow({ from, to }: Range): Range {
  return { from: periodBound(from), to: periodBound(to) }
}

// Use the loaded window, including its timezone offset. Calendar arithmetic
// would silently compare periods of unequal length across DST transitions.
export function previousRange(range: Range): Range | null {
  const { from, to } = periodWindow(range)
  const start = Date.parse(from)
  const duration = Date.parse(to) - start
  const previous = new Date(start - duration)
  if (duration <= 0 || !Number.isFinite(previous.getTime())) return null
  return { from: previous.toISOString(), to: from }
}

async function summarize(
  rows: EvidenceRow[],
  meta: PageMeta,
  signal: AbortSignal
) {
  const result = rows.length ? await analyze(rows, signal) : null
  const summary = result?.summary
  const durations = summary?.duration_count ?? 0
  const known = summary?.status_count ?? 0
  const reported = summary?.tokens_count ?? 0
  return {
    size: rows.length,
    total:
      Number.isSafeInteger(meta.totalItems) && meta.totalItems >= rows.length
        ? meta.totalItems
        : null,
    lowerBound: meta.complete === false,
    latency: { value: result?.meanMs ?? null, count: durations },
    p95: { value: summary?.duration_p95_ms ?? null, count: durations },
    errors: {
      value: known && summary ? (summary.error_count * 100) / known : null,
      count: known,
    },
    tokens: {
      value: reported
        ? rows.reduce((sum, row) => sum + (row.tokens ?? 0), 0) / reported
        : null,
      count: reported,
    },
  }
}

export async function comparePeriods(
  request: PeriodRequest,
  rows: EvidenceRow[],
  previous: Range,
  signal: AbortSignal,
  onFetched?: () => void
) {
  signal.throwIfAborted()
  // Exactly one additional list request. Previous-page IO and usage are
  // never hydrated, and only numeric summaries survive in component state.
  const page =
    request.source === "signoz"
      ? await request.load(previous, signal).then(({ data }) => ({
          rows: nativeTraces(data.data),
          meta: data.meta,
        }))
      : await request.load(previous, signal).then(({ data }) => ({
          rows: langfuseTraces(data.data),
          meta: data.meta,
        }))
  signal.throwIfAborted()
  if (
    page.meta.page !== request.meta.page ||
    page.meta.limit !== request.meta.limit
  ) {
    throw new Error("Mismatched comparison page")
  }
  onFetched?.()
  const [now, before] = await Promise.all([
    summarize(rows, request.meta, signal),
    summarize(page.rows, page.meta, signal),
  ])
  signal.throwIfAborted()
  return { current: now, previous: before }
}

export type Comparison = Awaited<ReturnType<typeof comparePeriods>>
