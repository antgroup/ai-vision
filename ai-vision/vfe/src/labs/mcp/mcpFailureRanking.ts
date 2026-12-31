import type { McpServerListResult, McpServerStats } from "./types"

function isCount(value: number | undefined): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
}

function hasUnknownStatus(
  stats: Pick<
    McpServerStats,
    "calls" | "errorRate" | "reportedStatusCalls" | "unknownStatusCalls"
  >
) {
  return (
    stats.calls > 0 &&
    (stats.errorRate === null ||
      (stats.unknownStatusCalls ?? 0) > 0 ||
      (stats.reportedStatusCalls ?? stats.calls) < stats.calls)
  )
}

/** Rank the full observation summary, before catalogue filters and paging. */
export function rankMcpFailures({ overview, servers }: McpServerListResult) {
  const failing: { serverId: string; errors: number }[] = []
  let counted = 0
  let missingCounts = overview.serverCount > servers.length
  let unknownStatus = hasUnknownStatus(overview)

  for (const { serverId, stats } of servers) {
    unknownStatus ||= hasUnknownStatus(stats)
    if (!isCount(stats.errors)) {
      missingCounts ||= stats.calls > 0
      continue
    }
    if (stats.errors > 0) {
      counted += stats.errors
      failing.push({ serverId, errors: stats.errors })
    }
  }
  failing.sort(
    (a, b) => b.errors - a.errors || a.serverId.localeCompare(b.serverId, "en")
  )

  // A window total can include failures without per-server counts. They belong
  // in the denominator, but cannot be attributed to any ranked server or Other.
  const total = isCount(overview.errors)
    ? Math.max(overview.errors, counted)
    : counted
  missingCounts ||= overview.errors !== undefined && overview.errors !== counted
  const rows: { serverId: string | null; errors: number }[] = failing.slice(
    0,
    3
  )
  const other = counted - rows.reduce((sum, row) => sum + row.errors, 0)
  if (other > 0) rows.push({ serverId: null, errors: other })
  return { rows, total, missingCounts, unknownStatus }
}
