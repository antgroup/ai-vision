import type { Report, Trace } from "./api"
import { isCalendar, periodDays } from "./period.ts"

function p50(values: (number | null)[]) {
  const known = values
    .filter((v): v is number => v !== null)
    .sort((a, b) => a - b)
  return known[Math.ceil(known.length / 2) - 1] ?? null
}

export function measures(traces: Trace[]) {
  const known = traces.filter((row) => row.is_error !== null)
  return {
    errorRate: known.length
      ? known.filter((row) => row.is_error).length / known.length
      : null,
    duration: p50(traces.map((row) => row.duration_ms)),
    tokens: p50(traces.map((row) => row.total_tokens)),
  }
}

export function groupTopics(categories: Report["categories"], traces: Trace[]) {
  const groups = new Map<string, Trace[]>()
  for (const trace of traces) {
    const rows = groups.get(trace.category) ?? []
    rows.push(trace)
    groups.set(trace.category, rows)
  }
  return [...groups]
    .map(([name, rows]) => {
      const topic = categories.find((item) => item.name === name)
      const children = new Map<string, Trace[]>()
      for (const row of rows) {
        const child = children.get(row.subcategory) ?? []
        child.push(row)
        children.set(row.subcategory, child)
      }
      return {
        name,
        rows,
        description: topic?.description,
        index: topic ? categories.indexOf(topic) : categories.length,
        children: [...children].sort((a, b) => b[1].length - a[1].length),
      }
    })
    .sort((a, b) => b.rows.length - a.rows.length)
}

interface TimeBucket {
  key: string
  label: string
  counts: Record<string, number>
}

export function groupTraces(report: Report, traces: Trace[]) {
  const { period, window_start_ms: start, window_end_ms: end } = report
  const timeZone = report.time_zone || "UTC"
  const day = new Intl.DateTimeFormat("sv-SE", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  })
  const fixed =
    isCalendar(period) &&
    typeof start === "number" &&
    typeof end === "number" &&
    start < end &&
    end - start < (periodDays(period) + 1) * 86_400_000
  const rows = fixed
    ? traces.filter((row) => row.start_ms >= start && row.start_ms < end)
    : traces
  const topics = groupTopics(report.categories, rows)
  const hourly = fixed
    ? period === "yesterday"
    : new Set(rows.map((row) => day.format(row.start_ms))).size === 1
  const clock = new Intl.DateTimeFormat("en-GB", {
    timeZone,
    hourCycle: "h23",
    hour: "2-digit",
    minute: "2-digit",
    timeZoneName: "shortOffset",
  })
  const buckets = new Map<string, TimeBucket>()
  function bucket(ms: number) {
    let key: string
    let label: string
    if (hourly) {
      const { hour, minute, timeZoneName } = Object.fromEntries(
        clock.formatToParts(ms).map(({ type, value }) => [type, value])
      )
      // A repeated local hour has two offsets and two independent counts.
      key = `${hour}:00 ${timeZoneName}`
      label = `${hour}:${fixed ? minute : "00"}`
    } else {
      key = day.format(ms)
      label = key.slice(5).replace("-", "/")
    }
    let point = buckets.get(key)
    if (!point) {
      point = { key, label, counts: {} }
      buckets.set(key, point)
    }
    return point
  }

  if (fixed) {
    // Walk actual instants. Half-hour steps also catch 30-minute DST shifts,
    // and a half-day step visits every local date even on a 23-hour day.
    const step = (hourly ? 30 : 720) * 60_000
    for (let ms = start; ms < end; ms += step) bucket(ms)
  } else {
    // Without a complete window, show only periods with analyzed samples.
    const times = rows.map((row) => row.start_ms).sort((a, b) => a - b)
    times.forEach(bucket)
  }

  // Numeric series keys keep user/model strings out of chart property paths.
  for (const topic of topics) {
    const key = "topic" + topic.index
    for (const row of topic.rows) {
      const { counts } = bucket(row.start_ms)
      counts[key] = (counts[key] ?? 0) + 1
    }
  }
  const series = [...buckets.values()]
  if (hourly) {
    const labels = series.map((point) => point.label)
    for (const point of series) {
      if (labels.indexOf(point.label) !== labels.lastIndexOf(point.label))
        point.label = point.key
    }
  }
  return { topics, hourly, series }
}
