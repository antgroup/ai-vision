import type { McpOverview, McpScanMeta, McpServer } from "./types"

export const MAX_RANKED_FAILURE_SERVICES = 3

export interface McpFailedServiceItem {
  serverId: string
  errors: number
  share: number
}

export interface McpFailedOtherBucket {
  errors: number
  share: number
  serviceCount: number
}

export interface McpFailureRanking {
  totalKnownFailures: number
  ranked: McpFailedServiceItem[]
  other: McpFailedOtherBucket | null
  partial: boolean
}

function count(value: unknown) {
  return typeof value === "number" && Number.isInteger(value) && value >= 0
    ? value
    : null
}

function hasUnknownStatus(stats: McpOverview | McpServer["stats"]) {
  const reported = count(stats.reportedStatusCalls)
  const unknown =
    count(stats.unknownStatusCalls) ??
    (reported === null ? 0 : stats.calls - reported)
  return unknown > 0 || (stats.calls > 0 && stats.errorRate === null)
}

export function rankMcpFailedCalls({
  overview,
  servers,
  scan,
}: {
  overview: McpOverview
  servers: readonly McpServer[]
  scan?: McpScanMeta
}): McpFailureRanking {
  const failing: { serverId: string; errors: number }[] = []
  let serverCallSum = 0
  let serverErrorSum = 0
  let missingErrors = false
  for (const { serverId, stats } of servers) {
    serverCallSum += stats.calls
    const errors = count(stats.errors)
    if (errors === null) missingErrors = true
    else if (errors > 0) {
      serverErrorSum += errors
      failing.push({ serverId, errors })
    }
  }

  const overviewErrors = count(overview.errors)
  const totalKnownFailures = Math.max(overviewErrors ?? 0, serverErrorSum)
  failing.sort(
    (a, b) => b.errors - a.errors || a.serverId.localeCompare(b.serverId)
  )
  const ranked = failing.slice(0, MAX_RANKED_FAILURE_SERVICES).map((item) => ({
    ...item,
    share: item.errors / totalKnownFailures,
  }))
  const rankedErrors = ranked.reduce((sum, item) => sum + item.errors, 0)
  const otherErrors = serverErrorSum - rankedErrors

  return {
    totalKnownFailures,
    ranked,
    other: otherErrors
      ? {
          errors: otherErrors,
          share: otherErrors / totalKnownFailures,
          serviceCount: failing.length - ranked.length,
        }
      : null,
    partial:
      scan?.truncated === true ||
      missingErrors ||
      overview.serverCount !== servers.length ||
      overview.calls !== serverCallSum ||
      (overviewErrors !== null && overviewErrors !== serverErrorSum) ||
      hasUnknownStatus(overview) ||
      servers.some((server) => hasUnknownStatus(server.stats)),
  }
}

export function formatFailureShare(share: number): string {
  if (!Number.isFinite(share) || share <= 0) return "0%"
  if (share < 0.001) return "<0.1%"
  return `${(share * 100).toFixed(1).replace(/\.0$/, "")}%`
}
