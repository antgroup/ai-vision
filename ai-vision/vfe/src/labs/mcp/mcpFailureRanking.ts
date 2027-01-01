import type { McpOverview, McpScanMeta, McpServer } from "./types"

export const MAX_RANKED_FAILING_SERVICES = 3

export type McpFailureRankingRow =
  | {
      kind: "server"
      serverId: string
      errors: number
      calls: number
      share: number
    }
  | {
      kind: "other"
      serverCount: number
      errors: number
      share: number
    }

export interface McpFailureRanking {
  rows: McpFailureRankingRow[]
  totalKnownFailures: number
  showProportions: boolean
  scanTruncated: boolean
  hasMissingErrorCounts: boolean
  hasUnknownStatuses: boolean
  unknownStatusCalls: number
  hasCaveats: boolean
}

function nonNegativeInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0
    ? value
    : null
}

function positiveInteger(value: unknown): number {
  const count = nonNegativeInteger(value)
  return count !== null && count > 0 ? count : 0
}

/**
 * Formats a failure share in [0, 1] as a concise percentage string.
 * Whole percentages drop the trailing `.0` (e.g. `80%`, `20%`), while
 * fractional values keep one decimal place (e.g. `6.3%`, `31.3%`).
 */
export function formatFailureShare(share: number): string {
  if (!Number.isFinite(share) || share < 0) return "—"
  const rounded = Math.round(share * 1000) / 10
  return Number.isInteger(rounded) ? `${rounded}%` : `${rounded.toFixed(1)}%`
}

/**
 * Ranks observed MCP services by known failed calls (`stats.errors`),
 * returning up to 3 top failing services plus an aggregated "Other" row
 * when more than 3 services have failures.
 *
 * Uses API counts directly, never counts unknown-status calls as successes,
 * discloses incomplete scans or missing counts, and hides proportions when
 * there are no known failures.
 */
export function rankMcpServiceFailures(
  servers: McpServer[],
  overview: McpOverview,
  scan?: McpScanMeta
): McpFailureRanking {
  const failingServers: { serverId: string; errors: number; calls: number }[] =
    []
  let hasMissingErrorCounts = false
  let serverUnknownStatusCalls = 0
  let serverHasUnknownStatus = false

  for (const server of servers) {
    const errors = nonNegativeInteger(server.stats.errors)
    const unknown = positiveInteger(server.stats.unknownStatusCalls)
    serverUnknownStatusCalls += unknown
    if (
      unknown > 0 ||
      (server.stats.calls > 0 && server.stats.errorRate === null)
    )
      serverHasUnknownStatus = true

    if (errors === null) {
      if (server.stats.calls > 0 && server.stats.errorRate !== 0)
        hasMissingErrorCounts = true
      continue
    }
    if (errors > 0) {
      failingServers.push({
        serverId: server.serverId,
        errors,
        calls: server.stats.calls,
      })
    }
  }

  failingServers.sort(
    (a, b) => b.errors - a.errors || a.serverId.localeCompare(b.serverId)
  )

  const sumServerErrors = failingServers.reduce(
    (sum, item) => sum + item.errors,
    0
  )
  const overviewErrors = nonNegativeInteger(overview.errors)
  if (
    overviewErrors === null &&
    overview.calls > 0 &&
    servers.length === 0 &&
    overview.errorRate !== 0
  ) {
    hasMissingErrorCounts = true
  }
  if (overviewErrors !== null && overviewErrors > sumServerErrors) {
    hasMissingErrorCounts = true
  }

  const totalKnownFailures =
    overviewErrors !== null
      ? Math.max(overviewErrors, sumServerErrors)
      : sumServerErrors

  const overviewUnknownStatusCalls = positiveInteger(
    overview.unknownStatusCalls
  )
  const unknownStatusCalls = Math.max(
    overviewUnknownStatusCalls,
    serverUnknownStatusCalls
  )
  const hasUnknownStatuses =
    unknownStatusCalls > 0 ||
    serverHasUnknownStatus ||
    (overview.calls > 0 && overview.errorRate === null)
  const scanTruncated = Boolean(scan?.truncated)

  const rows: McpFailureRankingRow[] = []
  if (totalKnownFailures > 0) {
    const top = failingServers.slice(0, MAX_RANKED_FAILING_SERVICES)
    const rest = failingServers.slice(MAX_RANKED_FAILING_SERVICES)
    for (const item of top) {
      rows.push({
        kind: "server",
        serverId: item.serverId,
        errors: item.errors,
        calls: item.calls,
        share: item.errors / totalKnownFailures,
      })
    }
    if (rest.length > 0) {
      const otherErrors = rest.reduce((sum, item) => sum + item.errors, 0)
      rows.push({
        kind: "other",
        serverCount: rest.length,
        errors: otherErrors,
        share: otherErrors / totalKnownFailures,
      })
    }
  }

  const showProportions = totalKnownFailures > 0 && rows.length > 0
  const hasCaveats =
    scanTruncated || hasMissingErrorCounts || hasUnknownStatuses

  return {
    rows,
    totalKnownFailures,
    showProportions,
    scanTruncated,
    hasMissingErrorCounts,
    hasUnknownStatuses,
    unknownStatusCalls,
    hasCaveats,
  }
}
