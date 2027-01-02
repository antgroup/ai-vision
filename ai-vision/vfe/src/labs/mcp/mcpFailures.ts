import type { McpOverview, McpServer } from "./types"

interface FailureRow {
  serverId: string | null
  count: number
}

function incomplete(stats: McpOverview | McpServer["stats"]) {
  return (
    stats.calls > 0 &&
    (stats.errorRate === null ||
      (stats.unknownStatusCalls ?? 0) > 0 ||
      (stats.reportedStatusCalls ?? stats.calls) < stats.calls)
  )
}

// The summary covers the entire window. Recent calls and rounded rates do not.
export function mcpFailures(
  servers: McpServer[],
  overview: McpOverview,
  truncated: boolean
) {
  let partial = truncated || incomplete(overview)
  const failures: { serverId: string; count: number }[] = []
  let known = 0
  for (const { serverId, stats } of servers) {
    const count = stats.errors
    if (incomplete(stats)) partial = true
    if (
      typeof count !== "number" ||
      !Number.isSafeInteger(count) ||
      count < 0 ||
      count > (stats.reportedStatusCalls ?? stats.calls)
    ) {
      if (stats.calls > 0) partial = true
      continue
    }
    if (count === 0) continue
    known += count
    if (serverId.trim()) failures.push({ serverId, count })
    else partial = true
  }
  const total = overview.errors
  if (total !== undefined && total !== known) partial = true
  // An older summary can include failures that lack per-server counts.
  if (
    typeof total === "number" &&
    Number.isSafeInteger(total) &&
    total > known &&
    total <= (overview.reportedStatusCalls ?? overview.calls)
  )
    known = total

  failures.sort(
    (a, b) =>
      b.count - a.count ||
      (a.serverId < b.serverId ? -1 : a.serverId > b.serverId ? 1 : 0)
  )
  const rows: FailureRow[] = failures.slice(0, 3)
  const other = known - rows.reduce((sum, row) => sum + row.count, 0)
  if (other > 0 && rows.length) rows.push({ serverId: null, count: other })
  return { rows, total: known, partial }
}
