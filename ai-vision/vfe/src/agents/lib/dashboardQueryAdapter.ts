import { stableQueryIdentity } from "./queryIdentity.ts"
import {
  readTraceCoverage,
  type TraceCoverage,
} from "@/components/traces-otel/traceCoverage"
/**
 * Agent Dashboard V2 -- Dashboard query adapter.
 *
 * Single entry point for dashboard sections to execute V2 queries; sections
 * never build /api/v2 requests directly. Internally delegates to
 * observabilityV2Api for the HTTP call and agentQueryCrypto for encryption.
 */

import type {
  AgentQueryPayload,
  AgentQueryResult,
  DashboardScope,
  QueryTimeRange,
} from "@/agents/types"

import { resolveDefaultStep } from "@/components/bizcharts/helpers/timeStep"
import { scheduleNativeQuery } from "@/components/traces-otel/nativeQueryScheduler"
import {
  encryptAgentQueryPayload,
  isEncryptionEnabled,
  isKeyReady,
  requireAgentQueryRandom,
  setEncryptionKey,
} from "@/agents/lib/agentQueryCrypto"
import {
  getQueryConfig,
  postAgentDashboardQuery,
  type AgentSourceSystem,
} from "@/agents/lib/observabilityV2Api"

async function ensureEncryptionKeyLoaded(
  spaceId: string,
  agentProduct: string,
  signal?: AbortSignal
): Promise<void> {
  if (isKeyReady()) return
  const config = await getQueryConfig(spaceId, agentProduct, signal)
  if (config.kid && config.keyB64) {
    await setEncryptionKey(config.kid, config.keyB64)
  }
}

/** Minimal query specification that a dashboard section supplies. */
export interface SectionQuerySpec {
  queryKey: string
  params?: Record<string, unknown>
}

/** Row data transformed from the raw backend response into section-friendly shape. */
export interface SectionQueryResult {
  queryKey: string
  columns: AgentQueryResult["columns"]
  rows: Record<string, unknown>[]
  encrypted: boolean
  queryTimeMs: number
  computedAt: number
  retainsAggregate: boolean
  traceCoverage?: TraceCoverage
}

const QUERY_RESULT_CACHE_TTL_MS = 30_000
const resultCache = new Map<
  string,
  { expiresAt: number; result: SectionQueryResult }
>()
let cacheGeneration = 0

// Only the fixed aggregate response shapes defined by the native query
// providers may survive a re-read. Model, event and user labels are telemetry.
const numericDashboardFamilies = new Set([
  "antigravity",
  "claude_code",
  "codex",
  "codefuse",
  "common",
  "kimi_cli",
])
const tokenColumns = [
  "input_tokens",
  "output_tokens",
  "cache_read_tokens",
  "cache_creation_tokens",
  "reasoning_tokens",
]
const numericDashboardColumns = new Map([
  [
    "dashboard.summary",
    [
      ...tokenColumns,
      "active_time_ms",
      "request_count",
      "total_sessions",
      "total_users",
    ],
  ],
  [
    "tokens.summary",
    [
      ...tokenColumns,
      "active_time_ms",
      "request_count",
      "total_sessions",
      "total_users",
    ],
  ],
  ["tokens.timeseries", [...tokenColumns, "time"]],
  ["sessions.summary", ["total_sessions", "total_events"]],
  ["sessions.timeseries", ["time", "session_count"]],
  [
    "team.summary",
    ["total_users", "total_tokens", "total_sessions", "request_count"],
  ],
  ["api.errors", ["total_requests", "error_requests", "server_errors"]],
])
const frameworkEventCountKey = "framework.events.timeseries"

function aggregateColumns(queryKey: string): readonly string[] | undefined {
  if (queryKey === frameworkEventCountKey) return ["time", "kind", "count"]
  const split = queryKey.indexOf(".")
  if (!numericDashboardFamilies.has(queryKey.slice(0, split))) return undefined
  return numericDashboardColumns.get(queryKey.slice(split + 1))
}

function isAggregateValue(key: string, value: unknown): boolean {
  if (key === "kind") return value === "llm" || value === "tool"
  if (key === "time" && typeof value === "string") {
    return (
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(
        value
      ) && Number.isFinite(Date.parse(value))
    )
  }
  return value === null || (typeof value === "number" && Number.isFinite(value))
}

function retainsAggregate(queryKey: string, result: AgentQueryResult): boolean {
  const columns = aggregateColumns(queryKey)
  return (
    columns !== undefined &&
    result.queryKey === queryKey &&
    result.columns.every(
      ({ key, type }) =>
        columns.includes(key) &&
        (key === "time" || key === "kind" || type === "number")
    ) &&
    result.rows.every((row) =>
      Object.entries(row).every(
        ([key, value]) => columns.includes(key) && isAggregateValue(key, value)
      )
    )
  )
}

function buildRequestCacheKey(input: {
  spaceId: string
  agentProduct: string
  spec: SectionQuerySpec
  scope: DashboardScope
  timeRange: QueryTimeRange
  sourceSystem?: AgentSourceSystem
}): string {
  return stableQueryIdentity({
    spaceId: input.spaceId,
    agentProduct: input.agentProduct,
    scope: input.scope,
    queryKey: input.spec.queryKey,
    timeRange: input.timeRange,
    params: input.spec.params ?? null,
    encrypted: isEncryptionEnabled(),
    sourceSystem: input.sourceSystem ?? "signoz",
  })
}

function buildPayload(
  spec: SectionQuerySpec,
  scope: DashboardScope,
  timeRange: QueryTimeRange
): AgentQueryPayload {
  return {
    scope,
    queryKey: spec.queryKey,
    timeRange,
    params: { time_step: resolveDefaultStep(timeRange), ...spec.params },
  }
}

function transformQueryResult(
  spec: SectionQuerySpec,
  result: AgentQueryResult
): SectionQueryResult {
  const { queryKey, params } = spec
  const traceCoverage =
    queryKey === "framework.overview.event_stream"
      ? readTraceCoverage(
          result.meta,
          params?.allow_partial === true &&
            Boolean(params.agent_uuid) &&
            result.queryKey === queryKey,
          "operations"
        )
      : undefined
  return {
    ...(traceCoverage && { traceCoverage }),
    queryKey: result.queryKey,
    columns: result.columns,
    rows: result.rows,
    encrypted: result.meta.encrypted,
    queryTimeMs: result.meta.query_time_ms,
    computedAt: Date.now(),
    retainsAggregate: retainsAggregate(queryKey, result),
  }
}

export async function executeSectionQuery(input: {
  spaceId: string
  agentProduct: string
  spec: SectionQuerySpec
  scope: DashboardScope
  timeRange: QueryTimeRange
  sourceSystem?: AgentSourceSystem
  signal?: AbortSignal
}): Promise<SectionQueryResult> {
  if (!aggregateColumns(input.spec.queryKey)) {
    return executeSectionQueryUncached(input)
  }
  const cacheKey = buildRequestCacheKey(input)
  const cached = resultCache.get(cacheKey)
  if (cached && cached.expiresAt > Date.now()) {
    return cached.result
  }

  // The runtime payload can only be classified after it arrives. A new read
  // must not join an older request that could turn out to contain evidence.
  const generation = cacheGeneration
  const result = await executeSectionQueryUncached(input)
  if (
    generation === cacheGeneration &&
    result.retainsAggregate &&
    !input.signal?.aborted
  ) {
    resultCache.set(cacheKey, {
      expiresAt: result.computedAt + QUERY_RESULT_CACHE_TTL_MS,
      result,
    })
  }
  return result
}

async function executeSectionQueryUncached(input: {
  spaceId: string
  agentProduct: string
  spec: SectionQuerySpec
  scope: DashboardScope
  timeRange: QueryTimeRange
  sourceSystem?: AgentSourceSystem
  signal?: AbortSignal
}): Promise<SectionQueryResult> {
  const {
    spaceId,
    agentProduct,
    spec,
    scope,
    timeRange,
    sourceSystem,
    signal,
  } = input

  const payload = buildPayload(spec, scope, timeRange)

  const encrypted = isEncryptionEnabled()

  if (encrypted) {
    requireAgentQueryRandom()
    await ensureEncryptionKeyLoaded(spaceId, agentProduct, signal)
  }
  const body = encrypted ? await encryptAgentQueryPayload(payload) : payload

  const request = {
    spaceId,
    agentProduct,
    payload: body,
    encrypted,
    sourceSystem,
  }
  // Let the V2 client drain the response before releasing the physical slot.
  const result = await scheduleNativeQuery(
    () => postAgentDashboardQuery(request),
    signal
  )

  return transformQueryResult(spec, result)
}

// Called by useSectionQuery on manual refresh to drop stale cache entries.
export function clearResultCache(): void {
  cacheGeneration += 1
  resultCache.clear()
}
