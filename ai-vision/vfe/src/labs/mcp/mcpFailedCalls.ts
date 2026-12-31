import type { McpServerListResult } from "./types"

const TOP_SERVERS = 3

/** Rank servers by reported failure counts. A count the API omits stays unknown. */
export function rankFailedCalls({
  overview,
  servers,
}: Pick<McpServerListResult, "overview" | "servers">) {
  const ranked = servers
    .map(({ serverId, stats }) => ({ serverId, errors: stats.errors ?? 0 }))
    .filter(({ errors }) => errors > 0)
    .sort((a, b) => b.errors - a.errors || a.serverId.localeCompare(b.serverId))
  const sum = (rows: typeof ranked) =>
    rows.reduce((total, { errors }) => total + errors, 0)
  const attributed = sum(ranked)
  // The window total can exceed the per-server counts; that gap has no known
  // owner, so it stays in the denominator and out of "Other".
  const total = Math.max(attributed, overview.errors ?? 0)
  return {
    top: ranked.slice(0, TOP_SERVERS),
    other: sum(ranked.slice(TOP_SERVERS)),
    total,
    missingCounts:
      total > attributed ||
      servers.some(
        ({ stats }) => stats.calls > 0 && typeof stats.errors !== "number"
      ),
  }
}
