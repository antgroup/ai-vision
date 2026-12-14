import { callTrend } from "./callTrend.ts"
import { z } from "zod"
import type {
  NativeTraceMetricsParams,
  NativeTraceMetricsResponse,
} from "@/components/traces-otel/api"
import { periodWindow, previousRange } from "./period.ts"

export type WindowMetrics = Pick<
  NativeTraceMetricsParams,
  "agent_product" | "agent_uuid" | "filters"
> & {
  load: (
    params: NativeTraceMetricsParams,
    signal: AbortSignal
  ) => Promise<{ data: NativeTraceMetricsResponse }>
}

const count = z.number().int().nonnegative()
const aggregate = z.object({
  traceCount: count,
  errorCount: count,
  latencyMs: z.object({
    count,
    p95: z.number().finite().nonnegative().nullable(),
  }),
  coverage: z.object({
    billableCalls: count,
    knownUsageCalls: count,
    knownTokens: count,
  }),
  groups: z.array(
    z.object({
      dimension: z.literal("model"),
      value: z.string().nullable(),
      callCount: count,
    })
  ),
})

function validate(
  data: NativeTraceMetricsResponse,
  params: NativeTraceMetricsParams
) {
  const { meta } = data
  const filters =
    typeof meta.filters === "string" ? JSON.parse(meta.filters) : meta.filters
  if (
    meta.complete !== true ||
    meta.timeBoundary !== "fromInclusiveToExclusive" ||
    meta.from !== params.from ||
    meta.to !== params.to ||
    meta.agent_product !== params.agent_product ||
    (meta.agent_uuid || null) !== (params.agent_uuid || null) ||
    JSON.stringify(filters) !== JSON.stringify(params.filters ?? [])
  )
    throw new Error("Mismatched trace window")
  const { traceCount, errorCount, latencyMs, coverage, groups } =
    aggregate.parse(data)
  if (
    errorCount > traceCount ||
    latencyMs.count > traceCount ||
    (latencyMs.p95 === null) !== (latencyMs.count === 0) ||
    coverage.knownUsageCalls > coverage.billableCalls ||
    new Set(groups.map((g) => g.value)).size !== groups.length ||
    groups.reduce((sum, g) => sum + g.callCount, 0) !== coverage.billableCalls
  )
    throw new Error("Inconsistent trace metrics")
  // Preserve the raw reconciliation above, then coalesce unnamed calls
  // before comparing periods. Producers can alternate between null and "".
  const models = new Map<string | null, number>()
  for (const { value, callCount } of groups) {
    const label = value?.trim() ? value : null
    models.set(label, (models.get(label) ?? 0) + callCount)
  }
  // Parent and child generations can report the same tokens. The coverage
  // counter remains useful even when those token values cannot be added.
  const overlap = data.usage?.unknownReason === "ambiguous_nested_generations"
  return {
    trend: callTrend(data),
    from: params.from,
    to: params.to,
    traceCount,
    errorCount,
    latencyMs,
    coverage: {
      ...coverage,
      knownTokens: overlap ? null : coverage.knownTokens,
    },
    models,
  }
}

// Only aggregate numbers and opaque model/hour positions enter the JS engine.
// Rank comparable changes first. Never infer growth from an empty denominator
// or compare partial token totals as if both were fully measured.
// One point represents 5 pp of error rate, 50% P95 movement, 10 pp of
// missing usage, a doubling of volume or 20 pp of model share movement.
// These weights order prompts only. They are not anomaly thresholds.
const QUERY = `
const [before, now, ...rows] = data;
const models = rows.filter(r=>r.model);
const hours = rows.filter(r=>!r.model);
const rate = (a,b) => b ? 100*a/b : null;
const diff = (a,b) => a===null || b===null ? null : b-a;
const relative = (a,b) => a && b!==null ? Math.abs(b-a)/a : 0;
const errors = [before,now].map(r=>rate(r.errors,r.traces));
const latency = [before.p95,now.p95];
const covered = [before,now].map(r=>rate(r.known,r.calls));
const questions = [];
const add = (topic,pair,score) => {
  if(pair.some(v=>v!==null)) questions.push({topic,previous:pair[0],current:pair[1],delta:diff(...pair),score});
};
add("errors",errors, Math.abs(diff(...errors) ?? 0)/5);
add("latency",latency, Math.min(before.measured,now.measured)>=20 ? relative(...latency)/0.5 : 0);
add("tokens",covered, (100-Math.min(covered[0]??100,covered[1]??100))/10);
add("volume",[before.traces,now.traces],relative(before.traces,now.traces));
if(models.length) {
  const ranked = stat.sortBy(models.map(m=>({
    id:m.id, previous:m.previous, current:m.current,
    movement:Math.abs(m.current-m.previous),
    shift:diff(rate(m.previous,before.calls),rate(m.current,now.calls))
  })), "movement","desc");
  const largestShift = ranked.reduce((max,m)=>Math.max(max,Math.abs(m.shift??0)),0);
  const top = ranked.slice(0,5);
  const other = ranked.slice(5).reduce((sum,m)=>sum+m.current-m.previous,0);
  questions.push({topic:"models",score:largestShift/20, models:top, other});
}
if(hours.length) {
  const peak = stat.sortBy(hours, "value", "desc")[0];
  const average = stat.avg(hours, "value");
  questions.push({topic:"trend",peak:peak.id,score:average ? (peak.value-average)/average : 0});
}
const result = stat.sortBy(questions,"score","desc");`

const measured = z.number().finite().nullable()
const questions = z
  .array(
    z.discriminatedUnion("topic", [
      z.object({
        topic: z.enum(["errors", "latency", "tokens", "volume"]),
        previous: measured,
        current: measured,
        delta: measured,
      }),
      z.object({
        topic: z.literal("models"),
        other: z.number().int(),
        models: z
          .array(z.object({ id: count, previous: count, current: count }))
          .min(1)
          .max(5),
      }),
      z.object({ topic: z.literal("trend"), peak: count }),
    ])
  )
  .min(1)
  .max(6)

type Summary = ReturnType<typeof validate>
function numeric({ traceCount, errorCount, latencyMs, coverage }: Summary) {
  return {
    traces: traceCount,
    errors: errorCount,
    p95: latencyMs.p95,
    measured: latencyMs.count,
    calls: coverage.billableCalls,
    known: coverage.knownUsageCalls,
  }
}

export async function loadWindowPair<T>(
  range: { from: string; to: string },
  metrics: WindowMetrics,
  signal: AbortSignal,
  includeCost: boolean,
  select: (data: NativeTraceMetricsResponse, summary: Summary) => T
) {
  signal.throwIfAborted()
  const prior = previousRange(range)
  if (!prior) throw new Error("Invalid trace window")
  const { load, ...scope } = metrics
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal.addEventListener("abort", abort, { once: true })
  async function read(bounds: { from: string; to: string }) {
    const params: NativeTraceMetricsParams = {
      ...scope,
      from: Date.parse(bounds.from),
      to: Date.parse(bounds.to),
      include_cost: includeCost,
      groupBy: "model",
      bucket: "hour",
    }
    const { data } = await load(params, controller.signal)
    return select(data, validate(data, params))
  }
  const [previous, current] = await Promise.all([
    read(prior),
    read(periodWindow(range)),
  ]).finally(() => {
    signal.removeEventListener("abort", abort)
    abort()
  })
  signal.throwIfAborted()
  return { previous, current }
}

export async function analyzeWindow(
  range: { from: string; to: string },
  metrics: WindowMetrics,
  signal: AbortSignal,
  onFetched?: (total: number) => void
) {
  const { previous, current } = await loadWindowPair(
    range,
    metrics,
    signal,
    false,
    (_, summary) => summary
  )
  onFetched?.(current.traceCount)
  const labels = Array.from(
    new Set([...current.models.keys(), ...previous.models.keys()])
  )
  const data = [
    numeric(previous),
    numeric(current),
    ...labels.map((label, id) => ({
      model: 1,
      id,
      previous: previous.models.get(label) ?? 0,
      current: current.models.get(label) ?? 0,
    })),
    ...current.trend.map(({ value }, id) => ({ model: 0, id, value })),
  ]
  const { AVA } = await import("@antv/ava/browser")
  signal.throwIfAborted()
  const ava = new AVA({
    llm: { model: "local" },
    engine: { type: "javascript" },
  })
  try {
    await ava.source({ type: "json", options: { data } })
    const response = await ava.query(QUERY, { maxRows: 6 }, signal)
    signal.throwIfAborted()
    if (response.truncated) throw new Error("Incomplete insight ranking")
    return {
      previous,
      current,
      labels,
      questions: questions.parse(response.data),
    }
  } finally {
    await ava.dispose()
  }
}

export type WindowAnalysis = Awaited<ReturnType<typeof analyzeWindow>>
