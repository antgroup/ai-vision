import type { NativeTraceMetricsResponse } from "@/components/traces-otel/api"

const hour = 3_600_000
const maxPoints = 7 * 24

// Both native metrics paths return sorted, nonempty UTC buckets. Count
// partial boundary buckets for reconciliation, but never chart them.
export function callTrend(
  data: NativeTraceMetricsResponse
): { time: number; value: number }[] {
  const { meta, coverage, timeseries } = data
  if (
    meta?.complete !== true ||
    meta.timeBoundary !== "fromInclusiveToExclusive" ||
    !Number.isSafeInteger(meta.from) ||
    !Number.isSafeInteger(meta.to) ||
    !Number.isSafeInteger(coverage?.billableCalls) ||
    !Array.isArray(timeseries) ||
    timeseries.length > maxPoints + 2
  )
    return []

  const first = Math.ceil(meta.from / hour) * hour
  const end = Math.floor(meta.to / hour) * hour
  const expected = (end - first) / hour
  if (expected < 3 || expected > maxPoints) return []

  const points = []
  let previous = -Infinity
  let total = 0
  for (const row of timeseries) {
    if (typeof row?.timestamp !== "string") return []
    // Django emits nine fractional digits. Normalize only exact zeroes so
    // sub-millisecond offsets cannot silently round down to a whole hour.
    const stamp = row.timestamp.replace(/(?:\.0{1,9})?Z$/, ".000Z")
    const time = Date.parse(stamp)
    const value = row.callCount
    if (
      !Number.isFinite(time) ||
      new Date(time).toISOString() !== stamp ||
      time % hour !== 0 ||
      time <= previous ||
      time + hour <= meta.from ||
      time >= meta.to ||
      !Number.isSafeInteger(value) ||
      value <= 0
    )
      return []
    previous = time
    total += value
    if (time >= first && time < end) points.push({ time, value })
  }

  // Missing hours have no recorded point. Never bridge a gap or invent zeroes.
  return points.length === expected && total === coverage.billableCalls
    ? points
    : []
}
