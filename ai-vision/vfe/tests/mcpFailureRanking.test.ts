import assert from "node:assert/strict"
import test from "node:test"

import { rankMcpFailedCalls } from "../src/labs/mcp/mcpFailureRanking.ts"
import type {
  McpOverview,
  McpServer,
  McpServerStats,
} from "../src/labs/mcp/types.ts"

const stats = {
  calledToolCount: 1,
  calls: 10,
  errorRate: 0,
  measuredCalls: null,
  p50Ms: null,
  p95Ms: null,
}

function server(serverId: string, counts: Partial<McpServerStats>): McpServer {
  return {
    serverId,
    health: "unknown",
    lastSeen: null,
    sourceAgents: [],
    stats: { ...stats, ...counts },
  }
}

function rank(servers: McpServer[], overview: Partial<McpOverview> = {}) {
  return rankMcpFailedCalls({
    servers,
    overview: {
      ...stats,
      serverCount: servers.length,
      calls: servers.reduce((sum, s) => sum + s.stats.calls, 0),
      ...overview,
    },
  })
}

const abc = [
  server("A", { calls: 100, errors: 8, errorRate: 0.08 }),
  server("B", { calls: 2, errors: 2, errorRate: 1 }),
  server("C", { calls: 200, errors: 0 }),
]

test("Other sums every service after the third", () => {
  const servers = [1, 2, 3, 6, 8, 12].map((errors) =>
    server(String(errors), { calls: 20, errors })
  )
  const { ranked, other } = rank(servers)
  assert.deepEqual(other, {
    errors: 6,
    share: 6 / 32,
    serviceCount: 3,
  })
  assert.equal(
    ranked.reduce((sum, s) => sum + s.share, other.share),
    1
  )
})

test("server IDs break ties across the top three boundary", () => {
  const servers = ["gamma", "beta", "alpha", "delta"].map((id) =>
    server(id, { errors: 2 })
  )
  const { ranked, other } = rank(servers)
  assert.deepEqual(
    ranked.map((s) => s.serverId),
    ["alpha", "beta", "delta"]
  )
  assert.equal(other?.share, 2 / 8)
})

test("an error rate cannot supply a missing failure count", () => {
  const result = rank([server("A", { errorRate: 0.5 })])
  assert.deepEqual(result.ranked, [])
  assert.equal(result.totalKnownFailures, 0)
  assert.equal(result.partial, true)
})

test("mismatched totals flag gaps without inflating shares or Other", () => {
  const higher = rank(abc, { errors: 12 })
  assert.equal(higher.totalKnownFailures, 12)
  assert.equal(higher.ranked[0].share, 8 / 12)
  assert.equal(higher.other, null)
  assert.equal(higher.partial, true)

  const lower = rank(abc, { errors: 8 })
  assert.equal(lower.totalKnownFailures, 10)
  assert.equal(lower.partial, true)
  assert.ok(lower.ranked.every((s) => s.share <= 1))
})
