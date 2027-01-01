/** Local UI fixtures only. No services, projects, credentials or real evaluations are created. */
import type { McpServerConfig } from "../../src/labs/mcp/types"
import { localVersionObservation } from "./version.fixtures.ts"

export const guideTraceId = "a1111111111111111111111111111111"
export const guideComparisonTraceId = "b1111111111111111111111111111111"
export const guideThirdTraceId = "c1111111111111111111111111111111"
export const guideSkillTraceId = "c2222222222222222222222222222222"
export const guideSkillSpanId = "5555555555555555"
export const guideMemoryTraceId = "d1111111111111111111111111111111"
export const guideMemorySpanId = "8888888888888888"
export const guideMemoryPolicy = "Never include account numbers in the handoff."
export const guideSubagentTraceId = "e1111111111111111111111111111111"
export const guideSubagentSpanId = "a1a1a1a1a1a1a1a1"
export const guideUnknownUsageTraceId = "f1111111111111111111111111111111"
export const guideUnknownUsageSpanId = "b1b1b1b1b1b1b1b1"
export const guidePreviousTraceId = "e2222222222222222222222222222222"
export const guideCostScene = "demo-0123456789ab"
export const guideDemoSessionId = "demo-customer-support"
export const guideAgent = "11111111-1111-4111-8111-111111111111"
export const guideSpace = "space-a"
export const guideStart =
  "/dashboard?spaceId=space-a&agent=langfuse&agent_uuid=" +
  guideAgent +
  "&range=7d"
export type FixtureState = {
  guidePending?: boolean
  guideUpdates?: unknown[]
  guideUpdateError?: boolean
  demoWrites?: unknown[]
  demoPostAttempts?: unknown[]
  demoPostBusy?: boolean
  demoPostUnavailable?: boolean
  demoTraceReads?: number
  demoReadThrottled?: boolean
  avaTimeoutTrace?: boolean
  avaComparisonFailure?: boolean
  avaRetryFailure?: boolean
  avaModelConnection?: boolean
  avaSpanError?: boolean
  serviceIdentity?: boolean
  metricsQueries?: Record<string, string>[]
  comparisonTraceReads?: number
  comparisonDetailError?: boolean
  comparisonPartial?: boolean
  invalidComparisonReceipt?: boolean
  mcpConfigWrites?: McpServerConfig[][]
  mcpConfigs?: McpServerConfig[]
  mcpConfigReadbacks?: number
  mcpSaveError?: boolean
  mcpConfigError?: boolean
  mcpReadbackMissing?: boolean
  registrySearches?: { source: string; query: string }[]
  registryDetails?: string[]
  diagnoseModes?: ("rule" | "llm")[]
  submittedDiagnoser?: string
  creates?: number
  agentRemovalAttempts?: number
  agentRemovalFailures?: number
  agentRemovalLostResponses?: number
  agentRemovalFailureStatus?: number
  agentRemovalFailureHtml?: boolean
  agentRemovalStatusFailure?: boolean
  agentRemovalStatusFailureAfterRead?: boolean
  agentRemovalStatusAfterRead?: "active" | "removed"
  agentRemovalStatusReads?: number
  agentRemovalTeamSpaceRestricted?: boolean
  agentRemoved?: boolean
  keyWrites?: number
  markWrites?: number
  savedFramework?: string | null
  secondApp?: string
  secondAgentName?: string
  traceListQueries?: Array<{
    agentUuid: string | null
    filters: unknown
  }>
  diagnoseStatsStatus?: number
  diagnoseStatsSignalOnly?: boolean
  extraRuleOption?: boolean
  detailError?: boolean
  partialTrace?: boolean
  metricsError?: boolean
  dashboardSectionsEmpty?: boolean
  dashboardSectionsError?: boolean
  empty?: boolean
  error?: boolean
  denied?: boolean
  noAgent?: boolean
  running?: boolean
  recordsMissing?: boolean
  runs: number
  requestId?: string
  unexpected: string[]
}
const now = "2026-11-11T01:00:00.000Z"
const span = (
  span_id: string,
  parent_span_id: string | undefined,
  name: string,
  start: number,
  duration: number,
  attrs: Record<string, unknown>,
  error = ""
) => ({
  trace_id: guideTraceId,
  span_id,
  parent_span_id,
  name,
  start_time_unix_nano: new Date(Date.parse(now) + start).toISOString(),
  end_time_unix_nano: new Date(
    Date.parse(now) + start + duration
  ).toISOString(),
  attributes: attrs,
  status: {
    code: error ? "STATUS_CODE_ERROR" : "STATUS_CODE_OK",
    message: error,
  },
})
export const guideTrace = {
  meta: { complete: true, expectedSpanCount: 3 },
  traceId: guideTraceId,
  spans: [
    span("1111111111111111", undefined, "EZsell · 客户资料整理", 0, 4800, {
      "gen_ai.operation.name": "invoke_agent",
    }),
    span("2222222222222222", "1111111111111111", "ChatOpenAI", 0, 1200, {
      "gen_ai.operation.name": "chat",
      "gen_ai.request.model": "example-model",
      "gen_ai.usage.input_tokens": 1200,
      "gen_ai.usage.output_tokens": 320,
      "gen_ai.input.messages":
        '[{"role":"user","content":"帮我查一下客户的技术需求"}]',
      "gen_ai.output.messages":
        '[{"role":"assistant","content":"先检索客户资料，再整理关键需求。"}]',
    }),
    span(
      "3333333333333333",
      "1111111111111111",
      "knowledge_search",
      1300,
      3500,
      {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "knowledge_search",
        "input.value": '{"query":"客户技术需求"}',
        "output.value": '{"error":"Search timed out"}',
      },
      "Search timed out"
    ),
  ],
  semantics: {
    rootObservationId: "1111111111111111",
    rootSelectionReason: "trace_root:explicit",
    missingParentIds: [],
    input: "帮我查一下客户的技术需求",
    output: "检索超时，请重试。",
    outputState: "available",
  },
}
const guideDemoTrace = {
  ...guideTrace,
  spans: guideTrace.spans.map((entry) =>
    entry.span_id === "3333333333333333"
      ? {
          ...entry,
          attributes: {
            ...entry.attributes,
            "gen_ai.tool.name": "mcp__storage_policy__knowledge_search",
            "gen_ai.tool.call.arguments": '{"query":"客户技术需求"}',
            "gen_ai.tool.call.result": '{"error":"Search timed out"}',
          },
        }
      : entry
  ),
}
const guideComparisonTrace = {
  ...guideDemoTrace,
  traceId: guideComparisonTraceId,
  spans: guideDemoTrace.spans.map((entry, index) => ({
    ...entry,
    trace_id: guideComparisonTraceId,
    span_id: String(index + 4).repeat(16),
    parent_span_id: index === 0 ? undefined : "4444444444444444",
    status: { code: "STATUS_CODE_OK", message: "" },
    attributes: {
      ...entry.attributes,
      ...(index === 2
        ? {
            "output.value": '{"result":"Policy found"}',
            "gen_ai.tool.call.result": '{"result":"Policy found"}',
          }
        : {}),
    },
  })),
  semantics: {
    ...guideTrace.semantics,
    rootObservationId: "4444444444444444",
    output: "Policy found",
  },
}
const timeoutSpanId = (trace: string, index: number) =>
  `${trace[0]}20000000000000${index}`
export const guideFailedRetrieveId = timeoutSpanId(guideTraceId, 3)
export const guideRetryId = timeoutSpanId(guideTraceId, 4)
export const guideComparisonStorageId = timeoutSpanId(guideComparisonTraceId, 5)

function timeoutTrace(traceId: string, extraFailure?: string) {
  const root = timeoutSpanId(traceId, 1)
  const tool = (index: number, name: string, start: number) => {
    const id = timeoutSpanId(traceId, index)
    const error =
      id === guideFailedRetrieveId || id === extraFailure
        ? "504 Gateway Timeout"
        : ""
    return span(
      id,
      root,
      name,
      start,
      1000,
      {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": `mcp__storage_policy__${name}`,
        "gen_ai.tool.call.arguments": '{"tenant":"atlas"}',
        "gen_ai.tool.call.result": JSON.stringify(
          error ? { error } : { result: "OK" }
        ),
      },
      error
    )
  }
  const spans = [
    span(root, undefined, "Review storage policy", 0, 4800, {
      "gen_ai.operation.name": "invoke_agent",
    }),
    span(timeoutSpanId(traceId, 2), root, "ChatOpenAI", 0, 1200, {
      "gen_ai.operation.name": "chat",
      "gen_ai.request.model": "example-model",
    }),
    tool(3, "retrieve_policy", 1300),
    tool(4, "retrieve_policy", 2500),
    tool(5, "calculate_storage", 3700),
  ].map((entry) => ({ ...entry, trace_id: traceId }))
  return {
    traceId,
    spans,
    meta: { complete: true, expectedSpanCount: spans.length },
    semantics: {
      ...guideTrace.semantics,
      rootObservationId: root,
      input: "Check the storage policy for Atlas.",
      output: "Storage review complete.",
    },
  }
}
export const guideTimeoutTrace = timeoutTrace(guideTraceId)
export const guideTimeoutComparisonTrace = timeoutTrace(guideComparisonTraceId)
export const withRetryFailure = () => timeoutTrace(guideTraceId, guideRetryId)
export const withComparisonFailure = () =>
  timeoutTrace(guideComparisonTraceId, guideComparisonStorageId)

function timeoutDetail(path: string, state: FixtureState) {
  if (!state.avaTimeoutTrace || !state.demoWrites?.length) return
  if (path.includes(guideTraceId))
    return state.avaRetryFailure ? withRetryFailure() : guideTimeoutTrace
  if (path.includes(guideComparisonTraceId))
    return state.avaComparisonFailure
      ? withComparisonFailure()
      : guideTimeoutComparisonTrace
}

const guideThirdTrace = {
  ...guideDemoTrace,
  traceId: guideThirdTraceId,
  spans: guideDemoTrace.spans.map((entry) => ({
    ...entry,
    trace_id: guideThirdTraceId,
  })),
}
const guideSkillTrace = {
  ...guideTrace,
  traceId: guideSkillTraceId,
  spans: [
    span(
      "5111111111111111",
      undefined,
      "Audit a storage retention plan",
      0,
      1200,
      {
        "gen_ai.operation.name": "invoke_agent",
      }
    ),
    span(guideSkillSpanId, "5111111111111111", "retention-audit", 120, 480, {
      "gen_ai.operation.name": "execute_tool",
      "gen_ai.tool.name": "retention-audit",
      "agentic.tool.type": "skill",
      "agentic.tool.name": "retention-audit",
      "agentic.tool.raw_name": "retention-audit",
      "agentic.skill.name": "retention-audit",
      "gen_ai.tool.call.id": "call-skill-retention",
      "gen_ai.tool.call.arguments": JSON.stringify({
        tenant: "atlas",
        daily_gib: 12,
        reserved_gib: 150,
        encryption_enabled: true,
      }),
      "gen_ai.tool.call.result": JSON.stringify({
        policy_id: "policy-atlas",
        retention_days: 14,
        required_gib: 168,
        shortfall_gib: 18,
        checks: {
          capacity_for_retention_window: "fail",
          archive_encryption: "pass",
        },
        ready_for_release: false,
      }),
    }),
    span(
      "5333333333333333",
      "5111111111111111",
      "Summarize the retention audit",
      650,
      500,
      {
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "gpt-4o-mini",
        "gen_ai.usage.input_tokens": 240,
        "gen_ai.usage.output_tokens": 95,
        "gen_ai.usage.total_tokens": 335,
        "langfuse.observation.cost_details": JSON.stringify({
          input: 0.000036,
          output: 0.000057,
          total: 0.000093,
        }),
        "gen_ai.output.messages":
          '[{"role":"assistant","content":"Hold sign-off. Raise the reserve to 168 GiB (18 GiB short)."}]',
      }
    ),
  ].map((entry) => ({ ...entry, trace_id: guideSkillTraceId })),
  semantics: {
    ...guideTrace.semantics,
    rootObservationId: "5111111111111111",
    input: "Review Atlas's release plan with the retention-audit skill.",
    output: "Hold sign-off. Raise the reserve to 168 GiB (18 GiB short).",
  },
}
const guideSubagentMarkdown =
  "# Orion release readiness\n\n" +
  "**Decision:** Ready for rollout — 300 GiB reserved (`reservation-orion-300`).\n\n" +
  "- **Capacity:** `10 GiB/day × 30 days = 300 GiB`\n" +
  "- **Verifier evidence:** `policy-verifier` checked `capacity-checklist` against `policy-orion`.\n" +
  "- **Approval reason:** `policy-engine` auto-approved (confidence 0.94) because the reservation matches the verified retention requirement.\n"
const guideSubagentHtml =
  '<!doctype html><html lang="en"><head><meta charset="utf-8">' +
  "<title>Orion release readiness</title><style>" +
  "*{box-sizing:border-box}" +
  "body{font-family:system-ui,-apple-system,sans-serif;margin:0;padding:28px 24px;" +
  "background:#f8fafc;color:#0f172a;line-height:1.5}" +
  "main{max-width:760px;margin:0 auto;display:grid;gap:18px}" +
  ".card{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:20px 22px}" +
  ".top{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:flex-start;gap:12px}" +
  ".eyebrow{font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;" +
  "color:#475569;margin:0 0 4px}" +
  "h1{font-size:22px;margin:0}h2{font-size:15px;margin:0 0 14px;color:#0f172a}" +
  ".badge{display:inline-block;padding:4px 10px;border-radius:999px;font-size:12px;" +
  "font-weight:600;background:#ecfdf5;color:#047857;border:1px solid #a7f3d0}" +
  ".meta{display:flex;flex-wrap:wrap;gap:8px 18px;margin-top:12px;font-size:13px;color:#475569}" +
  ".meta code,.step code{background:#f1f5f9;padding:1px 6px;border-radius:4px;" +
  "color:#0f172a;font-size:12px}" +
  ".stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));" +
  "gap:10px;margin-bottom:16px}" +
  ".stat{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px 12px}" +
  ".stat span{display:block;font-size:11px;color:#64748b;text-transform:uppercase;" +
  "letter-spacing:.04em}" +
  ".stat strong{font-size:18px;color:#0f172a}.stat .ok{color:#047857}" +
  ".bars{display:grid;gap:12px}.bar-row{display:grid;gap:6px}" +
  ".bar-head{display:flex;flex-wrap:wrap;justify-content:space-between;gap:6px;font-size:13px}" +
  ".bar-head small{color:#64748b}" +
  ".track{height:12px;background:#e2e8f0;border-radius:999px;overflow:hidden}" +
  ".fill-req{height:100%;width:100%;background:#334155;border-radius:999px}" +
  ".fill-res{height:100%;width:100%;background:#059669;border-radius:999px}" +
  ".flow{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:0 0 14px;" +
  "font-size:12px;font-weight:600;color:#475569}" +
  ".pill{padding:3px 10px;border-radius:999px;background:#ecfdf5;color:#047857;" +
  "border:1px solid #a7f3d0}" +
  ".timeline{list-style:none;margin:0;padding:0;display:grid;gap:10px}" +
  ".step{display:grid;grid-template-columns:28px 1fr;gap:12px;align-items:start;" +
  "background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;padding:12px 14px}" +
  ".step-num{width:28px;height:28px;border-radius:999px;background:#ecfdf5;color:#047857;" +
  "border:1px solid #a7f3d0;display:flex;align-items:center;justify-content:center;" +
  "font-size:12px;font-weight:700}" +
  ".step-title{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:14px;" +
  "font-weight:600;margin:0 0 4px}" +
  ".tag{font-size:11px;font-weight:600;padding:2px 8px;border-radius:999px;" +
  "background:#e2e8f0;color:#334155}" +
  ".tag-ok{background:#ecfdf5;color:#047857}" +
  ".step p{margin:0;font-size:13px;color:#475569}" +
  "</style></head><body><main>" +
  '<header class="card"><div class="top"><div>' +
  '<p class="eyebrow">Release status report</p>' +
  "<h1>Orion release readiness</h1></div>" +
  '<span class="badge">Ready · 300 / 300 GiB reserved</span></div>' +
  '<div class="meta">' +
  "<span>Policy: <code>policy-orion</code></span>" +
  "<span>Retention: <strong>30 days</strong> (application audit logs)</span>" +
  "<span>Reservation: <code>reservation-orion-300</code></span>" +
  "</div></header>" +
  '<section class="card"><h2>Required vs. reserved capacity</h2>' +
  '<div class="stats">' +
  '<div class="stat"><span>Required</span><strong>300 GiB</strong></div>' +
  '<div class="stat"><span>Reserved</span><strong class="ok">300 GiB</strong></div>' +
  '<div class="stat"><span>Shortfall</span><strong class="ok">0 GiB</strong></div>' +
  '<div class="stat"><span>Daily rate</span><strong>10 GiB/day</strong></div>' +
  '</div><div class="bars">' +
  '<div class="bar-row"><div class="bar-head"><strong>Required capacity</strong>' +
  "<small>10 GiB/day × 30 days = 300 GiB</small></div>" +
  '<div class="track"><div class="fill-req"></div></div></div>' +
  '<div class="bar-row"><div class="bar-head"><strong>Reserved capacity</strong>' +
  "<small>300 GiB in capacity_registry (100% covered)</small></div>" +
  '<div class="track"><div class="fill-res"></div></div></div>' +
  "</div></section>" +
  '<section class="card"><h2>Verification → Approval → Reservation</h2>' +
  '<div class="flow">' +
  '<span class="pill">1. Verification</span><span>→</span>' +
  '<span class="pill">2. Approval</span><span>→</span>' +
  '<span class="pill">3. Reservation</span></div>' +
  '<ol class="timeline">' +
  '<li class="step"><div class="step-num">1</div><div>' +
  '<div class="step-title">Verification <span class="tag">policy-verifier</span> ' +
  '<span class="tag tag-ok">Passed</span></div>' +
  "<p>Read <code>capacity-checklist</code> and confirmed <code>policy-orion</code> " +
  "keeps application audit logs for 30 days (300 GiB required).</p></div></li>" +
  '<li class="step"><div class="step-num">2</div><div>' +
  '<div class="step-title">Approval <span class="tag">policy-engine</span> ' +
  '<span class="tag tag-ok">Auto-approved · 0.94</span></div>' +
  "<p>Approved <code>capacity_registry.reserve_quota</code> because the reservation " +
  "matches the verified retention requirement.</p></div></li>" +
  '<li class="step"><div class="step-num">3</div><div>' +
  '<div class="step-title">Reservation <span class="tag">capacity_registry</span> ' +
  '<span class="tag tag-ok">Reserved</span></div>' +
  "<p>Reserved 300 GiB in the encrypted archive under " +
  "<code>reservation-orion-300</code>.</p></div></li>" +
  "</ol></section></main></body></html>"
const guideSubagentTrace = {
  meta: { complete: true, expectedSpanCount: 9 },
  traceId: guideSubagentTraceId,
  spans: [
    span("a0a0a0a0a0a0a0a0", undefined, "Orion release readiness", 0, 2600, {}),
    span("a0a0a0a0a0a0a0a1", "a0a0a0a0a0a0a0a0", "Release reviewer", 20, 2500, {
      "langfuse.observation.type": "agent",
      "gen_ai.operation.name": "invoke_agent",
      "gen_ai.input.messages":
        '[{"role":"user","content":"Prepare Orion\'s release readiness report."}]',
      "gen_ai.output.messages": JSON.stringify([
        { role: "assistant", content: guideSubagentMarkdown },
      ]),
    }),
    span(guideSubagentSpanId, "a0a0a0a0a0a0a0a1", "policy-verifier", 100, 900, {
      "langfuse.observation.type": "tool",
      "gen_ai.operation.name": "execute_tool",
      "agentic.tool.type": "subagent",
      "agentic.tool.name": "policy-verifier",
      "agentic.tool.raw_name": "policy-verifier",
      "agentic.subagent.id": "demo-orion-policy-verifier",
      "agentic.subagent.type": "policy-verifier",
      "agentic.subagent.mode": "sync",
      "gen_ai.tool.call.arguments": JSON.stringify({
        task: "Verify Orion's retention checklist before we reserve 300 GiB.",
        tenant: "orion",
      }),
      "gen_ai.tool.call.result": JSON.stringify({
        status: "success",
        verdict: "Checklist passed: 300 GiB required.",
      }),
    }),
    span(
      "a2a2a2a2a2a2a2a2",
      guideSubagentSpanId,
      "invoke_agent policy-verifier",
      120,
      820,
      {
        "langfuse.observation.type": "agent",
        "gen_ai.operation.name": "invoke_agent",
        "gen_ai.agent.name": "policy-verifier",
        "agentic.subagent.id": "demo-orion-policy-verifier",
        "agentic.subagent.type": "policy-verifier",
        "agentic.subagent.mode": "sync",
      }
    ),
    span("a3a3a3a3a3a3a3a3", "a2a2a2a2a2a2a2a2", "read_file", 160, 200, {
      "langfuse.observation.type": "tool",
      "gen_ai.operation.name": "execute_tool",
      "gen_ai.tool.name": "read_file",
      "agentic.tool.type": "builtin",
      "agentic.tool.name": "read_file",
      "gen_ai.tool.call.arguments": JSON.stringify({
        file_path: "/workspace/skills/capacity-checklist/SKILL.md",
      }),
      "gen_ai.tool.call.result":
        "---\nname: capacity-checklist\n---\n# Capacity checklist",
    }),
    span(
      "a4a4a4a4a4a4a4a4",
      "a0a0a0a0a0a0a0a1",
      "Approve the quota reservation",
      1100,
      120,
      {
        "agentic.decision.type": "tool_approval",
        "agentic.decision.provider": "policy-engine",
        "agentic.decision.model": "jev-latest",
        "agentic.decision.choice": "allow",
        "agentic.decision.applied": "allow",
        "agentic.decision.action": "auto_approved",
        "agentic.decision.confidence": 0.94,
        "agentic.decision.options": JSON.stringify({
          allow: 0.94,
          ask_user: 0.05,
          deny: 0.01,
        }),
        "gen_ai.tool.call.id": "call-reserve-quota-1",
      }
    ),
    span("a5a5a5a5a5a5a5a5", "a0a0a0a0a0a0a0a1", "reserve_quota", 1250, 300, {
      "langfuse.observation.type": "tool",
      "gen_ai.operation.name": "execute_tool",
      "agentic.tool.type": "mcp",
      "agentic.tool.name": "capacity_registry.reserve_quota",
      "agentic.tool.raw_name": "mcp__capacity_registry__reserve_quota",
      "gen_ai.tool.name": "mcp__capacity_registry__reserve_quota",
      "gen_ai.tool.call.id": "call-reserve-quota-1",
      "gen_ai.tool.call.arguments": JSON.stringify({
        tenant: "orion",
        gib: 300,
      }),
      "gen_ai.tool.call.result": JSON.stringify({
        tenant: "orion",
        reserved_gib: 300,
        reservation_id: "reservation-orion-300",
        state: "reserved",
      }),
    }),
    span(
      "a6a6a6a6a6a6a6a6",
      "a0a0a0a0a0a0a0a1",
      "Draft the release readiness report",
      1600,
      450,
      {
        "langfuse.observation.type": "generation",
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "gpt-4.1-mini",
        "gen_ai.usage.input_tokens": 420,
        "gen_ai.usage.output_tokens": 185,
        "gen_ai.usage.total_tokens": 605,
        "langfuse.observation.cost_details": JSON.stringify({
          input: 0.000168,
          output: 0.000296,
          total: 0.000464,
        }),
        "gen_ai.output.messages": JSON.stringify([
          { role: "assistant", content: guideSubagentMarkdown },
        ]),
        "langfuse.observation.output": JSON.stringify([
          { role: "assistant", content: guideSubagentMarkdown },
        ]),
      }
    ),
    span(
      "a7a7a7a7a7a7a7a7",
      "a0a0a0a0a0a0a0a1",
      "publish_status_page",
      2100,
      350,
      {
        "langfuse.observation.type": "tool",
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "publish_status_page",
        "agentic.tool.type": "builtin",
        "agentic.tool.name": "publish_status_page",
        "gen_ai.tool.call.arguments": JSON.stringify({
          title: "Orion release readiness",
          html: guideSubagentHtml,
        }),
        "gen_ai.tool.call.result": JSON.stringify({
          title: "Orion release readiness",
          page: "orion-release-readiness.html",
          bytes: guideSubagentHtml.length,
        }),
      }
    ),
  ].map((entry) => ({ ...entry, trace_id: guideSubagentTraceId })),
  semantics: {
    ...guideTrace.semantics,
    rootObservationId: "a0a0a0a0a0a0a0a1",
    input: "Prepare Orion's release readiness report.",
    output: guideSubagentMarkdown,
  },
}
const guideUnknownUsageTrace = {
  meta: { complete: true, expectedSpanCount: 2 },
  traceId: guideUnknownUsageTraceId,
  spans: [
    span(
      "b0b0b0b0b0b0b0b0",
      undefined,
      "Replay a forecast through the legacy gateway",
      0,
      900,
      {
        "gen_ai.operation.name": "invoke_agent",
      }
    ),
    span(
      guideUnknownUsageSpanId,
      "b0b0b0b0b0b0b0b0",
      "Legacy gateway completion",
      100,
      700,
      {
        "langfuse.observation.type": "generation",
        "gen_ai.operation.name": "chat",
        "gen_ai.request.model": "gpt-4o-mini",
        "aivision.demo.usage_reported": false,
        "gen_ai.input.messages":
          '[{"role":"user","content":"Replay Orion forecast through legacy gateway."}]',
        "gen_ai.output.messages":
          '[{"role":"assistant","content":"Reserve 300 GiB for Orion."}]',
      }
    ),
  ].map((entry) => ({ ...entry, trace_id: guideUnknownUsageTraceId })),
  semantics: {
    ...guideTrace.semantics,
    rootObservationId: "b0b0b0b0b0b0b0b0",
    input: "Replay Orion forecast through legacy gateway.",
    output: "Reserve 300 GiB for Orion.",
  },
}
const guidePreviousTrace = {
  ...guideComparisonTrace,
  traceId: guidePreviousTraceId,
  spans: guideComparisonTrace.spans.map((entry, index) => ({
    ...entry,
    trace_id: guidePreviousTraceId,
    span_id: `e${index + 1}`.repeat(8),
    parent_span_id: index === 0 ? undefined : "e1".repeat(8),
  })),
  semantics: {
    ...guideComparisonTrace.semantics,
    rootObservationId: "e1".repeat(8),
  },
}
const guideMemoryTrace = {
  ...guideTrace,
  traceId: guideMemoryTraceId,
  spans: [
    span("7777777777777777", undefined, "Continue a support handoff", 0, 640, {
      "gen_ai.operation.name": "invoke_agent",
    }),
    span(guideMemorySpanId, "7777777777777777", "prepare_context", 45, 210, {
      "aivision.otlp.scope.name": "powercontext.server",
      "powercontext.operation.name": "prepare_context",
      "powercontext.operation.unit": "application",
      "powercontext.operation.outcome": "success",
      "powercontext.scope.id": "fixture-support-settings",
      "output.value": guideMemoryPolicy,
    }),
    span("9999999999999999", guideMemorySpanId, "memory.search", 50, 140, {
      "aivision.otlp.scope.name": "powercontext.server",
      "powercontext.operation.name": "memory.search",
      "powercontext.operation.unit": "stage",
      "powercontext.operation.outcome": "success",
      "powercontext.memory.search.mode": "hybrid",
      "powercontext.memory.search.result_count": 1,
    }),
  ].map((entry) => ({ ...entry, trace_id: guideMemoryTraceId })),
  semantics: {
    ...guideTrace.semantics,
    rootObservationId: "7777777777777777",
    input: "Use the saved settings for a support handoff.",
    output: guideMemoryPolicy,
  },
}
const guideDemoSession = {
  session_id: guideDemoSessionId,
  name: "客户支持示例",
  trace_count: 3,
  created_at: now,
  last_activity: now,
  scenes: ["Demo"],
}
const guideDemoTurnIds = [
  guideTraceId,
  guideComparisonTraceId,
  guideThirdTraceId,
]
const controlTraceId = "91111111111111111111111111111111"
const traceRow = {
  trace_id: guideTraceId,
  name: "EZsell · 客户资料整理",
  start_time_unix_nano: now,
  end_time_unix_nano: new Date(Date.parse(now) + 4800).toISOString(),
  span_count: 3,
  status_code: 2,
  environment: "local-preview",
  input_tokens: 1200,
  output_tokens: 320,
  total_tokens: 1520,
  usage: { input: 1200, output: 320, total: 1520, observationCount: 1 },
  coverage: { billableCalls: 1, knownUsageCalls: 1, knownTokens: 1520 },
  ioPreview: {
    version: "native-trace-preview-v2",
    complete: true,
    rootObservationId: "1111111111111111",
    inputTruncated: false,
    outputTruncated: false,
    input: "帮我查一下客户的技术需求",
    output: "检索超时，请重试。",
    inputSource: null,
    outputSource: null,
  },
}
const record = {
  uuid: "record-a",
  task_uuid: "task-a",
  job_uuid: "job-a",
  diagnoser_uuid: "rule-a",
  diagnoser_version: "1",
  target_type: "trace",
  target_id: guideTraceId,
  owner_id: "reviewer",
  exp_ver_id: "",
  verdict: "bad",
  summary: "本地交互预览：规则检查结果为测试响应，未执行真实评估。",
  metrics: [],
  execution: { status: "succeeded", error: null, duration_ms: 12 },
  trace_snapshot: {},
  review_status: "pending",
  feedback: null,
  reviewed_by: null,
  reviewed_at: null,
  diagnosed_at: now,
  target_created_at: now,
}
type FixtureResult = {
  status: number
  body: unknown
  networkError?: "connectionreset"
  contentType?: string
}

export function guideFixture(
  path: string,
  method: string,
  body: Record<string, unknown> | null,
  state: FixtureState,
  query = new URLSearchParams()
): FixtureResult {
  const ok = (data: unknown) => ({
    status: 200,
    body: { code: 0, message: "success", data },
  })
  const viewer = {
    user_uuid: "reviewer",
    name: "本地预览",
    email: "preview@example.invalid",
  }
  if (path === "/api/v1/version" && method === "GET")
    return ok(localVersionObservation)
  if (path === "/api/v1/auth/me") return ok(viewer)
  if (path === "/api/v1/user/me") {
    if (method === "PATCH") {
      ;(state.guideUpdates ??= []).push(body)
      if (
        body?.product_guide_pending !== false ||
        Object.keys(body).length !== 1
      )
        return {
          status: 400,
          body: { code: 4001, message: "Invalid guide update" },
        }
      if (state.guideUpdateError)
        return {
          status: 503,
          body: { code: 5001, message: "Fixture guide update failed" },
        }
      state.guidePending = false
      return ok({ product_guide_pending: false })
    }
    return ok({ ...viewer, product_guide_pending: state.guidePending })
  }
  if (path === "/api/v1/platform/notify") return ok({})
  if (path === "/api/v1/spaces")
    return ok({
      items: [
        {
          space_id: guideSpace,
          name: "本地预览（测试数据）",
          type: 2,
          scope: 1,
          description: null,
          creator_name: "Preview",
          owner_uuid: "reviewer",
          is_owner: true,
          can_manage_admins: true,
          can_transfer_ownership: true,
          member_count: 1,
          agent_count: 1,
          status: 1,
          gmt_create: now,
          role: 1,
          permissions: state.denied
            ? []
            : [
                "agent.manage",
                "agent.ingest_token.mint",
                "diagnosis.execute",
                "diagnosis.job.manage",
                "diagnosis.read",
                "telemetry.trace.read",
                "telemetry.trace.read_sensitive",
                ...(state.avaModelConnection ? ["model_connection.read"] : []),
                "model_pricing.read",
              ],
          collaboration_enabled: true,
        },
      ],
    })
  if (path === `/api/v2/spaces/${guideSpace}/agents`) {
    state.agentRemovalStatusReads = (state.agentRemovalStatusReads ?? 0) + 1
    const statusRead = state.agentRemovalStatusReads
    if (
      state.agentRemovalStatusFailure ||
      (state.agentRemovalStatusFailureAfterRead && statusRead > 1)
    )
      return {
        status: 503,
        body: { code: 5001, message: "Fixture Agent status unavailable" },
      }
    const inventoryRemoved =
      statusRead > 1 && state.agentRemovalStatusAfterRead
        ? state.agentRemovalStatusAfterRead === "removed"
        : state.agentRemoved
    return ok({
      agents:
        state.noAgent || inventoryRemoved
          ? []
          : [
              {
                uuid: guideAgent,
                agent_product: "langfuse",
                agent_name: "Langfuse",
                name: "EZsell（测试响应）",
                runtime_type: "agent-framework",
                category: "framework",
                metadata: {
                  framework: state.savedFramework,
                  ...(state.demoWrites?.length
                    ? { onboarding_demo: { sample_digest: "test-demo" } }
                    : {}),
                },
                status: 1,
              },
              ...(state.serviceIdentity
                ? [
                    {
                      uuid: "44444444-4444-4444-8444-444444444444",
                      agent_product: "PowerContext",
                      agent_name: "PowerContext",
                      name: "Shared service",
                      status: 1,
                    },
                  ]
                : []),
              ...(state.secondApp || state.secondAgentName
                ? [
                    {
                      uuid: "22222222-2222-4222-8222-222222222222",
                      agent_product: "langfuse",
                      agent_name: "Langfuse",
                      name: state.secondAgentName ?? state.secondApp,
                      runtime_type: "agent-framework",
                      category: "framework",
                      metadata: { framework: "langchain" },
                      status: state.secondAgentName ? 1 : 2,
                    },
                  ]
                : []),
            ],
      disabled_agents: inventoryRemoved
        ? [{ uuid: guideAgent, agent_product: "langfuse" }]
        : [],
      agent_types: [
        ...(state.serviceIdentity
          ? [
              {
                agent_product: "PowerContext",
                agent_name: "PowerContext",
                capabilities: { service_identity: true },
              },
            ]
          : []),
        {
          agent_product: "langfuse",
          agent_name: "Langfuse",
          runtime_type: "agent-framework",
          category: "framework",
          description: "",
          icon: null,
          capabilities: null,
          setup_mode: "OTHER",
          config_guide: {
            frameworks: [
              {
                id: "langchain",
                label: "LangChain",
                language: "python",
                requiresModel: true,
                pipInstall: "pip install langfuse langchain-openai",
                pipExample:
                  "# Local UI fixture: follow your real Agent configuration.\nprint('Local interaction preview only')",
                envShell: [
                  'export LANGFUSE_BASE_URL="${host}"',
                  'export LANGFUSE_PUBLIC_KEY="${publicKey}"',
                  'export LANGFUSE_SECRET_KEY="${secretKey}"',
                ],
                envDotenv: [
                  "LANGFUSE_BASE_URL=${host}",
                  "LANGFUSE_PUBLIC_KEY=${publicKey}",
                  "LANGFUSE_SECRET_KEY=${secretKey}",
                ],
              },
            ],
          },
        },
      ],
    })
  }
  if (path.endsWith("/settings"))
    return ok({
      permissions: state.denied
        ? []
        : [
            "agent.manage",
            "agent.ingest_token.mint",
            "diagnosis.execute",
            "diagnosis.job.manage",
            "diagnosis.read",
            "telemetry.trace.read",
            "telemetry.trace.read_sensitive",
            "model_pricing.read",
          ],
    })
  if (
    path === `/api/v1/spaces/${guideSpace}/onboarding/demo` &&
    method === "POST"
  ) {
    ;(state.demoPostAttempts ??= []).push(body)
    if (state.demoPostBusy && state.demoPostAttempts.length === 1)
      return {
        status: 429,
        body: { code: 3037, message: "Trace query is busy; retry shortly" },
      }
    if (state.demoPostUnavailable)
      return {
        status: 503,
        body: { code: 5001, message: "Fixture sample is unavailable" },
      }
    ;(state.demoWrites ??= []).push(body)
    state.noAgent = false
    state.empty = false
    const spanCount = state.avaTimeoutTrace ? guideTimeoutTrace.spans.length : 3
    const comparisonCount = state.avaTimeoutTrace
      ? guideTimeoutComparisonTrace.spans.length
      : 3
    return ok({
      agent_uuid: guideAgent,
      agent_product: "langfuse",
      trace_id: guideTraceId,
      span_count: spanCount,
      comparison_trace_id: state.invalidComparisonReceipt
        ? guideTraceId
        : guideComparisonTraceId,
      comparison_span_count: comparisonCount,
      diagnoser_uuid: "rule-a",
      scenarios: {
        session: {
          session_id: guideDemoSessionId,
          trace_id: guideThirdTraceId,
          span_count: 3,
          turns: [
            { trace_id: guideTraceId, span_count: spanCount },
            { trace_id: guideComparisonTraceId, span_count: comparisonCount },
            { trace_id: guideThirdTraceId, span_count: 3 },
          ],
        },
        mcp: {
          trace_id: guideTraceId,
          span_count: spanCount,
          span_id: state.avaTimeoutTrace
            ? guideFailedRetrieveId
            : "3333333333333333",
        },
        skill: {
          trace_id: guideSkillTraceId,
          span_count: guideSkillTrace.meta.expectedSpanCount,
          span_id: guideSkillSpanId,
        },
        decision: {
          trace_id: guideThirdTraceId,
          span_count: 3,
          span_id: "2222222222222222",
        },
        memory: {
          trace_id: guideMemoryTraceId,
          span_count: guideMemoryTrace.meta.expectedSpanCount,
          span_id: guideMemorySpanId,
        },
        subagent: {
          trace_id: guideSubagentTraceId,
          span_count: guideSubagentTrace.meta.expectedSpanCount,
          span_id: guideSubagentSpanId,
        },
        unknown_usage: {
          trace_id: guideUnknownUsageTraceId,
          span_count: guideUnknownUsageTrace.meta.expectedSpanCount,
          span_id: guideUnknownUsageSpanId,
        },
      },
      cost_comparison: {
        scene: guideCostScene,
        previous_trace_id: guidePreviousTraceId,
        previous_span_count: guidePreviousTrace.meta.expectedSpanCount,
      },
    })
  }
  if (path.endsWith("/onboarding-credential") && method === "POST") {
    state.keyWrites = (state.keyWrites ?? 0) + 1
    return ok({ key: "local-ui-fixture-not-a-real-secret" })
  }
  if (path.endsWith("/space-keys")) {
    if (method === "POST") {
      state.keyWrites = (state.keyWrites ?? 0) + 1
      return ok({
        id: 1,
        key: "local-ui-fixture-not-a-real-secret",
        key_prefix: "test-only",
        name: "Local UI fixture",
      })
    }
    return ok({
      items: [
        {
          id: 1,
          key_prefix: "test-only",
          name: "Local UI fixture",
          enabled: true,
        },
      ],
    })
  }
  if (path.endsWith("/agents/create") && method === "POST") {
    state.creates = (state.creates ?? 0) + 1
    const first = state.noAgent
    state.noAgent = false
    if (!first) state.secondApp = String(body?.name ?? "New application")
    return ok({
      agent_uuid: first ? guideAgent : "22222222-2222-4222-8222-222222222222",
    })
  }
  if (path.endsWith("/mark-connected") && method === "POST") {
    state.markWrites = (state.markWrites ?? 0) + 1
    if (path.endsWith(`/agents/${guideAgent}/mark-connected`)) {
      const framework = (body?.metadata as { framework?: unknown })?.framework
      if (framework === null || typeof framework === "string")
        state.savedFramework = framework
    }
    return ok({})
  }
  if (
    path === `/api/v1/spaces/${guideSpace}/agents/${guideAgent}/disable` &&
    method === "POST"
  ) {
    state.agentRemovalAttempts = (state.agentRemovalAttempts ?? 0) + 1
    if (state.agentRemovalTeamSpaceRestricted)
      return {
        status: 400,
        body: {
          code: 1010,
          message: "团队空间仅支持移除市场接入的 Agent",
        },
      }
    if (state.agentRemovalAttempts <= (state.agentRemovalLostResponses ?? 0)) {
      state.agentRemoved = true
      return {
        status: 0,
        body: null,
        networkError: "connectionreset",
      }
    }
    if (
      state.agentRemovalAttempts - (state.agentRemovalLostResponses ?? 0) <=
      (state.agentRemovalFailures ?? 0)
    ) {
      if (state.agentRemovalFailureHtml)
        return {
          status: state.agentRemovalFailureStatus ?? 502,
          body: "<!doctype html><html><body>502 Bad Gateway</body></html>",
          contentType: "text/html",
        }
      return {
        status: state.agentRemovalFailureStatus ?? 503,
        body: { code: 5001, message: "Fixture Agent removal failed" },
      }
    }
    if (state.agentRemoved)
      return {
        status: 400,
        body: { code: 1011, message: "Agent 已处于移除状态" },
      }
    state.agentRemoved = true
    return ok({})
  }
  if (path.endsWith("/datasource-config"))
    return ok({
      traceSources: ["signoz"],
      defaultSource: "signoz",
      eventSources: ["signoz"],
      defaultEventSource: "signoz",
    })
  if (path.endsWith("/labs/mcp/configs")) {
    if (method === "PUT") {
      const configs = body?.configs as McpServerConfig[]
      ;(state.mcpConfigWrites ??= []).push(configs)
      if (state.mcpSaveError)
        return {
          status: 503,
          body: { code: 5001, message: "Fixture save failed" },
        }
      state.mcpConfigs = configs.map((config) => ({
        ...config,
        importedAt: now,
      }))
      return ok(state.mcpConfigs)
    }
    if (method === "GET") {
      if (state.mcpConfigError)
        return {
          status: 503,
          body: { code: 5001, message: "Fixture configs unavailable" },
        }
      if (state.mcpConfigWrites?.length)
        state.mcpConfigReadbacks = (state.mcpConfigReadbacks ?? 0) + 1
      return ok(state.mcpReadbackMissing ? [] : (state.mcpConfigs ?? []))
    }
  }
  if (path.endsWith("/labs/mcp/configs/fetch/tools") && method === "GET")
    return ok({ tools: [], syncedAt: null })
  if (path.endsWith("/labs/skill/configs") && method === "GET") return ok([])
  if (path.endsWith("/labs/skill/observations") && method === "GET") {
    if (query.has("history_skill"))
      return ok({
        calls: [],
        page: 1,
        limit: 20,
        total: 0,
        unfilteredTotal: 0,
        totalPages: 0,
        complete: true,
        spanCount: 0,
        from: now,
        to: now,
        agentProduct: query.get("agent_product") ?? "langfuse",
      })
    return ok({
      overview: {
        skillCount: 0,
        calls: 0,
        errorRate: null,
        p95Ms: null,
        scanned: 0,
        availableTraces: 0,
        truncated: false,
      },
      skills: [],
    })
  }
  if (path.endsWith("/labs/mcp/observations") && method === "GET")
    return ok({
      overview: {
        serverCount: 0,
        calledToolCount: 0,
        calls: 0,
        errorRate: null,
        p95Ms: null,
        scanned: 0,
        availableTraces: 0,
        truncated: false,
      },
      servers: [],
    })
  if (path.endsWith("/labs/mcp/registry/search") && method === "GET") {
    const source = query.get("source") ?? ""
    const keyword = query.get("q") ?? ""
    ;(state.registrySearches ??= []).push({ source, query: keyword })
    return ok({
      servers:
        source === "official" && keyword === "fetch"
          ? [
              {
                id: "fixture/fetch",
                name: "Fetch (UI fixture)",
                description:
                  "Synthetic registry entry for testing config association.",
                url: "https://example.invalid/fixture/fetch",
                source,
              },
            ]
          : [],
      nextCursor: null,
    })
  }
  if (path.endsWith("/labs/mcp/registry/detail") && method === "GET") {
    const id = query.get("id") ?? ""
    ;(state.registryDetails ??= []).push(id)
    if (id === "fixture/fetch" && query.get("source") === "official")
      return ok({
        id,
        name: "Fetch (UI fixture)",
        description: "Synthetic registry entry for testing config association.",
        url: "https://example.invalid/fixture/fetch",
        source: "official",
        options: [
          {
            id: "stdio",
            label: "Local stdio fixture",
            config: { command: "uvx", args: ["mcp-server-fetch"] },
            fields: [],
          },
        ],
      })
  }
  if (path.endsWith("/query-config")) return ok({ queries: {} })
  if (method === "POST" && path.endsWith("/trace-assistant/project/traces"))
    return ok({ trace_id: body?.trace_id ?? "" })
  if (path.endsWith("/model-pricing/exchange-rates"))
    return ok({
      baseCurrency: "USD",
      supportedCurrencies: ["USD", "CNY", "JPY"],
      rates: { USD: "1" },
      snapshotId: null,
      rateDate: null,
      fetchedAt: null,
      sourceName: "ECB",
      sourceUrl: "https://example.invalid/",
      status: "empty",
      lastError: null,
      scope: "global",
      canManage: false,
    })
  if (path.endsWith("/model-pricing/inventory")) {
    const from = Number(query.get("from") ?? "0") || Date.now() - 86_400_000
    const to = Number(query.get("to") ?? "0") || Date.now()
    const agentProduct = query.get("agent_product") ?? "LangChain"
    const agentUuid = query.get("agent_uuid") ?? demoAgentId
    const emptyCoverage = {
      billableCalls: 0,
      knownCostCalls: 0,
      reportedCalls: 0,
      manualCalls: 0,
      aliasCalls: 0,
      catalogCalls: 0,
      referenceCalls: 0,
      unknownCalls: 0,
      knownSubtotal: null,
      referenceSubtotal: null,
      currency: "USD",
      unknownReasons: {},
      additive: true,
    }
    return ok({
      from,
      to,
      complete: true,
      provider: "signoz",
      models: [],
      costCoverage: emptyCoverage,
      scope: { agentProduct, agentUuid },
      warnings: [],
    })
  }
  if (path.endsWith("/traces/metrics")) {
    ;(state.metricsQueries ??= []).push(Object.fromEntries(query.entries()))
    if (state.metricsError)
      return {
        status: 503,
        body: { code: 503, message: "Fixture metrics unavailable" },
      }
    const rawFilters = query.get("filters")
    let hasDemoScene = false
    if (rawFilters) {
      try {
        const parsed = JSON.parse(rawFilters)
        hasDemoScene =
          Array.isArray(parsed) &&
          parsed.some(
            (item) =>
              item?.field === "resource.attributes.ant.agent.scene" &&
              item?.value === guideCostScene
          )
      } catch {
        hasDemoScene = false
      }
    }
    if (hasDemoScene && query.get("include_cost") === "true") {
      const fromMs = Number(query.get("from"))
      const toMs = Number(query.get("to"))
      const isPrevious =
        Number.isFinite(toMs) && toMs <= Date.now() - 12 * 3_600_000
      const buildCoverage = (calls: number, subtotal: string) => ({
        billableCalls: calls,
        knownCostCalls: calls,
        reportedCalls: calls,
        manualCalls: 0,
        aliasCalls: 0,
        catalogCalls: 0,
        referenceCalls: 0,
        subscriptionCalls: 0,
        listPriceEquivalentCalls: 0,
        unknownCalls: 0,
        knownSubtotal: subtotal,
        referenceSubtotal: null,
        listPriceEquivalentSubtotal: null,
        currency: "USD",
        unknownReasons: {},
        additive: true,
      })
      const buildUsage = (calls: number, total: string, tokens: number) => ({
        input: Math.round(tokens * 0.7),
        output: Math.round(tokens * 0.3),
        total: tokens,
        inputIncludesCache: true,
        cacheReadInput: null,
        cacheWriteInput: null,
        unknownReason: null,
        costCoverage: buildCoverage(calls, total),
        cost: {
          total,
          currency: "USD",
          source: "aggregate_unique_calls",
          reason: null,
        },
      })
      const rows = isPrevious
        ? [
            { model: "gpt-4.1", calls: 11, total: "0.00552800", tokens: 1200 },
            {
              model: "gpt-4o-mini",
              calls: 8,
              total: "0.00049290",
              tokens: 900,
            },
            {
              model: "gpt-4.1-mini",
              calls: 1,
              total: "0.00007120",
              tokens: 60,
            },
            {
              model: "text-embedding-3-small",
              calls: 5,
              total: "0.00002504",
              tokens: 313,
            },
          ]
        : [
            {
              model: "gpt-4o-mini",
              calls: 49,
              total: "0.00345930",
              tokens: 6200,
            },
            {
              model: "gpt-4.1-mini",
              calls: 14,
              total: "0.00232800",
              tokens: 1850,
            },
            {
              model: "text-embedding-3-small",
              calls: 14,
              total: "0.00007432",
              tokens: 929,
            },
          ]
      const totalCalls = isPrevious ? 25 : 77
      const totalCost = isPrevious ? "0.00611714" : "0.00586162"
      const totalTokens = rows.reduce((sum, row) => sum + row.tokens, 0)
      const totalUsage = buildUsage(totalCalls, totalCost, totalTokens)
      return ok({
        traceCount: isPrevious ? 7 : 23,
        spanCount: isPrevious ? 72 : 247,
        generationCount: totalCalls,
        toolCount: isPrevious ? 8 : 30,
        errorCount: isPrevious ? 1 : 3,
        errorRate: isPrevious ? 1 / 7 : 3 / 23,
        latencyMs: { count: isPrevious ? 7 : 23, mean: 920, p95: 1850 },
        coverage: {
          billableCalls: totalCalls,
          knownUsageCalls: totalCalls,
          knownTokens: totalTokens,
          knownCostCalls: totalCalls,
        },
        costCoverage: totalUsage.costCoverage,
        usage: totalUsage,
        groups: rows.map((row) => ({
          dimension: "model",
          value: row.model,
          callCount: row.calls,
          usage: buildUsage(row.calls, row.total, row.tokens),
        })),
        timeseries: [
          {
            timestamp: new Date(
              Number.isFinite(fromMs) ? fromMs : Date.parse(now)
            ).toISOString(),
            callCount: totalCalls,
            usage: totalUsage,
          },
        ],
        meta: {
          complete: true,
          timeBoundary: "fromInclusiveToExclusive",
          from: fromMs,
          to: toMs,
          agent_product: "langfuse",
          agent_uuid: guideAgent,
          filters: rawFilters,
          totalItems: isPrevious ? 7 : 23,
        },
      })
    }
    return ok({
      traceCount: state.empty ? 0 : 1,
      spanCount: state.empty ? 0 : 3,
      generationCount: state.empty ? 0 : 1,
      toolCount: state.empty ? 0 : 1,
      errorCount: state.empty ? 0 : 1,
      errorRate: state.empty ? null : 1,
      usage: state.empty
        ? { input: 0, output: 0, total: 0 }
        : { input: 1200, output: 320, total: 1520 },
      coverage: state.empty
        ? { billableCalls: 0, knownUsageCalls: 0, knownTokens: 0 }
        : { billableCalls: 1, knownUsageCalls: 1, knownTokens: 1520 },
      latencyMs: state.empty
        ? { mean: null, p95: null }
        : { mean: 4800, p95: 4800 },
      timeseries:
        state.empty || state.dashboardSectionsEmpty
          ? []
          : [
              {
                timestamp: "2026-11-11T00:00:00.000Z",
                usage: { input: 0, output: 0, total: 0 },
                callCount: 0,
              },
              {
                timestamp: now,
                usage: { input: 1200, output: 320, total: 1520 },
                callCount: 1,
              },
            ],
      groups: [],
      meta: { complete: true },
    })
  }
  if (path.includes("/agent-products/") && path.endsWith("/query")) {
    if (state.dashboardSectionsError)
      return {
        status: 503,
        body: { code: 503, message: "Fixture section unavailable" },
      }
    return ok({
      queryKey: body?.queryKey,
      columns: [],
      rows:
        !state.empty &&
        !state.dashboardSectionsEmpty &&
        body?.queryKey === "framework.overview.event_stream"
          ? [
              {
                time: now,
                trace_id: guideTraceId,
                span_id: "2222222222222222",
                name: "ChatOpenAI",
                kind: "llm",
                cost_ms: 1200,
                status_code: "OK",
                model: "example-model",
                input_tokens: 1200,
                output_tokens: 320,
              },
              {
                time: now,
                trace_id: guideTraceId,
                span_id: "3333333333333333",
                name: "knowledge_search",
                kind: "tool",
                cost_ms: 3500,
                status_code: "ERROR",
              },
            ]
          : [],
      meta: { encrypted: false, query_time_ms: 1 },
    })
  }
  if (path.endsWith("/traces/list")) {
    ;(state.traceListQueries ??= []).push({
      agentUuid:
        typeof body?.agent_uuid === "string"
          ? body.agent_uuid
          : query.get("agent_uuid"),
      filters: body?.filters ?? [],
    })
    if (state.error)
      return {
        status: 504,
        body: { code: 4012, message: "Fixture query timed out" },
      }
    const targetAgent =
      typeof body?.agent_uuid === "string"
        ? body.agent_uuid
        : query.get("agent_uuid")
    if (
      state.secondAgentName &&
      targetAgent === "22222222-2222-4222-8222-222222222222"
    ) {
      const hasDemoSceneFilter =
        Array.isArray(body?.filters) &&
        body.filters.some(
          (filter) =>
            filter?.field === "resource.attributes.ant.agent.scene" &&
            filter?.value === guideCostScene
        )
      const controlRows = hasDemoSceneFilter
        ? []
        : [
            {
              ...traceRow,
              trace_id: controlTraceId,
              name: "Control trace 601",
            },
          ]
      return ok({
        data: controlRows,
        meta: {
          page: 1,
          limit: 20,
          totalItems: controlRows.length,
          totalPages: controlRows.length ? 1 : 0,
        },
      })
    }
    const sessionTurns =
      state.demoWrites?.length &&
      Array.isArray(body?.filters) &&
      body.filters.some(
        (filter) => filter.field === "trace_id" && filter.op === "in"
      )
    const rows = state.empty
      ? []
      : sessionTurns
        ? guideDemoTurnIds.map((trace_id) => ({ ...traceRow, trace_id }))
        : state.avaTimeoutTrace && state.demoWrites?.length
          ? [guideTimeoutTrace, guideTimeoutComparisonTrace].map((trace) => ({
              ...traceRow,
              trace_id: trace.traceId,
              name: trace.spans[0].name,
              span_count: trace.spans.length,
              status_code:
                trace === guideTimeoutTrace || state.avaComparisonFailure
                  ? 2
                  : 1,
              ioPreview: { ...traceRow.ioPreview, ...trace.semantics },
            }))
          : [traceRow]
    return ok({
      data: rows,
      meta: {
        page: 1,
        limit: 20,
        totalItems: rows.length,
        totalPages: rows.length ? 1 : 0,
      },
    })
  }
  if (path.endsWith("/traces/facets"))
    return ok({
      data: { environments: ["local-preview"], tags: [], users: [] },
      meta: { complete: true, environmentFacetsComplete: true },
    })
  if (path.endsWith("/traces/io"))
    return ok({
      data: guideDemoTurnIds
        .filter(
          (id) => Array.isArray(body?.traceIds) && body.traceIds.includes(id)
        )
        .map((id) => ({
          id,
          input: guideTrace.semantics.input,
          output: guideTrace.semantics.output,
        })),
    })
  if (state.secondAgentName && path.endsWith(`/trace/${controlTraceId}/detail`))
    return ok({
      ...guideTrace,
      traceId: controlTraceId,
      spans: guideTrace.spans.map((entry) => ({
        ...entry,
        trace_id: controlTraceId,
      })),
    })
  if (path.endsWith(`/trace/${guideTraceId}/detail`)) {
    if (state.demoWrites?.length) {
      state.demoTraceReads = (state.demoTraceReads ?? 0) + 1
      if (state.demoTraceReads === 1)
        return { status: 200, body: { code: 3019, message: "Trace not found" } }
      if (state.demoTraceReads === 2 && state.demoReadThrottled)
        return {
          status: 429,
          body: { code: 429, message: "Trace query is busy" },
        }
    }
    if (state.detailError)
      return {
        status: 503,
        body: { code: 503, message: "Fixture detail unavailable" },
      }
    const detail =
      timeoutDetail(path, state) ??
      (state.demoWrites?.length ? guideDemoTrace : guideTrace)
    if (state.avaSpanError) return ok({ ...detail, view: "outline" })
    return ok(
      state.partialTrace
        ? {
            ...detail,
            meta: {
              complete: false,
              expectedSpanCount: detail.spans.length + 1,
            },
          }
        : detail
    )
  }
  if (path.endsWith(`/trace/${guideComparisonTraceId}/detail`)) {
    state.comparisonTraceReads = (state.comparisonTraceReads ?? 0) + 1
    if (state.comparisonDetailError)
      return {
        status: 503,
        body: { code: 503, message: "Fixture comparison unavailable" },
      }
    const detail = timeoutDetail(path, state) ?? guideComparisonTrace
    return ok(
      state.comparisonPartial
        ? {
            ...detail,
            meta: { ...detail.meta, complete: false },
          }
        : detail
    )
  }
  if (path.endsWith(`/trace/${guideThirdTraceId}/detail`))
    return ok(guideThirdTrace)
  if (path.endsWith(`/trace/${guideSkillTraceId}/detail`))
    return ok(guideSkillTrace)
  if (path.endsWith(`/trace/${guideMemoryTraceId}/detail`))
    return ok(guideMemoryTrace)
  if (path.endsWith(`/trace/${guideSubagentTraceId}/detail`))
    return ok(guideSubagentTrace)
  if (path.endsWith(`/trace/${guideUnknownUsageTraceId}/detail`))
    return ok(guideUnknownUsageTrace)
  if (path.endsWith(`/trace/${guidePreviousTraceId}/detail`))
    return ok(guidePreviousTrace)
  if (path.includes("/span/") && path.endsWith("/detail")) {
    if (state.avaSpanError && path.includes(guideFailedRetrieveId))
      return {
        status: 503,
        body: { code: 503, message: "Fixture span unavailable" },
      }
    const detail = path.includes(guideMemoryTraceId)
      ? guideMemoryTrace
      : path.includes(guideSkillTraceId)
        ? guideSkillTrace
        : path.includes(guideSubagentTraceId)
          ? guideSubagentTrace
          : path.includes(guideUnknownUsageTraceId)
            ? guideUnknownUsageTrace
            : (timeoutDetail(path, state) ?? guideTrace)
    return ok({
      span: detail.spans.find((span) => path.includes(span.span_id)),
    })
  }
  if (path.endsWith(`/session/${guideDemoSessionId}/detail`))
    return ok({
      sessionId: guideDemoSessionId,
      traceCount: 3,
      traceIds: guideDemoTurnIds,
    })
  if (path.endsWith("/sessions/list"))
    return ok({
      data: state.demoWrites?.length ? [guideDemoSession] : [],
      meta: {
        page: 1,
        limit: 20,
        totalItems: state.demoWrites?.length ? 1 : 0,
        totalPages: state.demoWrites?.length ? 1 : 0,
      },
    })
  if (path.endsWith("/sessions/usage")) return ok({ data: [] })
  if (path.endsWith("/sessions/io")) return ok({ data: [] })
  if (path.endsWith("/diagnose/model-connections") && method === "GET")
    return ok({
      items: state.avaModelConnection
        ? [
            {
              uuid: "connection-a",
              space_uuid: guideSpace,
              name: "Trace review",
              endpoint: "https://example.invalid/v1",
              model_name: "review-model",
              api_key_configured: true,
              status: "available",
            },
          ]
        : [],
    })
  if (path.endsWith("/diagnose/datasets/dataset-a") && method === "GET")
    return ok({ uuid: "dataset-a", spec: {} })
  if (path.endsWith("/diagnose/datasets/dataset-b") && method === "GET")
    return ok({ uuid: "dataset-b", spec: {} })
  if (path.endsWith("/diagnose/jobs") && method === "GET") {
    const items = [
      {
        uuid: "job-a",
        name: "Quick diagnosis",
        status: "enabled",
        trigger_type: "manual",
        agent_uuid: guideAgent,
        space_uuid: guideSpace,
        diagnoser_uuids: ["rule-a"],
        spec: {},
      },
      ...(state.extraRuleOption
        ? [
            {
              uuid: "job-b",
              name: "Separate diagnosis",
              status: "enabled",
              trigger_type: "manual",
              agent_uuid: guideAgent,
              space_uuid: guideSpace,
              diagnoser_uuids: ["rule-b"],
              spec: {},
            },
          ]
        : []),
    ]
    return ok({ items, total: items.length })
  }
  if (path.endsWith("/diagnose/stats") && method === "GET") {
    if (state.diagnoseStatsStatus && state.diagnoseStatsStatus !== 200)
      return {
        status: state.diagnoseStatsStatus,
        body: { code: state.diagnoseStatsStatus, message: "Stats unavailable" },
      }
    const isSecondBatch =
      query.get("job_uuid") === "job-b" || query.get("task_uuid") === "task-b"
    const signalOnly = state.diagnoseStatsSignalOnly === true || isSecondBatch
    return ok({
      categories: [
        { id: "outcome", name: "outcome" },
        { id: "process", name: "process" },
        { id: "safety", name: "safety" },
        { id: "system", name: "system" },
      ],
      tasks: [
        {
          task_uuid: isSecondBatch ? "task-b" : "task-a",
          time: now,
          target_type: "trace",
          target_count: 1,
          schema_version: 3,
          score_policy_version: "lightweight-v1",
          source_complete: true,
          definition_source: "task_snapshot",
          global: {
            score: signalOnly ? null : 0,
            categories: [
              { id: "outcome", name: "outcome", score: null, diagnosers: [] },
              {
                id: "process",
                name: "process",
                score: signalOnly ? null : 0,
                diagnosers: isSecondBatch
                  ? []
                  : [
                      {
                        uuid: "rule-a",
                        key: "tool_success",
                        name: "工具执行结果",
                        builtin_key: "tool_success",
                        version: "3.0.0",
                        revision: "1.6.0",
                        digest: "tool-success-v3-digest",
                        weight: 1,
                        score: signalOnly ? null : 0,
                        score_role: signalOnly ? "signal" : "quality",
                        metrics: [
                          {
                            id: "tool_success_rate",
                            name: "tool_success_rate",
                            total: 1,
                            good: 0,
                            bad: 1,
                            failed: 0,
                            skipped: 0,
                            score: 0,
                          },
                        ],
                      },
                    ],
              },
              {
                id: "safety",
                name: "safety",
                score: null,
                diagnosers: isSecondBatch
                  ? [
                      {
                        uuid: "rule-b",
                        key: "risky_operation_notice",
                        name: "Risky Operation Notice",
                        builtin_key: "risky_operation_notice",
                        version: "3.0.0",
                        revision: "1.0.0",
                        digest: "risky-op-v3-digest",
                        weight: 1,
                        score: null,
                        score_role: "signal",
                        metrics: [
                          {
                            id: "risky_operation_rate",
                            name: "risky_operation_rate",
                            total: 1,
                            good: 0,
                            bad: 0,
                            failed: 0,
                            skipped: 1,
                            score: null,
                          },
                        ],
                      },
                    ]
                  : [],
              },
              { id: "system", name: "system", score: null, diagnosers: [] },
            ],
          },
        },
      ],
    })
  }
  if (path.endsWith("/diagnose/runs/options"))
    return ok({
      can_execute: !state.denied,
      denial_reason: state.denied ? "QUICK_PERMISSION_DENIED" : null,
      diagnosers: [
        ...(state.diagnoseModes ?? ["rule"]).map((mode) => ({
          uuid: `${mode}-a`,
          name: "Tool call success",
          description: "Built-in tool success rule",
          type: "builtin",
          mode,
          version: "1",
          category: "system",
          is_specialist: false,
          selectable: true,
          unavailable_reason: null,
          builtin_key: mode === "rule" ? "tool_success" : null,
          canonical_variant: null,
          executor: mode === "rule" ? "tool_success" : "llm",
        })),
        ...(state.extraRuleOption
          ? [
              {
                uuid: "rule-b",
                name: "Risky Operation Notice",
                description: "Built-in risky operation check",
                type: "builtin",
                mode: "rule",
                version: "1",
                category: "safety",
                is_specialist: false,
                selectable: true,
                unavailable_reason: null,
                builtin_key: "risky_operation_notice",
                canonical_variant: null,
                executor: "risky_operation_notice",
              },
            ]
          : []),
      ],
      limits: { max_traces: 10, max_diagnosers: 1 },
    })
  if (path.endsWith("/diagnose/runs") && method === "POST") {
    state.runs++
    state.requestId = String(body?.request_id)
    state.submittedDiagnoser = String(body?.diagnoser_uuid)
    const secondBatch =
      state.extraRuleOption &&
      (state.runs > 1 || state.submittedDiagnoser === "rule-b")
    return ok({
      state: "accepted",
      request_id: body?.request_id,
      dataset_uuid: secondBatch ? "dataset-b" : "dataset-a",
      job_uuid: secondBatch ? "job-b" : "job-a",
      task_uuid: secondBatch ? "task-b" : "task-a",
    })
  }
  if (
    path.endsWith("/diagnose/tasks/task-a") ||
    path.endsWith("/diagnose/tasks/task-b")
  ) {
    const isTaskB = path.endsWith("/diagnose/tasks/task-b")
    const diagnoserId = isTaskB
      ? (state.submittedDiagnoser ?? "rule-b")
      : (state.submittedDiagnoser ?? "rule-a")
    return ok({
      uuid: isTaskB ? "task-b" : "task-a",
      job_uuid: isTaskB ? "job-b" : "job-a",
      status: state.running ? "running" : "succeeded",
      quick_run: {
        request_id: state.requestId,
        agent_uuid: guideAgent,
        trace_ids: [guideTraceId],
        can_feedback: false,
        can_retest: false,
        retest_denial_reason: null,
        comparison: null,
      },
      worker: "fixture",
      scheduled_at: now,
      started_at: now,
      finished_at: state.running ? null : now,
      attempt: 1,
      msg: "",
      definition_source: "task_snapshot",
      diagnoser_definitions: {
        [diagnoserId]: {
          uuid: diagnoserId,
          key: isTaskB ? "risky_operation_notice" : "tool_success",
          name: isTaskB ? "Risky Operation Notice" : "工具执行结果",
          version: "3.0.0",
          revision: "1.6.0",
          digest: isTaskB ? "risky-op-v3-digest" : "tool-success-v3-digest",
          weight: 1,
          score_role: isTaskB ? "signal" : "quality",
          metrics: [
            { name: isTaskB ? "risky_operation_rate" : "tool_success_rate" },
          ],
        },
      },
      stats: {
        schema_version: 3,
        source_complete: true,
        source: { total: 1 },
        diagnosers: {
          [diagnoserId]: {
            [isTaskB ? "risky_operation_rate" : "tool_success_rate"]: {
              total: 1,
              good: isTaskB ? 1 : 0,
              bad: isTaskB ? 0 : 1,
              failed: 0,
            },
          },
        },
      },
      gmt_create: now,
      gmt_modified: now,
    })
  }
  if (path.endsWith("/diagnose/records")) {
    const isTaskB = query.get("task_uuid") === "task-b"
    const item = isTaskB
      ? {
          ...record,
          uuid: "record-b",
          job_uuid: "job-b",
          task_uuid: "task-b",
          diagnoser_uuid: state.submittedDiagnoser ?? "rule-b",
        }
      : record
    return ok({
      items: state.recordsMissing ? [] : [item],
      total: state.recordsMissing ? 0 : 1,
    })
  }
  if (
    path.endsWith("/diagnose/records/record-a") ||
    path.endsWith("/diagnose/records/record-b")
  ) {
    const isRecordB = path.endsWith("/diagnose/records/record-b")
    return ok({
      ...record,
      uuid: isRecordB ? "record-b" : record.uuid,
      job_uuid: isRecordB ? "job-b" : record.job_uuid,
      task_uuid: isRecordB ? "task-b" : record.task_uuid,
      diagnoser_uuid: isRecordB
        ? (state.submittedDiagnoser ?? "rule-b")
        : (state.submittedDiagnoser ?? record.diagnoser_uuid),
      metrics: state.demoWrites?.length
        ? [
            {
              name: "runtime",
              verdict: "bad",
              reason: "Search timed out",
              evidence: { bad_spans: [{ span_id: "3333333333333333" }] },
            },
          ]
        : [],
    })
  }
  if (path.endsWith("/agent-types")) return ok({ items: [] })
  // Fail closed: an unimplemented endpoint cannot accidentally reach a real host.
  state.unexpected.push(`${method} ${path}`)
  return {
    status: 501,
    body: { code: 501, message: "Local UI fixture not configured: " + path },
  }
}
