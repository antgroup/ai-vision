import type { McpOverview, McpScanMeta, McpServer } from "./types"

export const MAX_FAILED_CALL_RANKING_ITEMS = 3

export interface McpFailedCallRankItem {
  kind: "server" | "other"
  serverId?: string
  serviceCount: number
  errors: number
  share: number
  calls: number
}

export interface McpFailedCallsRanking {
  items: McpFailedCallRankItem[]
  totalFailures: number
  unknownStatusCalls: number
  missingErrorCountServers: number
  breakdownIncomplete: boolean
  scanTruncated: boolean
  showProportions: boolean
}

function knownNonNegativeCount(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? value
    : null
}

/**
 * Ranks up to 3 MCP services by API-reported known failed calls (`stats.errors`)
 * and groups any remaining failing services into "Other".
 *
 * Unknown-status calls are tracked separately and never counted as successes
 * or failures; proportions are hidden when there are no known failures.
 */
export function buildMcpFailedCallsRanking(
  servers: readonly McpServer[],
  overview?: Pick<McpOverview, "errors" | "unknownStatusCalls">,
  scan?: Pick<McpScanMeta, "truncated">
): McpFailedCallsRanking {
  const failing: Array<{ serverId: string; errors: number; calls: number }> = []
  let serverErrorSum = 0
  let serverUnknownSum = 0
  let missingErrorCountServers = 0

  for (const server of servers) {
    const errors = knownNonNegativeCount(server.stats.errors)
    if (errors === null) {
      if (server.stats.calls > 0) missingErrorCountServers += 1
    } else if (errors > 0) {
      failing.push({
        serverId: server.serverId,
        errors,
        calls: server.stats.calls,
      })
      serverErrorSum += errors
    }

    const unknown = knownNonNegativeCount(server.stats.unknownStatusCalls)
    if (unknown !== null) serverUnknownSum += unknown
  }

  failing.sort(
    (a, b) => b.errors - a.errors || a.serverId.localeCompare(b.serverId)
  )

  const overviewErrors = knownNonNegativeCount(overview?.errors)
  const overviewUnknown = knownNonNegativeCount(overview?.unknownStatusCalls)
  const unknownStatusCalls =
    overviewUnknown !== null ? overviewUnknown : serverUnknownSum
  const totalFailures =
    overviewErrors !== null
      ? Math.max(serverErrorSum, overviewErrors)
      : serverErrorSum
  const breakdownIncomplete =
    missingErrorCountServers > 0 ||
    (overviewErrors !== null && overviewErrors > serverErrorSum)
  const scanTruncated = Boolean(scan?.truncated)

  if (totalFailures <= 0 || failing.length === 0) {
    return {
      items: [],
      totalFailures,
      unknownStatusCalls,
      missingErrorCountServers,
      breakdownIncomplete,
      scanTruncated,
      showProportions: false,
    }
  }

  const top = failing.slice(0, MAX_FAILED_CALL_RANKING_ITEMS)
  const rest = failing.slice(MAX_FAILED_CALL_RANKING_ITEMS)

  const items: McpFailedCallRankItem[] = top.map((entry) => ({
    kind: "server",
    serverId: entry.serverId,
    serviceCount: 1,
    errors: entry.errors,
    share: entry.errors / totalFailures,
    calls: entry.calls,
  }))

  if (rest.length > 0) {
    const otherErrors = rest.reduce((sum, entry) => sum + entry.errors, 0)
    const otherCalls = rest.reduce((sum, entry) => sum + entry.calls, 0)
    items.push({
      kind: "other",
      serviceCount: rest.length,
      errors: otherErrors,
      share: otherErrors / totalFailures,
      calls: otherCalls,
    })
  }

  return {
    items,
    totalFailures,
    unknownStatusCalls,
    missingErrorCountServers,
    breakdownIncomplete,
    scanTruncated,
    showProportions: true,
  }
}

export function formatFailureSharePercent(share: number): string {
  const pct = share * 100
  if (Math.abs(pct - Math.round(pct)) < 0.05) return `${Math.round(pct)}%`
  return `${pct.toFixed(1)}%`
}
