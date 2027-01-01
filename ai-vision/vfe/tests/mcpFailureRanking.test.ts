import assert from "node:assert/strict"
import test from "node:test"

import {
  formatFailureShare,
  rankMcpServiceFailures,
} from "../src/labs/mcp/mcpFailureRanking.ts"
import type { McpOverview, McpServer } from "../src/labs/mcp/types.ts"

function makeServer(
  serverId: string,
  calls: number,
  errors?: number,
  extra: Partial<McpServer["stats"]> = {}
): McpServer {
  return {
    serverId,
    health: errors && errors > 0 ? "failing" : "healthy",
    sourceAgents: ["ClaudeCode"],
    lastSeen: "2026-10-29T00:00:00Z",
    stats: {
      calledToolCount: 1,
      calls,
      errors,
      errorRate:
        extra.errorRate !== undefined
          ? extra.errorRate
          : errors !== undefined && calls > 0
            ? errors / calls
            : 0,
      measuredCalls: calls,
      p50Ms: 10,
      p95Ms: 20,
      ...extra,
    },
  }
}

function makeOverview(overrides: Partial<McpOverview> = {}): McpOverview {
  return {
    serverCount: 0,
    calledToolCount: 0,
    calls: 0,
    errorRate: 0,
    measuredCalls: 0,
    p50Ms: 10,
    p95Ms: 20,
    ...overrides,
  }
}

test("ranks A (8/100), B (2/2), and C (0/200) with A first at 80% and B at 20%", () => {
  const servers = [
    makeServer("service-b", 2, 2),
    makeServer("service-c", 200, 0),
    makeServer("service-a", 100, 8),
  ]
  const ranking = rankMcpServiceFailures(
    servers,
    makeOverview({
      serverCount: 3,
      calls: 302,
      errors: 10,
      errorRate: 10 / 302,
    })
  )

  assert.equal(ranking.showProportions, true)
  assert.equal(ranking.totalKnownFailures, 10)
  assert.equal(ranking.hasCaveats, false)
  assert.deepEqual(ranking.rows, [
    {
      kind: "server",
      serverId: "service-a",
      errors: 8,
      calls: 100,
      share: 0.8,
    },
    {
      kind: "server",
      serverId: "service-b",
      errors: 2,
      calls: 2,
      share: 0.2,
    },
  ])
  assert.equal(formatFailureShare(ranking.rows[0].share), "80%")
  assert.equal(formatFailureShare(ranking.rows[1].share), "20%")
})

test("ranks top 3 failing services and groups remaining services into Other (1/16)", () => {
  const servers = [
    makeServer("service-a", 100, 8),
    makeServer("service-b", 2, 2),
    makeServer("service-c", 200, 0),
    makeServer("service-d", 40, 5),
    makeServer("service-e", 10, 1),
  ]
  const ranking = rankMcpServiceFailures(
    servers,
    makeOverview({
      serverCount: 5,
      calls: 352,
      errors: 16,
      errorRate: 16 / 352,
    })
  )

  assert.equal(ranking.showProportions, true)
  assert.equal(ranking.totalKnownFailures, 16)
  assert.deepEqual(ranking.rows, [
    {
      kind: "server",
      serverId: "service-a",
      errors: 8,
      calls: 100,
      share: 8 / 16,
    },
    {
      kind: "server",
      serverId: "service-d",
      errors: 5,
      calls: 40,
      share: 5 / 16,
    },
    {
      kind: "server",
      serverId: "service-b",
      errors: 2,
      calls: 2,
      share: 2 / 16,
    },
    {
      kind: "other",
      serverCount: 1,
      errors: 1,
      share: 1 / 16,
    },
  ])
  assert.equal(formatFailureShare(ranking.rows[0].share), "50%")
  assert.equal(formatFailureShare(ranking.rows[1].share), "31.3%")
  assert.equal(formatFailureShare(ranking.rows[2].share), "12.5%")
  assert.equal(formatFailureShare(ranking.rows[3].share), "6.3%")
})

test("aggregates multiple overflow services into Other and tie-breaks deterministically", () => {
  const servers = [
    makeServer("svc-z", 10, 4),
    makeServer("svc-a", 10, 4),
    makeServer("svc-m", 10, 4),
    makeServer("svc-d", 10, 2),
    makeServer("svc-e", 10, 1),
  ]
  const ranking = rankMcpServiceFailures(
    servers,
    makeOverview({ serverCount: 5, calls: 50, errors: 15 })
  )
  assert.deepEqual(
    ranking.rows.map((row) =>
      row.kind === "server" ? row.serverId : `other:${row.serverCount}`
    ),
    ["svc-a", "svc-m", "svc-z", "other:2"]
  )
  const other = ranking.rows[3]
  assert.equal(other.kind, "other")
  assert.equal(other.errors, 3)
  assert.equal(other.share, 3 / 15)
})

test("hides proportions when there are no failures and discloses incomplete or unknown data", () => {
  const clean = rankMcpServiceFailures(
    [makeServer("svc-a", 20, 0)],
    makeOverview({ serverCount: 1, calls: 20, errors: 0, errorRate: 0 })
  )
  assert.equal(clean.showProportions, false)
  assert.equal(clean.rows.length, 0)
  assert.equal(clean.hasCaveats, false)

  const unknownOnly = rankMcpServiceFailures(
    [
      makeServer("svc-u", 5, 0, {
        errorRate: null,
        reportedStatusCalls: 0,
        unknownStatusCalls: 5,
      }),
    ],
    makeOverview({
      serverCount: 1,
      calls: 5,
      errors: 0,
      errorRate: null,
      reportedStatusCalls: 0,
      unknownStatusCalls: 5,
    }),
    { scanned: 5, availableTraces: 10, truncated: true }
  )
  assert.equal(unknownOnly.showProportions, false)
  assert.equal(unknownOnly.rows.length, 0)
  assert.equal(unknownOnly.scanTruncated, true)
  assert.equal(unknownOnly.hasUnknownStatuses, true)
  assert.equal(unknownOnly.unknownStatusCalls, 5)
  assert.equal(unknownOnly.hasCaveats, true)

  const missingCounts = rankMcpServiceFailures(
    [makeServer("svc-legacy", 10, undefined, { errorRate: 0.2 })],
    makeOverview({ serverCount: 1, calls: 10, errorRate: 0.2 })
  )
  assert.equal(missingCounts.showProportions, false)
  assert.equal(missingCounts.hasMissingErrorCounts, true)
  assert.equal(missingCounts.hasCaveats, true)
})
