import assert from "node:assert/strict"
import { existsSync, readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import test, { type TestContext } from "node:test"
import { fileURLToPath } from "node:url"
import { act, createElement, type ComponentType, type ReactNode } from "react"
import { JSDOM } from "jsdom"
import ts from "typescript"

import type { V2SpaceAgentsResponse } from "../src/agents/lib/observabilityV2Api.ts"
import type { AgentType } from "../src/contexts/AgentContext.tsx"
import { importRefreshInterval } from "../src/features/telemetry-import/jobProgress.ts"
import {
  dateTimeInputStep,
  localDateTime,
  presetWindowRange,
  retainDateTimeInputStep,
} from "../src/features/telemetry-import/windowRange.ts"
import { deriveMappedSessionId } from "../src/features/telemetry-import/sessionMapping.ts"
import {
  nonSuccessDeliveryStates,
  type EligibleAgent,
  type ImportJobDetail,
  type ImportJobState,
  type ImportJobSummary,
  type ImportReadiness,
  type JobList,
  type VerifiedTraces,
} from "../src/features/telemetry-import/types.ts"

const require = createRequire(import.meta.url)
const sourceRoot = fileURLToPath(new URL("../src/", import.meta.url))
const base = "/api/v1/spaces/space-a/telemetry-imports"
const jobId = "job-a"
const start = "2026-12-10T00:00:00Z"
const finish = "2026-12-11T00:00:00Z"
const expiredAt = "2026-12-20T13:14:00Z"
const traceA = "a".repeat(32)
const traceB = "b".repeat(32)
const mappedSession =
  "imp1-c3c706daebb9e6d92634b0a17567b32c7706943ab44a513b9b5fa1bd3d036bac"
const namespace = {
  source_type: "langfuse",
  canonical_source_origin: "https://history.example",
  source_project_id: "project-a",
  target_agent_uuid: "agent-a",
}
const memory = {
  limit_bytes: 4096,
  used_bytes: 1024,
  available_bytes: 3072,
  pressure: false,
}
const seed = {
  uuid: jobId,
  space_uuid: "space-a",
  source_type: "langfuse",
  source_project_name: "History project",
  source_project_id: "project-a",
  target_agent_uuid: "agent-a",
  target_agent_product: "native",
  source_namespace: namespace,
  window_from: start,
  window_to: finish,
  gmt_create: finish,
  counters: { discovered: 17, verified: 10 },
  stages: [],
  delivery_breakdown: {},
  source_completeness_breakdown: {},
  rate_limit_rps: 2,
  gmt_modified: finish,
}

const verifiedRow = {
  mapped_trace_id: traceA,
  mapped_session_id: mappedSession,
  navigation_from_ms: Date.parse(start) - 1,
  navigation_to_ms: Date.parse(finish) + 1,
  expected_span_count: 3,
  source_completeness: "missing_parent",
  incomplete_source_warning: true,
  verified_at: finish,
}

const compactReport = {
  job_uuid: jobId,
  job_state: "closed",
  execution_outcome: "completed_with_errors",
  window: { from: start, to: finish },
  started_at: null,
  finished_at: finish,
  closed_at: finish,
  aivision_version: "0.8.0",
  mapping_version: 1,
  id_scheme: 1,
  counts: {
    discovered_traces: 2,
    fetched_traces: 2,
    verified: 1,
    non_success: 1,
    already_present: 0,
    accepted_unverified: 0,
  },
  delivery: { verified: 1, source_failed: 1 },
  source_completeness: { missing_parent: 1 },
  verified_totals: {
    traces: 1,
    spans: 3,
    known_usage: { input: 0, output: null, total: 0, reasoning: null },
    usage_coverage: {
      known_calls: 1,
      billable_calls: 2,
      complete: false,
      unknown_reason: "usage_missing",
    },
  },
  batch_audit: {
    batches_sent: 2,
    partial_acceptances: 1,
    rejected_spans: 1,
    timeouts: 0,
    retries: 1,
    backoff_events: 1,
    by_stage: {},
  },
  anomalies: {
    end_time_missing: 1,
    "trace_io_placement:earliest_observation": 2,
  },
  left_behind: {
    scores_left_behind: null,
    window_bounded: true,
    reason: "scores_count_unavailable",
  },
  non_success_source_trace_ids: {
    source_failed: {
      count: 2,
      source_trace_ids: [" raw:failed/trace "],
      truncated: true,
    },
  },
  non_success_id_cap: 1,
}

async function fixture({
  role = 1,
  personal = false,
  enabled = true,
  path = "/settings/telemetry-import",
  screen = "import",
  verified = true,
  state = "draft",
  saved = true,
  blocked = false,
  staleOnStart = false,
  traceStatus = "pending_verification",
  reportExpired = false,
  exportExpired = false,
  disabledTarget,
  activeAgentTypeId,
  activeAgentName,
  activeAgentCustomName,
  agentTypes = [],
  eligibleAgents,
  cutoverTimestamp,
}: {
  role?: number
  personal?: boolean
  enabled?: boolean
  path?: string
  screen?: "import" | "settings" | "onboarding" | "dashboard" | "notice"
  verified?: boolean
  state?: ImportJobState
  saved?: boolean
  blocked?: boolean
  staleOnStart?: boolean
  traceStatus?: VerifiedTraces["status"] | "expired" | "bounds_unavailable"
  reportExpired?: boolean
  exportExpired?: boolean
  disabledTarget?: NonNullable<V2SpaceAgentsResponse["disabled_agents"]>[number]
  activeAgentTypeId?: number | null
  activeAgentName?: string
  activeAgentCustomName?: string | null
  agentTypes?: AgentType[]
  eligibleAgents?: EligibleAgent[]
  cutoverTimestamp?: string
} = {}) {
  const dom = new JSDOM("<div id='root'></div>", {
    url: `https://vision.example${path}`,
    pretendToBeVisual: true,
  })
  const originals = new Map<string, PropertyDescriptor | undefined>()
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    location: dom.window.location,
    localStorage: dom.window.localStorage,
    HTMLElement: dom.window.HTMLElement,
    HTMLInputElement: dom.window.HTMLInputElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    NodeFilter: dom.window.NodeFilter,
    DocumentFragment: dom.window.DocumentFragment,
    CustomEvent: dom.window.CustomEvent,
    Event: dom.window.Event,
    MutationObserver: dom.window.MutationObserver,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
    cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
    IS_REACT_ACT_ENVIRONMENT: true,
  }
  const setGlobal = (name: string, value: unknown) => {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, {
      value,
      configurable: true,
      writable: true,
    })
  }
  for (const [name, value] of Object.entries(globals)) setGlobal(name, value)
  document.cookie = "csrftoken=test"
  dom.window.HTMLElement.prototype.scrollIntoView = () => {}

  const requests: {
    url: string
    method: string
    body: Record<string, unknown> | undefined
  }[] = []
  const observed = {
    jobId,
    state,
    enabled,
    blocked,
    staleOnStart,
    traceStatus,
    targetDisabled: !!disabledTarget,
    agentReads: 0,
    agentReadFails: false,
    savedSourceId: saved ? 42 : (null as number | null),
    detail: {} as Partial<ImportJobDetail>,
    detailFailure: undefined as "network" | number | undefined,
    detailRetryAfter: undefined as string | undefined,
    listSnapshot: undefined as ImportJobSummary | undefined,
    sessionMatch: false,
    sessionFilter: mappedSession,
    failCancelIds: new Set<string>(),
    createdJobs: new Map<string, ReturnType<typeof job>>(),
    checkGate: null as Promise<void> | null,
    checkResponseGate: null as Promise<void> | null,
    actionGate: null as Promise<void> | null,
    detailResponseGate: null as Promise<void> | null,
    lastHeldDetailSignal: undefined as AbortSignal | undefined,
    listResponseGate: null as Promise<void> | null,
    lastHeldListSignal: undefined as AbortSignal | undefined,
  }
  const space = {
    id: "space-a",
    name: "Fixture Space",
    role,
    type: personal ? 1 : 2,
    permissions: role === 1 ? ["telemetry_history_import.manage"] : [],
  }
  const agent = {
    uuid: "agent-a",
    name: "Native Agent",
    agent_product: "native",
    status: 1,
  }
  const agents = disabledTarget ? [] : [agent]
  let preflight: Record<string, unknown> =
    state === "ready"
      ? {
          passed: true,
          checked_at: finish,
          blocking_errors: [],
          warnings: [],
          estimate: null,
        }
      : {}
  const job = () => ({
    ...seed,
    uuid: observed.jobId,
    state: observed.state,
    preflight_result: preflight,
    counters: { discovered: 17, write_backoffs: 1, readback_backoffs: 2 },
    delivery_breakdown:
      observed.state === "completed_with_errors"
        ? { source_failed: 2 }
        : { discovered: 1, pending_dispatch: 2, accepted_unverified: 1 },
    source_completeness_breakdown: { missing_parent: 1 },
    finished_at: null,
    closed_at: null,
    last_error_code: "",
    ...observed.detail,
  })
  const activeImportStates = new Set<ImportJobState>([
    "queued",
    "running",
    "pausing",
    "cancelling",
    "paused",
  ])
  const hasOtherActiveJob = (targetId: string) =>
    [...observed.createdJobs.values()].some(
      (item) => item.uuid !== targetId && activeImportStates.has(item.state)
    )
  const ok = (data: unknown) => Response.json({ code: 0, data })
  const expired = () =>
    Response.json(
      {
        code: 410,
        error_code: "telemetry_import_journal_expired",
        message:
          "Telemetry import trace journal expired 30 days after job close",
        data: { job_uuid: observed.jobId, expired_at: expiredAt },
      },
      { status: 410 }
    )
  setGlobal("fetch", async (url: string, options: RequestInit = {}) => {
    const { jobId } = observed
    const method = options.method ?? "GET"
    const body =
      typeof options.body === "string" ? JSON.parse(options.body) : undefined
    requests.push({ url, method, body })
    if (url.endsWith("/settings")) return ok(space)
    if (url.endsWith("/members")) return ok({ items: [], role })
    if (url === `${base}/readiness`)
      return ok({
        enabled: observed.enabled,
        supported_sources: ["langfuse"],
        supported_api_generations: { langfuse: ["legacy"] },
        worker_mode: "embedded",
        worker_mode_supported: true,
        backend_replicas: 1,
        single_replica_supported: true,
        wake_path: "/tmp/wake",
        wake_path_writable: true,
        reusable_datasources:
          observed.savedSourceId !== null
            ? [
                {
                  id: observed.savedSourceId,
                  name: "Existing Langfuse",
                  host: "https://history.example",
                  source_type: "langfuse",
                  is_default: true,
                },
              ]
            : [],
        eligible_agents: eligibleAgents ?? agents,
        memory_headroom: memory,
        job_limits: {
          max_window_days: 30,
          max_traces: 10000,
          max_running: 1,
          write_rate_limit_rps: 2,
        },
        history_origin: {
          valid: true,
          start: "2026-01-01T00:00:00Z",
          required_windows: 12,
          max_windows: 50,
        },
      })
    if (url === `${base}/test-connection`)
      return ok({
        canonical_origin: "https://history.example",
        api_generation: "legacy",
        scores_api_generation: "v2",
        rtt_ms: 19.5,
        projects: [{ id: "project-a", name: "History project" }],
      })
    if (url.startsWith(`${base}?`)) {
      const payload =
        observed.createdJobs.size > 0 && !observed.listSnapshot
          ? (() => {
              const items = [...observed.createdJobs.values()]
                .reverse()
                .map((row) => {
                  const summary: Partial<ImportJobDetail> = { ...row }
                  delete summary.delivery_breakdown
                  return summary
                })
              return { items, total: items.length }
            })()
          : (() => {
              const summary: Partial<ImportJobDetail> = job()
              delete summary.delivery_breakdown
              return { items: [observed.listSnapshot ?? summary], total: 1 }
            })()
      const gate = observed.listResponseGate
      if (gate) {
        observed.listResponseGate = null
        observed.lastHeldListSignal = options.signal ?? undefined
        await gate
      }
      return ok(payload)
    }
    if (url === base && method === "POST") {
      observed.state = "draft"
      preflight = {}
      const created = job()
      const replaceId =
        typeof body?.replace_job_uuid === "string"
          ? body.replace_job_uuid
          : undefined
      if (replaceId && replaceId !== created.uuid) {
        const previous = observed.createdJobs.get(replaceId)
        if (
          previous &&
          (previous.state === "draft" || previous.state === "ready")
        ) {
          observed.createdJobs.set(replaceId, {
            ...previous,
            state: "cancelled",
            finished_at: finish,
            gmt_modified: finish,
          })
        }
      }
      observed.createdJobs.set(created.uuid, created)
      return ok(created)
    }
    if (method === "GET" && url === `${base}/${jobId}`) {
      const failure = observed.detailFailure
      if (failure === "network") throw new TypeError("Failed to fetch")
      if (failure) {
        const headers = new Headers()
        if (observed.detailRetryAfter)
          headers.set("Retry-After", observed.detailRetryAfter)
        return new Response(null, { status: failure, headers })
      }
      const snapshot = job()
      const gate = observed.detailResponseGate
      if (gate) {
        observed.detailResponseGate = null
        observed.lastHeldDetailSignal = options.signal ?? undefined
        await gate
      }
      return ok(snapshot)
    }
    const detailMatch =
      method === "GET" ? url.match(new RegExp(`^${base}/([^/?]+)$`)) : null
    if (detailMatch) {
      const existing = observed.createdJobs.get(
        decodeURIComponent(detailMatch[1])
      )
      if (existing) return ok(existing)
    }
    if (url.startsWith(`${base}/${jobId}/verified-traces`)) {
      if (observed.traceStatus === "expired") return expired()
      if (observed.traceStatus === "bounds_unavailable")
        return Response.json(
          {
            code: 409,
            message: "telemetry_import_bounds_unavailable",
            data: { error_key: "telemetry_import_bounds_unavailable" },
          },
          { status: 409 }
        )
      const query = new URL(url, "https://vision.example").searchParams
      const secondPage = query.has("cursor")
      const filtered = query.has("mapped_session_id")
      const available = observed.traceStatus === "verified_available"
      return ok({
        job_uuid: jobId,
        space_uuid: space.id,
        target_agent_uuid: "agent-a",
        status: observed.traceStatus,
        already_present_count:
          observed.traceStatus === "unchanged_only" ? 2 : 0,
        non_success_count:
          observed.traceStatus === "no_verified_writes" ? 1 : 0,
        items:
          available &&
          filtered &&
          observed.sessionMatch &&
          query.get("mapped_session_id") === observed.sessionFilter
            ? [
                {
                  ...verifiedRow,
                  mapped_trace_id: traceB,
                  mapped_session_id: observed.sessionFilter,
                },
              ]
            : available && !filtered
              ? secondPage
                ? [
                    {
                      ...verifiedRow,
                      mapped_trace_id: traceB,
                      source_completeness: "complete",
                      incomplete_source_warning: false,
                    },
                  ]
                : [verifiedRow]
              : [],
        next_cursor: available && !filtered && !secondPage ? "17" : null,
        has_more: available && !filtered && !secondPage,
      })
    }
    if (url === `${base}/${jobId}/report`)
      return reportExpired ? expired() : ok(compactReport)
    if (url === `${base}/${jobId}/imported-trace-ids`)
      return exportExpired
        ? expired()
        : new Response(
            `${JSON.stringify({ mapped_trace_id: traceA, outcome: "verified" })}\n`,
            {
              headers: {
                "Content-Type": "application/x-ndjson",
                "Content-Disposition": `attachment; filename="telemetry-import-${jobId}-trace-ids.ndjson"`,
              },
            }
          )
    if (url === `${base}/${jobId}/check`) {
      if (observed.checkGate) await observed.checkGate
      const blockingErrors = [
        ...(observed.blocked ? ["history_origin_after_window_start"] : []),
        ...(hasOtherActiveJob(jobId) ? ["space_import_already_active"] : []),
      ]
      const blockedByPreflight = blockingErrors.length > 0
      preflight = {
        checked_at: finish,
        passed: !blockedByPreflight,
        blocking_errors: blockingErrors,
        warnings: [
          "overlapping_source_window",
          "media_references_stay_external",
        ],
        estimate: blockedByPreflight
          ? null
          : {
              estimated_traces: 17,
              estimated_duration_seconds: 3,
              estimated_raw_bytes: 200,
            },
      }
      observed.state = blockedByPreflight ? "draft" : "ready"
      const checked = job()
      if (observed.createdJobs.has(checked.uuid))
        observed.createdJobs.set(checked.uuid, checked)
      if (observed.checkResponseGate) await observed.checkResponseGate
      return ok(checked)
    }
    const cancelMatch =
      method === "POST"
        ? url.match(new RegExp(`^${base}/([^/]+)/cancel$`))
        : null
    if (cancelMatch) {
      const targetId = decodeURIComponent(cancelMatch[1])
      if (observed.failCancelIds.has(targetId)) {
        return Response.json(
          {
            code: 409,
            message: "invalid_job_state",
            data: { error_key: "invalid_job_state" },
          },
          { status: 409 }
        )
      }
      if (targetId === jobId) {
        const gate = observed.actionGate
        if (gate) {
          observed.actionGate = null
          await gate
        }
        observed.state = "cancelled"
        const cancelled = { ...job(), finished_at: finish }
        if (observed.createdJobs.has(targetId))
          observed.createdJobs.set(targetId, cancelled)
        return ok(cancelled)
      }
      const previous = observed.createdJobs.get(targetId)
      if (previous) {
        const cancelled = {
          ...previous,
          state: "cancelled" as ImportJobState,
          finished_at: finish,
          gmt_modified: expiredAt,
        }
        observed.createdJobs.set(targetId, cancelled)
        return ok(cancelled)
      }
    }
    if (url === `${base}/${jobId}/start` && !observed.enabled) {
      return Response.json(
        {
          code: 503,
          message: "telemetry_import_disabled",
          data: { error_key: "telemetry_import_disabled" },
        },
        { status: 503 }
      )
    }
    if (url === `${base}/${jobId}/start` && observed.staleOnStart) {
      observed.staleOnStart = false
      return Response.json(
        {
          code: 409,
          message: "telemetry_import_check_required",
          data: { error_key: "telemetry_import_check_required" },
        },
        { status: 409 }
      )
    }
    if (url.startsWith(`${base}/${jobId}/`)) {
      const transitions: Record<string, ImportJobState> = {
        start: "queued",
        pause: "paused",
        resume: "queued",
        cancel: "cancelled",
        close: "closed",
        "retry-failed": "queued",
      }
      const next = transitions[url.split("/").at(-1) ?? ""]
      assert.ok(next, `Unexpected action ${url}`)
      const gate = observed.actionGate
      if (gate) {
        observed.actionGate = null
        await gate
      }
      observed.state = next
      const updated = job()
      if (observed.createdJobs.has(updated.uuid))
        observed.createdJobs.set(updated.uuid, updated)
      return ok(updated)
    }
    if (url.endsWith("/signoz/traces/list")) {
      const timestamp =
        BigInt(
          cutoverTimestamp
            ? Date.parse(cutoverTimestamp)
            : Date.now() - 3 * 60 * 60 * 1000
        ) * 1000000n
      return ok({
        meta: { complete: true },
        data: [
          {
            trace_id: "history",
            session_id: "imp1-history",
            start_time_unix_nano: String(timestamp - 1n),
          },
          { trace_id: "live", start_time_unix_nano: String(timestamp) },
        ],
      })
    }
    if (url.includes("/signoz/trace/live/detail"))
      return ok({
        meta: { complete: true },
        spans: [
          {
            span_id: "live-root",
            resource: { attributes: { "aivision.agent.id": "agent-a" } },
          },
        ],
      })
    throw new Error(`Unexpected request ${method} ${url}`)
  })

  const query =
    require("@tanstack/react-query") as typeof import("@tanstack/react-query")
  const router =
    require("react-router-dom") as typeof import("react-router-dom")
  const client = new query.QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const Container = ({ children }: { children?: ReactNode }) => children
  const empty = () => null
  const translations: Array<[string, Record<string, unknown> | undefined]> = []
  const dependencies: Record<string, unknown> = {
    "react-i18next": {
      useTranslation: () => ({
        t: (key: string, options?: Record<string, unknown>) => {
          translations.push([key, options])
          return key
        },
        i18n: { language: "en-US" },
      }),
    },
    "@/contexts/SpaceContext": { useSpace: () => ({ currentSpace: space }) },
    "@/contexts/AgentContext": {
      useAgent: () => ({
        agents: agents.map((agent) => ({
          ...agent,
          agent_type_id: activeAgentTypeId,
          name: activeAgentName ?? agent.name,
          custom_name: activeAgentCustomName,
        })),
        disabledAgents: disabledTarget ? [disabledTarget] : [],
        agentTypes,
      }),
    },
    "@/contexts/UserContext": {
      useUser: () => ({ user: null, loading: false }),
    },
    "@/contexts/SourceSystemContext": { SourceSystemProvider: Container },
    "@/components/error/SpaceAgentGuard": { SpaceGuard: Container },
    "./MemberManagement": { default: empty },
    "./OperationLogs": { default: empty },
    "./UnifiedKeysSection": { default: empty },
    "@/agents/lib/observabilityV2Api": {
      getSpaceAgents: async (spaceId: string) => {
        assert.equal(spaceId, space.id)
        observed.agentReads++
        if (observed.agentReadFails) throw new Error("Inventory unavailable")
        return {
          agents: observed.targetDisabled
            ? []
            : [{ ...agent, agent_type_id: activeAgentTypeId }],
          disabled_agents: observed.targetDisabled ? [agent] : [],
        }
      },
      getDatasourceConfig: async () => ({
        traceSources: ["langfuse"],
        eventSources: [],
      }),
    },
    "@/pages/onboarding/OnboardingPageTemplate": {
      OnboardingPageTemplate: ({ verification }: { verification: ReactNode }) =>
        verification,
    },
    "@/pages/onboarding/TraceVerification": { TraceVerification: empty },
    "@/pages/onboarding/FrameworkLanguageSelector": {
      FrameworkLanguageSelector: empty,
    },
    "@/pages/onboarding/useOnboarding": {
      useOnboardingProjects: () => ({
        agentTypes: [],
        projects: [],
        spaceId: space.id,
      }),
      useOnboardingCopy: () => ({}),
      useProjectOnboardingCredential: () => ({}),
      useOnboardingDetection: () => ({}),
      useOnboardingTraceVerification: () => ({ verified }),
    },
  }
  const modules = new Map<string, Record<string, unknown>>()
  function load(path: string) {
    const existing = modules.get(path)
    if (existing) return existing
    const exports: Record<string, unknown> = {}
    modules.set(path, exports)
    const { outputText } = ts.transpileModule(readFileSync(path, "utf8"), {
      fileName: path,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
      },
    })
    new Function("require", "exports", outputText)((name: string) => {
      if (name in dependencies) return dependencies[name]
      if (!name.startsWith("@/") && !name.startsWith(".")) return require(name)
      const base = name.startsWith("@/")
        ? resolve(sourceRoot, name.slice(2))
        : resolve(dirname(path), name)
      const candidate = [
        ...(base.endsWith(".ts") || base.endsWith(".tsx") ? [base] : []),
        `${base}.ts`,
        `${base}.tsx`,
        resolve(base, "index.ts"),
      ].find(existsSync)
      assert.ok(candidate, `Cannot resolve ${name} in ${path}`)
      return load(candidate)
    }, exports)
    return exports
  }

  const features = "features/telemetry-import"
  const [file, name] = {
    import: [`${features}/TelemetryImportPage.tsx`, "TelemetryImportPage"],
    settings: ["pages/settings/SettingsPage.tsx", "default"],
    onboarding: ["pages/LangfuseOnboardingPage.tsx", "LangfuseOnboardingPage"],
    dashboard: [
      "agents/dashboards/SourceSystemToggle.tsx",
      "SourceSystemToggleProvider",
    ],
    notice: [
      `${features}/TelemetryImportShortcut.tsx`,
      "ExternalLangfuseNotice",
    ],
  }[screen]
  const Page = load(resolve(sourceRoot, file))[name] as ComponentType<{
    space: typeof space
    agentProduct: string
  }>
  const { TooltipProvider } = load(
    resolve(sourceRoot, "components/ui/tooltip.tsx")
  ) as {
    TooltipProvider: ComponentType<{ children?: ReactNode }>
  }
  const { createRoot } =
    require("react-dom/client") as typeof import("react-dom/client")
  const root = createRoot(document.querySelector("#root")!)
  let currentLocation = ""
  let navigateRouter: ReturnType<typeof router.useNavigate> | undefined
  function RoutedPage() {
    const { pathname, search } = router.useLocation()
    navigateRouter = router.useNavigate()
    currentLocation = pathname + search
    return createElement(Page, { space, agentProduct: "langfuse" })
  }
  await act(async () =>
    root.render(
      createElement(
        query.QueryClientProvider,
        { client },
        createElement(
          router.MemoryRouter,
          { initialEntries: [path] },
          createElement(TooltipProvider, null, createElement(RoutedPage))
        )
      )
    )
  )

  const flush = async (milliseconds = 5) => {
    await act(async () => {
      await new Promise<void>((done) => {
        setTimeout(done, milliseconds)
      })
    })
  }
  const button = (key: string, within: ParentNode = document) =>
    [...within.querySelectorAll("button")].find(
      (element) =>
        element.textContent === `telemetryImport.${key}` ||
        element.getAttribute("aria-label") === `telemetryImport.${key}`
    )
  return {
    client,
    onlineManager: query.onlineManager,
    requests,
    observed,
    translations,
    button,
    flush,
    location: () => currentLocation,
    async goBack() {
      assert.ok(navigateRouter)
      await act(async () => {
        void navigateRouter!(-1)
      })
      await flush()
    },
    async goForward() {
      assert.ok(navigateRouter)
      await act(async () => {
        void navigateRouter!(1)
      })
      await flush()
    },
    async flushUntil(condition: () => boolean, milliseconds = 1000) {
      const deadline = Date.now() + milliseconds
      while (!condition() && Date.now() < deadline) await flush(20)
      assert.ok(condition(), "Condition did not settle")
    },
    text: () => document.body.textContent ?? "",
    link: () =>
      document.querySelector<HTMLAnchorElement>(
        'a[href*="/settings/telemetry-import"]'
      ),
    async click(key: string, within?: ParentNode) {
      const element = button(key, within)
      assert.ok(element && !element.disabled, `Expected enabled button ${key}`)
      await act(async () => {
        if (element.getAttribute("role") === "tab")
          element.dispatchEvent(
            new dom.window.MouseEvent("mousedown", { bubbles: true })
          )
        else element.click()
      })
      await flush()
    },
    async openJob() {
      const inspect = button("jobs.inspectProject")
      assert.ok(inspect)
      await act(async () => inspect.click())
      await flush()
    },
    async select(id: string, name: string) {
      const trigger = document.getElementById(id)
      assert.ok(trigger)
      await act(async () => trigger.click())
      const option = [...document.querySelectorAll('[role="option"]')].find(
        (element) => element.textContent === name
      )
      assert.ok(option)
      await act(async () => {
        option.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", {
            bubbles: true,
            key: "Enter",
          })
        )
      })
      await flush()
    },
    async input(id: string, value: string) {
      const input = document.querySelector<HTMLInputElement>(`#${id}`)
      assert.ok(input)
      await act(async () => {
        Object.getOwnPropertyDescriptor(
          dom.window.HTMLInputElement.prototype,
          "value"
        )?.set?.call(input, value)
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }))
        input.dispatchEvent(new dom.window.Event("change", { bubbles: true }))
      })
    },
    async sessionId(value: string) {
      const input = document.querySelector("textarea")
      assert.ok(input)
      await act(async () => {
        Object.getOwnPropertyDescriptor(
          dom.window.HTMLTextAreaElement.prototype,
          "value"
        )?.set?.call(input, value)
        input.dispatchEvent(new dom.window.Event("input", { bubbles: true }))
      })
    },
    async close() {
      await act(async () => root.unmount())
      client.clear()
      dom.window.close()
      for (const [name, original] of originals) {
        if (original) Object.defineProperty(globalThis, name, original)
        else Reflect.deleteProperty(globalThis, name)
      }
    },
  }
}

test("admin mount has zero import and trace requests, then opens existing jobs without readiness", async (context) => {
  const ui = await fixture({
    path: "/settings/telemetry-import?source=langfuse",
  })
  context.after(ui.close)
  await ui.flush()
  assert.deepEqual(ui.requests, [])
  await ui.click("flow.help")
  assert.match(ui.text(), /telemetryImport\.before\.skipHelp/)
  assert.match(ui.text(), /telemetryImport\.historyIrreversible/)
  assert.deepEqual(ui.requests, [])
  await act(async () => {
    document.dispatchEvent(
      new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true })
    )
  })
  await ui.click("flow.history")
  assert.deepEqual(
    ui.requests.map((request) => request.url),
    [`${base}?page=1&pageSize=10`]
  )
  assert.match(ui.text(), /History project/)
})

const jobRoute = `/settings/telemetry-import?spaceId=space-a&job=${jobId}`

test("the active Agent's custom name stays visible in history and job detail with cached readiness", async (context) => {
  const ui = await fixture({
    state: "ready",
    activeAgentCustomName: " Checkout Agent ",
    eligibleAgents: [
      {
        uuid: seed.target_agent_uuid,
        agent_product: seed.target_agent_product,
        name: "Native Agent",
        custom_name: "Previous Checkout Name",
        status: 1,
      },
    ],
  })
  context.after(ui.close)
  await ui.click("flow.history")
  assert.match(
    document.querySelector("tbody tr")?.textContent ?? "",
    /Checkout Agent/
  )

  await ui.click("flow.new")
  await ui.click("flow.checkEnv")
  assert.equal(
    ui.client.getQueryData<ImportReadiness>([
      "telemetry-import-readiness",
      "space-a",
    ])?.eligible_agents?.[0]?.custom_name,
    "Previous Checkout Name"
  )
  await ui.click("flow.history")
  const row = document.querySelector("tbody tr")
  assert.match(row?.textContent ?? "", /Checkout Agent/)
  assert.doesNotMatch(
    row?.textContent ?? "",
    /Native Agent|Previous Checkout Name/
  )
  assert.equal(row?.querySelector('[data-variant="outline"]'), null)

  await ui.openJob()
  const heading = document.querySelector("header h2")
  assert.match(heading?.textContent ?? "", /Checkout Agent/)
  assert.doesNotMatch(
    heading?.textContent ?? "",
    /Native Agent|Previous Checkout Name/
  )
  assert.equal(heading?.querySelector('[data-variant="outline"]'), null)
})

for (const disabled of [false, true]) {
  test(`fresh ${disabled ? "disabled" : "active"} Agent metadata takes precedence over cached readiness`, async (context) => {
    const name = "Renamed Checkout Agent"
    const ui = await fixture({
      state: "ready",
      activeAgentName: name,
      activeAgentCustomName: null,
      disabledTarget: disabled
        ? {
            uuid: seed.target_agent_uuid,
            agent_product: seed.target_agent_product,
            name,
            custom_name: null,
          }
        : undefined,
      eligibleAgents: [
        {
          uuid: seed.target_agent_uuid,
          agent_product: seed.target_agent_product,
          name: "Old Agent Name",
          custom_name: "Old Custom Name",
          status: 1,
        },
      ],
    })
    context.after(ui.close)
    await ui.click("flow.checkEnv")
    assert.equal(
      ui.client.getQueryData<ImportReadiness>([
        "telemetry-import-readiness",
        "space-a",
      ])?.eligible_agents?.[0]?.custom_name,
      "Old Custom Name"
    )

    await ui.click("flow.history")
    const row = document.querySelector("tbody tr")
    await ui.openJob()
    const heading = document.querySelector("header h2")
    for (const section of [row, heading]) {
      assert.ok(section)
      assert.match(section.textContent, /Renamed Checkout Agent/)
      assert.doesNotMatch(section.textContent, /Old Agent Name|Old Custom Name/)
      assert.equal(
        section.querySelector('[data-slot="badge"][data-variant="outline"]')
          ?.textContent,
        disabled ? "telemetryImport.target.disabled" : undefined
      )
    }
  })
}

for (const { fields, expected } of [
  {
    fields: {
      name: " Internal Checkout Agent ",
      custom_name: " Archived Checkout Agent ",
    },
    expected: "Archived Checkout Agent",
  },
  {
    fields: { name: " Internal Checkout Agent ", custom_name: " " },
    expected: "Internal Checkout Agent",
  },
  { fields: {}, expected: seed.target_agent_product },
]) {
  test(`history and job detail show ${expected} for the disabled target Agent`, async (context) => {
    const ui = await fixture({
      state: "ready",
      disabledTarget: {
        uuid: seed.target_agent_uuid,
        agent_product: "inventory-product",
        ...fields,
      },
    })
    context.after(ui.close)
    await ui.click("flow.history")
    const row = document.querySelector("tbody tr")
    assert.ok(
      [...row!.querySelectorAll("span")].some(
        (span) => span.textContent === expected
      )
    )
    assert.doesNotMatch(row?.textContent ?? "", /inventory-product|agent-a/)
    assert.equal(
      row?.querySelector('[data-slot="badge"][data-variant="outline"]')
        ?.textContent,
      "telemetryImport.target.disabled"
    )

    await ui.openJob()
    const heading = document.querySelector("header h2")
    assert.ok(
      [...heading!.querySelectorAll("span")].some(
        (span) => span.textContent === expected
      )
    )
    assert.doesNotMatch(heading?.textContent ?? "", /inventory-product|agent-a/)
    assert.equal(
      heading?.querySelector('[data-slot="badge"][data-variant="outline"]')
        ?.textContent,
      "telemetryImport.target.disabled"
    )
  })
}

for (const { scenario, disabled, jobProduct, agentTypes, expected } of [
  {
    scenario: "legacy disabled",
    disabled: true,
    jobProduct: undefined,
    agentTypes: [],
    expected: "Claude Code",
  },
  {
    scenario: "soft-deleted",
    disabled: false,
    jobProduct: " ANT_CLAUDE_CODE ",
    agentTypes: [],
    expected: "Claude Code",
  },
  {
    scenario: "soft-deleted with a catalog entry",
    disabled: false,
    jobProduct: "catalog-product",
    agentTypes: [
      {
        agent_name: "catalog-agent",
        agent_product: "catalog-product",
        display_name: "Catalog Agent",
        category: "CLI",
        description: "",
        icon: null,
        capabilities: null,
      },
    ],
    expected: "Catalog Agent",
  },
]) {
  test(`formats the product name for a ${scenario} target in history and detail`, async (context) => {
    const uuid = "historical-target"
    const ui = await fixture({
      state: "ready",
      disabledTarget: disabled
        ? { uuid, agent_product: "ANT_CLAUDE_CODE" }
        : undefined,
      agentTypes,
    })
    context.after(ui.close)
    ui.observed.detail = {
      target_agent_uuid: uuid,
      target_agent_product: jobProduct,
    }

    await ui.click("flow.history")
    const row = document.querySelector("tbody tr")
    await ui.openJob()
    const heading = document.querySelector("header h2")
    for (const section of [row, heading]) {
      assert.ok(
        [...(section?.querySelectorAll("span") ?? [])].some(
          (span) => span.textContent === expected
        )
      )
      assert.equal(
        section?.querySelector('[data-slot="badge"][data-variant="outline"]')
          ?.textContent,
        disabled ? "telemetryImport.target.disabled" : undefined
      )
    }
  })
}

function metricValue(within: ParentNode, key: string) {
  return [...within.querySelectorAll("dt")].find(
    (element) => element.textContent === `telemetryImport.${key}`
  )?.nextElementSibling?.textContent
}

function breakdownSection(kind: "delivery" | "completeness") {
  return [...document.querySelectorAll("h3")]
    .find(
      (heading) =>
        heading.textContent === `telemetryImport.results.${kind}Title`
    )
    ?.closest("section")
}

test("breakdowns keep core and non-zero outcomes visible and disclose only zero exceptions", async (context) => {
  const ui = await fixture({ path: jobRoute, state: "paused" })
  context.after(ui.close)
  ui.observed.detail = {
    delivery_breakdown: { verified: 1, source_failed: 2, pending_dispatch: 3 },
    source_completeness_breakdown: { complete: 1, missing_parent: 2 },
  }
  await ui.flushUntil(() => !!ui.button("results.runtime"))
  await ui.click("jobs.refresh")
  await ui.click("results.runtime")

  const completenessExceptions = [
    "missing_parent",
    "missing_parent_outside_window",
    "possibly_truncated",
    "trace_without_observations",
    "bounded_unverified",
  ]
  const sections = [
    {
      kind: "delivery",
      shown: {
        verified: "1",
        already_present: "0",
        accepted_unverified: "0",
        pending: "3",
        source_failed: "2",
      },
      emphasized: "source_failed",
      tone: "text-destructive",
      exceptions: nonSuccessDeliveryStates,
    },
    {
      kind: "completeness",
      shown: { complete: "1", missing_parent: "2" },
      emphasized: "missing_parent",
      tone: "font-semibold",
      exceptions: completenessExceptions,
    },
  ] as const
  for (const { kind, shown, emphasized, tone, exceptions } of sections) {
    const section = breakdownSection(kind)
    assert.ok(section)
    const metrics = section.querySelector(":scope > dl")!
    const label = (state: string) => `telemetryImport.results.${kind}.${state}`
    assert.deepEqual(
      [...metrics.querySelectorAll("dt")].map((element) => element.textContent),
      Object.keys(shown).map(label)
    )
    for (const [state, value] of Object.entries(shown)) {
      const term = [...metrics.querySelectorAll("dt")].find(
        (element) => element.textContent === label(state)
      )
      const count = term?.nextElementSibling
      assert.equal(count?.textContent, value)
      if (value === "0")
        assert.ok(count?.classList.contains("text-muted-foreground"))
      if (state === emphasized) {
        assert.ok(term?.classList.contains("text-foreground"))
        assert.ok(count?.classList.contains(tone))
      }
    }

    const details = section.querySelector("details")
    assert.ok(details)
    assert.equal(details.open, false)
    const summary = details.querySelector("summary")!
    assert.equal(summary.textContent, "telemetryImport.results.zeroCount")
    summary.click()
    assert.equal(details.open, true)
    assert.deepEqual(
      [...details.querySelectorAll("dt")].map((element) => element.textContent),
      exceptions.filter((state) => state !== emphasized).map(label)
    )
    for (const count of details.querySelectorAll("dd")) {
      assert.equal(count.textContent, "0")
      assert.ok(count.classList.contains("text-muted-foreground"))
    }
  }

  ui.observed.detail = {
    delivery_breakdown: Object.fromEntries(
      nonSuccessDeliveryStates.map((state) => [state, 1])
    ),
    source_completeness_breakdown: Object.fromEntries(
      completenessExceptions.map((state) => [state, 1])
    ),
  }
  await ui.click("jobs.refresh")
  const panel = document.querySelector(
    '[role="tabpanel"][data-state="active"]'
  )!
  assert.equal(panel.querySelectorAll("details").length, 0)
  assert.equal(
    panel.querySelectorAll("dt").length,
    5 + nonSuccessDeliveryStates.length + completenessExceptions.length
  )
})

test("breakdowns surface unknown positive outcomes without duplicating pending delivery states", async (context) => {
  const ui = await fixture({ path: jobRoute, state: "paused" })
  context.after(ui.close)
  ui.observed.detail = {
    delivery_breakdown: {
      pending: 1,
      discovered: 2,
      pending_dispatch: 3,
      future_delivery: 4,
      unused_delivery: 0,
    },
    source_completeness_breakdown: { discovered: 5 },
  }
  await ui.flushUntil(() => !!ui.button("results.runtime"))
  await ui.click("jobs.refresh")
  await ui.click("results.runtime")

  const delivery = breakdownSection("delivery")!
  const visible = delivery.querySelector(":scope > dl")!
  assert.equal(metricValue(visible, "results.delivery.pending"), "6")
  assert.equal(metricValue(visible, "results.delivery.future_delivery"), "4")
  for (const key of ["discovered", "pending_dispatch", "unused_delivery"]) {
    assert.equal(metricValue(delivery, `results.delivery.${key}`), undefined)
  }
  const completeness =
    breakdownSection("completeness")!.querySelector(":scope > dl")!
  assert.equal(
    metricValue(completeness, "results.completeness.discovered"),
    "5"
  )
  assert.ok(
    ui.translations.some(
      ([key, options]) =>
        key === "telemetryImport.results.delivery.future_delivery" &&
        options?.defaultValue === "future_delivery"
    )
  )
})

test("a circuit-breaker pause shows six failures in both summaries and preserves unknown history counts", async (context) => {
  const ui = await fixture({
    state: "paused",
    traceStatus: "verified_available",
  })
  context.after(ui.close)
  ui.observed.detail = {
    last_error_code: "verify_mismatch_circuit_breaker",
    counters: { discovered: 9, verified: 1 },
    delivery_breakdown: { verify_mismatch: 6, verified: 1, pending: 2 },
  }
  await ui.click("flow.history")
  const historyCounts = () =>
    [...document.querySelectorAll("tbody td")]
      .slice(2, 4)
      .map((cell) => cell.textContent)
  assert.deepEqual(historyCounts(), ["1", "—"])
  assert.equal(
    document.querySelector(
      "tbody td[aria-label='telemetryImport.results.unknown']"
    )?.textContent,
    "—"
  )

  await ui.openJob()
  assert.equal(metricValue(document, "flow.failed"), "6")
  assert.ok(
    ui.translations.some(
      ([key, args]) =>
        key === "telemetryImport.jobs.counts" &&
        args?.found === "9" &&
        args?.verified === "1" &&
        args?.failed === "6"
    )
  )
  assert.match(
    document.querySelector('[role="alert"]')?.textContent ?? "",
    /telemetryImport\.issues\.verify_mismatch_circuit_breaker/
  )
  assert.doesNotMatch(ui.text(), /telemetryImport\.requestFailed/)

  await ui.click("flow.history")
  assert.deepEqual(historyCounts(), ["1", "6"])
})

test("uncertain deliveries are counted in remaining work, completion, and history", async (context) => {
  const ui = await fixture({
    state: "running",
    traceStatus: "verified_available",
  })
  context.after(ui.close)
  ui.observed.detail = {
    counters: { discovered: 13, verified: 10, failed: 0 },
    delivery_breakdown: { verified: 10, delivery_uncertain: 3 },
    preflight_result: {
      passed: true,
      checked_at: finish,
      blocking_errors: [],
      warnings: [],
      memory_headroom: memory,
      estimate: {
        estimated_traces: 13,
        estimated_duration_seconds: 13,
        estimated_raw_bytes: 0,
        media_references_detected: false,
      },
    },
  }
  await ui.click("flow.history")
  await ui.openJob()
  assert.doesNotMatch(ui.text(), /telemetryImport\.results\.remaining/)

  ui.observed.state = "completed_with_errors"
  await ui.click("jobs.refresh")
  await ui.flushUntil(() => !!ui.button("actions.retry-failed"))
  for (const [key, value] of Object.entries({
    "results.discovered": "13",
    "flow.verified": "10",
    "results.delivery.already_present": "0",
    "results.waiting": "0",
    "flow.failed": "3",
  })) {
    assert.equal(metricValue(document, key), value)
  }
  assert.ok(
    ui.translations.some(
      ([key, args]) =>
        key === "telemetryImport.jobs.counts" &&
        args?.found === "13" &&
        args?.verified === "10" &&
        args?.unchanged === "0" &&
        args?.failed === "3"
    )
  )
  assert.doesNotMatch(ui.text(), /telemetryImport\.results\.remaining/)
  assert.equal(ui.button("actions.retry-failed")?.disabled, false)
  await ui.click("flow.history")
  assert.deepEqual(
    [...document.querySelectorAll("tbody td")]
      .slice(2, 4)
      .map((cell) => cell.textContent),
    ["10", "3"]
  )
})

test("persisted errors render localized feedback and unknown machine codes remain visible", async (context) => {
  const ui = await fixture({ path: jobRoute, state: "failed" })
  context.after(ui.close)
  const codes = [
    ["source_invalid_credentials", "source_credentials_invalid"],
    ["source_failed", "source_failed"],
    ["collector_endpoint_missing", "collector_endpoint_missing"],
    ["collector_auth_failed", "collector_auth_failed"],
    ["collector_ingest_token_failed", "collector_ingest_token_failed"],
    ["collector_write_rate_invalid", "collector_write_rate_invalid"],
    ["source_cursor_stalled", "source_cursor_stalled"],
    ["id_collision", "id_collision"],
    ["verification_limit_exceeded", "verification_limit_exceeded"],
    ["telemetry_import_worker_error", "telemetry_import_worker_error"],
    ["future_worker_error", "unknownCode"],
  ]
  await ui.flushUntil(
    () => !!ui.button("jobs.refresh") && !ui.button("jobs.refresh")?.disabled
  )
  for (const [rawCode, key] of codes) {
    ui.observed.detail.last_error_code = rawCode
    await ui.click("jobs.refresh")
    await ui.flushUntil(() =>
      ui.text().includes(`telemetryImport.issues.${key}`)
    )
  }
  assert.ok(
    ui.translations.some(
      ([key, args]) =>
        key === "telemetryImport.issues.unknownCode" &&
        args?.code === "future_worker_error"
    )
  )
  assert.doesNotMatch(ui.text(), /telemetryImport\.requestFailed/)
})

test("Session Enter submits exact input and allows Shift+Enter, composition, and CRLF paste", async (context) => {
  const ui = await fixture({
    path: jobRoute,
    state: "completed",
    traceStatus: "verified_available",
  })
  context.after(ui.close)
  ui.observed.sessionMatch = true
  const lookups = () =>
    ui.requests.flatMap(({ url }) => {
      const mapped = new URL(url, window.location.href).searchParams.get(
        "mapped_session_id"
      )
      return mapped ? [mapped] : []
    })
  await ui.flushUntil(() => !!document.querySelector("textarea"))
  const input = document.querySelector("textarea")!
  const pressEnter = async (options: KeyboardEventInit = {}) => {
    const event = new window.KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
      ...options,
    })
    await act(async () => input.dispatchEvent(event))
    return event.defaultPrevented
  }
  const singleLine = "  Session-A\t "
  await ui.sessionId(singleLine)
  assert.equal(await pressEnter({ isComposing: true }), false)
  assert.equal(await pressEnter({ shiftKey: true }), false)
  assert.deepEqual(lookups(), [])
  assert.equal(await pressEnter(), true)
  await ui.flushUntil(() => ui.text().includes(traceB))
  assert.deepEqual(lookups(), [mappedSession])
  assert.equal(input.value, singleLine)

  const pasted = "First\r\nSecond"
  const mapped = await deriveMappedSessionId(namespace, pasted)
  ui.observed.sessionFilter = mapped
  input.select()
  const paste = new window.Event("paste", { bubbles: true, cancelable: true })
  Object.defineProperty(paste, "clipboardData", {
    value: { getData: () => pasted },
  })
  await act(async () => input.dispatchEvent(paste))
  assert.equal(paste.defaultPrevented, true)
  assert.equal(input.value, "First\nSecond")
  assert.equal(await pressEnter(), true)
  await ui.flushUntil(() => lookups().includes(mapped))
  assert.deepEqual(lookups(), [mappedSession, mapped])
})

test("active Session filters poll, refetch on repeat submission, and refresh with the job", async (context) => {
  const ui = await fixture({
    state: "running",
    path: jobRoute,
    traceStatus: "verified_available",
  })
  context.after(ui.close)
  const raw = "  Session-A\t "
  const journalPath = `${base}/${jobId}/verified-traces`
  const filtered = () =>
    ui.requests.filter(({ url }) => url.includes("mapped_session_id"))
  const unfiltered = () => ui.requests.filter(({ url }) => url === journalPath)
  await ui.flushUntil(() => !!document.querySelector("textarea"))
  await ui.sessionId(raw)
  await ui.click("traces.filter")
  await ui.flushUntil(() => ui.text().includes("traces.noSessionMatches"))
  assert.equal(filtered().length, 1)
  ui.observed.sessionMatch = true
  await ui.flushUntil(() => ui.text().includes(traceB), 5500)
  assert.equal(ui.observed.state, "running")
  assert.equal(filtered().length, 2)
  assert.equal(ui.observed.agentReads, 1)

  ui.observed.sessionMatch = false
  await ui.click("traces.filter")
  await ui.flushUntil(() => ui.text().includes("traces.noSessionMatches"))
  assert.equal(filtered().length, 3)

  ui.observed.sessionMatch = true
  const firstPageRequests = unfiltered().length
  await ui.click("jobs.refresh")
  await ui.flushUntil(() => ui.text().includes(traceB))
  assert.equal(filtered().length, 4)
  assert.equal(ui.observed.agentReads, 2)
  assert.ok(unfiltered().length > firstPageRequests)
  assert.match(ui.text(), new RegExp(mappedSession))
  assert.equal(document.querySelector("textarea")?.value, raw)
  assert.equal(ui.location(), jobRoute)
  assert.ok(
    ui.requests.every(
      ({ url }) => !decodeURIComponent(url).includes(raw.trim())
    )
  )
  assert.ok(ui.requests.every(({ url }) => !url.startsWith(`${base}?`)))
  for (const { url } of filtered()) {
    assert.deepEqual(
      [...new URL(url, window.location.href).searchParams],
      [["mapped_session_id", mappedSession]]
    )
  }
})

test("a polled completion immediately updates cached history and Refresh job also fetches the list", async (context) => {
  const ui = await fixture({ state: "running" })
  context.after(ui.close)
  const listKey = ["telemetry-import-jobs", "space-a", 1]
  const listPath = `${base}?page=1&pageSize=10`
  await ui.click("flow.history")
  const cachedRow = () => ui.client.getQueryData<JobList>(listKey)?.items[0]
  assert.equal(cachedRow()?.state, "running")
  ui.observed.listSnapshot = cachedRow()
  await ui.openJob()

  ui.observed.state = "completed_with_errors"
  ui.observed.detail = {
    gmt_modified: expiredAt,
    finished_at: expiredAt,
    last_error_code: "source_credentials_erased",
    counters: {},
    delivery_breakdown: { verified: 3, source_failed: 2, already_present: 4 },
  }
  await ui.flushUntil(
    () => ui.text().includes("telemetryImport.status.completed_with_errors"),
    5500
  )
  assert.equal(cachedRow()?.state, "completed_with_errors")
  assert.equal(cachedRow()?.gmt_modified, expiredAt)
  assert.equal(cachedRow()?.finished_at, expiredAt)
  assert.equal(cachedRow()?.last_error_code, "source_credentials_erased")
  assert.deepEqual(cachedRow()?.counters, {
    discovered: 9,
    verified: 3,
    failed: 2,
    already_present: 4,
    accepted_unverified: 0,
  })
  assert.equal(ui.client.getQueryState(listKey)?.isInvalidated, true)

  const previousListRequests = ui.requests.filter(
    ({ url }) => url === listPath
  ).length
  await ui.click("jobs.refresh")
  assert.ok(
    ui.requests.filter(({ url }) => url === listPath).length >
      previousListRequests
  )
  await ui.click("flow.history")
  const row = document.querySelector("tbody tr")
  assert.match(
    row?.textContent ?? "",
    /telemetryImport\.status\.completed_with_errors/
  )
  assert.equal(row?.querySelector("time")?.getAttribute("datetime"), expiredAt)
  assert.deepEqual(
    [...row!.querySelectorAll("td")]
      .slice(2, 4)
      .map((cell) => cell.textContent),
    ["3", "2"]
  )
})

for (const { scenario, typeId, disabledTarget, detail, canOpen } of [
  { scenario: "a valid Agent type ID", typeId: 1, canOpen: true },
  { scenario: "an explicit null Agent type ID", typeId: null, canOpen: false },
  { scenario: "an omitted Agent type ID", canOpen: true },
  {
    scenario: "a missing job product",
    detail: { target_agent_product: undefined },
    canOpen: true,
  },
  {
    scenario: "a disabled target and no job product",
    disabledTarget: {
      uuid: seed.target_agent_uuid,
      agent_product: seed.target_agent_product,
    },
    detail: { target_agent_product: undefined },
    canOpen: false,
  },
  {
    scenario: "a missing target",
    detail: { target_agent_uuid: "deleted-agent" },
    canOpen: false,
  },
]) {
  test(`verified Trace navigation for a historical job with ${scenario}`, async (context) => {
    const ui = await fixture({
      state: "completed",
      traceStatus: "verified_available",
      activeAgentTypeId: typeId,
      disabledTarget,
    })
    context.after(ui.close)
    if (detail) ui.observed.detail = detail
    await ui.click("flow.history")
    await ui.openJob()
    await ui.flushUntil(
      () =>
        ui.text().includes("traces.openNative") ||
        ui.text().includes("traces.scopeUnavailable")
    )

    const link = document.querySelector<HTMLAnchorElement>('a[href^="/trace?"]')
    if (canOpen) {
      assert.ok(link)
      const { searchParams } = new URL(link.href)
      assert.equal(searchParams.get("agent_uuid"), seed.target_agent_uuid)
      assert.equal(searchParams.get("agent"), seed.target_agent_product)
    } else {
      assert.equal(link?.href, undefined)
      assert.match(ui.text(), /traces\.scopeUnavailable/)
    }
  })
}

for (const wasDisabled of [true, false]) {
  test(`verified Trace links reflect a target ${wasDisabled ? "re-enabled" : "disabled"} after page load and recheck on job refresh`, async (context) => {
    const ui = await fixture({
      state: "completed",
      traceStatus: "verified_available",
      disabledTarget: wasDisabled
        ? {
            uuid: seed.target_agent_uuid,
            agent_product: seed.target_agent_product,
          }
        : undefined,
    })
    context.after(ui.close)
    const checkTarget = async (disabled: boolean) => {
      const link = () =>
        document.querySelector<HTMLAnchorElement>('a[href^="/trace?"]')
      await ui.flushUntil(() =>
        disabled ? ui.text().includes("traces.scopeUnavailable") : !!link()
      )
      assert.equal(!!link(), !disabled)
      if (!disabled) {
        assert.equal(
          new URL(link()!.href).searchParams.get("agent_uuid"),
          seed.target_agent_uuid
        )
      }
      assert.equal(ui.text().includes("target.disabled"), disabled)
    }
    await ui.click("flow.history")
    assert.equal(ui.observed.agentReads, 0)
    ui.observed.targetDisabled = !wasDisabled
    await ui.openJob()
    await checkTarget(!wasDisabled)
    assert.equal(ui.observed.agentReads, 1)
    ui.observed.targetDisabled = wasDisabled
    await ui.click("jobs.refresh")
    await checkTarget(wasDisabled)
    assert.equal(ui.observed.agentReads, 2)
  })
}

test("a failed target check keeps verified IDs visible and recovers on job refresh", async (context) => {
  const ui = await fixture({
    state: "completed",
    traceStatus: "verified_available",
  })
  context.after(ui.close)
  ui.observed.agentReadFails = true
  await ui.click("flow.history")
  await ui.openJob()
  await ui.flushUntil(() => ui.text().includes("appState.agentsFailed"))
  assert.ok(ui.text().includes(traceA))
  assert.equal(document.querySelector('a[href^="/trace?"]'), null)
  assert.equal(ui.observed.agentReads, 1)
  ui.observed.agentReadFails = false
  await ui.click("jobs.refresh")
  await ui.flushUntil(() => !!document.querySelector('a[href^="/trace?"]'))
  assert.equal(ui.observed.agentReads, 2)
})

test("running import enables the trace panel on verification, pages results and filters only by the mapped Session ID", async (context) => {
  const ui = await fixture({ path: jobRoute, state: "running" })
  context.after(ui.close)
  await ui.flushUntil(() =>
    ui.text().includes("traces.status.pending_verification")
  )
  assert.equal(document.querySelector("textarea"), null)
  assert.equal(ui.observed.agentReads, 0)
  assert.match(ui.text(), /results\.writeBackoffs/)
  assert.match(ui.text(), /results\.readbackBackoffs/)
  await ui.click("results.runtime")
  assert.ok(breakdownSection("delivery"))
  assert.ok(breakdownSection("completeness"))
  ui.observed.traceStatus = "verified_available"
  await ui.flush(4200)
  assert.equal(ui.observed.state, "running")
  await ui.click("results.importedTraces")
  assert.ok(document.querySelector("textarea"))
  assert.equal(
    ui.requests.some(({ url }) => url.endsWith("/report")),
    false
  )
  assert.match(ui.text(), new RegExp(traceA))
  assert.match(ui.text(), /traces\.incompleteSource/)
  assert.ok(
    ui.translations.some(
      ([key, args]) =>
        key === "telemetryImport.traces.incompleteSource" &&
        args?.reason === "telemetryImport.results.completeness.missing_parent"
    )
  )
  const link = document.querySelector<HTMLAnchorElement>('a[href^="/trace?"]')
  assert.ok(link)
  const { searchParams } = new URL(link.href)
  assert.equal(searchParams.get("traceId"), traceA)
  assert.equal(searchParams.get("source_system"), "signoz")
  assert.equal(searchParams.get("agent"), "native")
  assert.equal(searchParams.get("agent_uuid"), "agent-a")
  assert.equal(searchParams.get("spaceId"), "space-a")
  assert.equal(searchParams.get("trace_from"), "2026-12-09T23:59:59.999Z")
  assert.equal(searchParams.get("trace_to"), "2026-12-11T00:00:00.001Z")
  assert.equal(link.target, "_blank")
  assert.equal(
    document.querySelector(`code[title="${mappedSession}"]`)?.textContent,
    mappedSession
  )
  await ui.click("traces.next")
  assert.ok(
    ui.requests.some(({ url }) => url.endsWith("/verified-traces?cursor=17"))
  )
  assert.match(ui.text(), new RegExp(traceB))
  assert.doesNotMatch(ui.text(), /traces\.incompleteSource/)
  await ui.click("traces.previous")
  assert.match(ui.text(), new RegExp(traceA))

  const raw = "  Session-A\t "
  await ui.sessionId(raw)
  const originalUrl = window.location.href
  await ui.click("traces.filter")
  // Web Crypto and the query observer complete on separate turns.
  const timeout = Date.now() + 1_000
  while (!ui.text().includes("traces.noSessionMatches") && Date.now() < timeout)
    await ui.flush()
  const request = ui.requests.find(({ url }) =>
    url.includes("mapped_session_id")
  )
  assert.ok(request)
  assert.deepEqual(
    [...new URL(request.url, originalUrl).searchParams],
    [["mapped_session_id", mappedSession]]
  )
  assert.equal(window.location.href, originalUrl)
  assert.match(ui.text(), new RegExp(mappedSession))
  assert.match(ui.text(), /traces\.noSessionMatches/)
  await ui.click("traces.clear")
  assert.equal(document.querySelector("textarea")?.value, "")
  assert.match(ui.text(), new RegExp(traceA))
  assert.equal(ui.observed.agentReads, 1)
})

for (const traceStatus of [
  "unchanged_only",
  "no_verified_writes",
  "bounds_unavailable",
] as const) {
  test(`trace panel distinguishes ${traceStatus} from verified availability`, async (context) => {
    const ui = await fixture({
      path: jobRoute,
      state: "completed",
      traceStatus,
    })
    context.after(ui.close)
    await ui.flush()
    assert.equal(document.querySelector("textarea"), null)
    const message =
      traceStatus === "bounds_unavailable"
        ? "boundsUnavailable"
        : `status.${traceStatus}`
    await ui.flushUntil(() =>
      ui.text().includes(`telemetryImport.traces.${message}`)
    )
    assert.equal(document.querySelector('a[href^="/trace?"]'), null)
    assert.equal(ui.observed.agentReads, 0)
  })
}

function captureDownloads(context: TestContext) {
  const files: Array<{ name: string; blob: Blob }> = []
  const blobs = new Map<string, Blob>()
  context.mock.method(URL, "createObjectURL", (blob: Blob) => {
    const url = `blob:https://vision.example/${blobs.size}`
    blobs.set(url, blob)
    return url
  })
  context.mock.method(URL, "revokeObjectURL", (url: string) => {
    blobs.delete(url)
  })
  context.mock.method(
    window.HTMLAnchorElement.prototype,
    "click",
    function (this: HTMLAnchorElement) {
      const blob = blobs.get(this.href)
      assert.ok(blob)
      files.push({ name: this.download, blob })
    }
  )
  return files
}

test("compact report preserves verified zero and unknown usage, and the two audit downloads use separate data", async (context) => {
  const ui = await fixture({
    path: jobRoute,
    state: "closed",
    traceStatus: "verified_available",
  })
  context.after(ui.close)
  const files = captureDownloads(context)
  await ui.flush()
  await ui.flushUntil(() => !!document.querySelector("textarea"))
  await ui.click("report.tab")
  const report = document.querySelector(
    'section[aria-label="telemetryImport.report.title"]'
  )!
  const metric = (key: string) =>
    [...report.querySelectorAll("dt")].find(
      (item) => item.textContent === `telemetryImport.${key}`
    )?.nextElementSibling?.textContent
  assert.equal(metric("report.jobState"), "telemetryImport.status.closed")
  assert.equal(
    metric("report.executionOutcome"),
    "telemetryImport.status.completed_with_errors"
  )
  assert.equal(metric("report.usage.input"), "0")
  assert.equal(metric("report.usage.output"), "telemetryImport.results.unknown")
  assert.equal(metric("report.scores"), "telemetryImport.results.unknown")
  assert.ok(
    ui.translations.some(
      ([key, args]) =>
        key === "telemetryImport.report.usageCoverage" &&
        args?.known === "1" &&
        args?.billable === "2"
    )
  )
  assert.equal(metric("results.delivery.verified"), "1")
  assert.equal(metric("results.completeness.missing_parent"), "1")
  assert.equal(
    metric("report.anomaly.trace_io_placement_earliest_observation"),
    "2"
  )
  assert.match(
    report.textContent ?? "",
    /report\.partial.*report\.usageSubtotal.*report\.coverageIncomplete/
  )
  assert.match(
    report.textContent ?? "",
    /report\.scoresV1.*report\.scoresWindowBounded.*report\.scoresUnavailable/
  )
  assert.match(report.textContent ?? "", /report\.exceptionTruncated/)
  assert.equal(
    report.querySelector('code[title=" raw:failed/trace "]')?.textContent,
    " raw:failed/trace "
  )
  assert.match(report.textContent ?? "", /report\.auditOnly/)
  assert.ok(report.querySelector('a[href="/settings?spaceId=space-a"]'))

  await ui.click("report.download", report)
  await ui.click("report.export", report)
  assert.deepEqual(
    files.map((file) => file.name),
    [
      `telemetry-import-${jobId}-report.json`,
      `telemetry-import-${jobId}-trace-ids.ndjson`,
    ]
  )
  const json = await files[0].blob.text()
  assert.deepEqual(JSON.parse(json), compactReport)
  assert.ok(!json.includes(traceA))
  assert.equal(JSON.parse(await files[1].blob.text()).mapped_trace_id, traceA)
  assert.equal(files[1].blob.type, "application/x-ndjson")
})

test("expired journal disables trace navigation and audit export while a saved report remains downloadable", async (context) => {
  const ui = await fixture({
    path: jobRoute,
    state: "closed",
    traceStatus: "expired",
  })
  context.after(ui.close)
  await ui.flush()
  await ui.click("report.tab")
  assert.equal(document.querySelector("textarea"), null)
  assert.equal(ui.button("report.export")?.disabled, true)
  assert.equal(ui.button("report.download")?.disabled, false)
  assert.match(ui.text(), /results\.journalExpired/)
  assert.ok(document.querySelector(`time[datetime="${expiredAt}"]`))
})

test("expired job without a compact snapshot shows the report's retention status", async (context) => {
  const ui = await fixture({
    path: jobRoute,
    state: "closed",
    traceStatus: "expired",
    reportExpired: true,
  })
  context.after(ui.close)
  await ui.flush()
  await ui.click("report.tab")
  assert.equal(ui.button("report.download")?.disabled, true)
  assert.match(ui.text(), /report\.noSnapshot/)
})

test("expiry reported during export disables retries and displays the expiration timestamp", async (context) => {
  const ui = await fixture({
    path: jobRoute,
    state: "closed",
    traceStatus: "verified_available",
    exportExpired: true,
  })
  context.after(ui.close)
  const files = captureDownloads(context)
  await ui.flush()
  await ui.click("report.tab")
  await ui.click("report.export")
  assert.equal(ui.button("report.export")?.disabled, true)
  assert.equal(ui.button("report.download")?.disabled, false)
  assert.equal(document.querySelector("textarea"), null)
  assert.ok(ui.requests.some(({ url }) => url.endsWith("/imported-trace-ids")))
  assert.ok(document.querySelector(`time[datetime="${expiredAt}"]`))
  assert.deepEqual(files, [])
})

for (const role of [2, 3]) {
  test(`role ${role} deep link renders restricted notice with zero requests`, async (context) => {
    const ui = await fixture({
      role,
      path: "/settings/telemetry-import?spaceId=space-a&job=job-a",
    })
    context.after(ui.close)
    await ui.flush()
    assert.match(ui.text(), /telemetryImport\.restricted/)
    assert.deepEqual(ui.requests, [])
    assert.equal(ui.button("flow.history"), undefined)
  })
}

for (const [state, action] of [
  ["queued", "pause"],
  ["paused", "resume"],
  ["completed_with_errors", "retry-failed"],
] as const) {
  test(`a direct ${state} job link respects disabled imports without blocking cleanup`, async (context) => {
    const ui = await fixture({ path: jobRoute, state, enabled: false })
    context.after(ui.close)
    await ui.flushUntil(() =>
      ui.text().includes("telemetryImport.issues.telemetry_import_disabled")
    )
    assert.equal(ui.button(`actions.${action}`), undefined)
    assert.ok(
      ui.button(
        state === "completed_with_errors" ? "actions.close" : "actions.cancel"
      )
    )
    assert.equal(
      ui.requests.filter(({ url }) => url.endsWith("/readiness")).length,
      1
    )
  })
}

test("a disabled action stays blocked through failed cleanup and an offline readiness refresh", async (context) => {
  const ui = await fixture({ path: jobRoute, state: "ready" })
  context.after(ui.close)
  await ui.flushUntil(() => !!ui.button("actions.start"))
  ui.observed.enabled = false
  await ui.click("actions.start")
  assert.match(ui.text(), /telemetryImport\.issues\.telemetry_import_disabled/)

  ui.observed.failCancelIds.add(jobId)
  await ui.click("actions.cancel")
  const dialog = document.querySelector('[role="alertdialog"]')
  assert.ok(dialog)
  await ui.click("actions.cancel", dialog)
  assert.equal(ui.button("actions.start"), undefined)
  assert.equal(ui.button("actions.check"), undefined)

  ui.onlineManager.setOnline(false)
  try {
    await ui.click("readiness.refresh")
    assert.equal(ui.button("actions.start"), undefined)
    assert.equal(ui.button("actions.check"), undefined)
    assert.equal(ui.button("readiness.refresh")?.disabled, true)
    ui.observed.enabled = true
  } finally {
    ui.onlineManager.setOnline(true)
  }
  await ui.flushUntil(() => !!ui.button("actions.start"))
  assert.equal(ui.button("actions.check")?.disabled, false)
})

test("readiness is opt-in and disables the wizard while an idle job can still be cancelled", async (context) => {
  const ui = await fixture({
    enabled: false,
    state: "paused",
  })
  context.after(ui.close)
  await ui.flush()
  assert.deepEqual(ui.requests, [])
  await ui.click("flow.checkEnv")
  assert.equal(
    ui.requests.filter((request) => request.url.endsWith("/readiness")).length,
    1
  )
  assert.match(ui.text(), /telemetryImport\.issues\.telemetry_import_disabled/)
  assert.equal(ui.button("connect.test"), undefined)
  await ui.click("flow.history")
  await ui.openJob()
  assert.equal(ui.button("actions.resume"), undefined)
  assert.ok(ui.button("actions.cancel"))
  assert.equal(
    ui.requests.filter((request) => request.url.endsWith("/readiness")).length,
    1
  )
})

test("connection reuse sends a DataSource ID, manual test sends only entered credentials", async (context) => {
  const ui = await fixture()
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  assert.deepEqual(ui.requests.at(-1)?.body, {
    source_type: "langfuse",
    use_space_datasource: true,
    source_datasource_id: 42,
  })
  assert.match(ui.text(), /History project/)
  await ui.click("flow.manual")
  await ui.input("import-langfuse-host", "https://history.example")
  await ui.input("import-langfuse-public", "fixture-public")
  await ui.input("import-langfuse-secret", "fixture-secret")
  assert.equal(
    document.querySelector<HTMLInputElement>("#import-langfuse-secret")?.type,
    "password"
  )
  await ui.click("connect.test")
  assert.deepEqual(ui.requests.at(-1)?.body, {
    source_type: "langfuse",
    host: "https://history.example",
    public_key: "fixture-public",
    secret_key: "fixture-secret",
  })
  assert.equal(localStorage.length, 0)
  assert.doesNotMatch(ui.text(), /fixture-secret/)
})

test("readiness refresh drops a tested source that disappeared and can reuse a newly available source", async (context) => {
  const ui = await fixture()
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  assert.equal(ui.requests.at(-1)?.body?.source_datasource_id, 42)
  ui.observed.savedSourceId = null
  if (!ui.button("readiness.refresh")) await ui.click("flow.ready")
  await ui.click("readiness.refresh")
  assert.ok(document.querySelector("#import-langfuse-host"))
  assert.equal(ui.button("connect.test")?.disabled, true)
  ui.observed.savedSourceId = 73
  if (!ui.button("readiness.refresh")) await ui.click("flow.ready")
  await ui.click("readiness.refresh")
  assert.equal(document.querySelector("#import-langfuse-host"), null)
  await ui.click("connect.test")
  assert.equal(ui.requests.at(-1)?.body?.source_datasource_id, 73)
})

test("the target selector prefers custom names and retains the pending suffix", async (context) => {
  const ui = await fixture({
    eligibleAgents: [
      { uuid: "active", name: "Native", custom_name: " Checkout ", status: 1 },
      { uuid: "pending", name: "Native", custom_name: " Sandbox ", status: 2 },
      {
        uuid: "null-name",
        name: " Default name ",
        custom_name: null,
        status: 1,
      },
      {
        uuid: "blank-name",
        name: " Fallback name ",
        custom_name: "  ",
        status: 1,
      },
      { uuid: "product-only", name: "  ", status: 1 },
    ].map((agent) => ({ ...agent, agent_product: "native" })),
  })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")

  for (const label of [
    "Checkout",
    "Sandbox · telemetryImport.target.pending",
    "Default name",
    "Fallback name",
    "native",
  ]) {
    await ui.select("import-agent", label)
    assert.equal(document.getElementById("import-agent")?.textContent, label)
  }
})

test("the target selector formats product labels when both names are blank", async (context) => {
  const ui = await fixture({
    eligibleAgents: ["ANT_CLAUDE_CODE", "catalog-product"].map((product) => ({
      uuid: product,
      name: " ",
      custom_name: " ",
      agent_product: product,
      status: 1,
    })),
    agentTypes: [
      {
        agent_name: "catalog-agent",
        agent_product: "catalog-product",
        display_name: "Catalog Agent",
        category: "CLI",
        description: "",
        icon: null,
        capabilities: null,
      },
    ],
  })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")

  for (const label of ["Claude Code", "Catalog Agent"]) {
    await ui.select("import-agent", label)
    assert.equal(document.getElementById("import-agent")?.textContent, label)
  }
})

test("preset windows preserve local midnight within the UTC duration limit", () => {
  const previousTZ = process.env.TZ
  try {
    for (const [zone, now, expectedFrom, expectedTo, expectedHours] of [
      [
        "America/New_York",
        "2026-11-05T12:00",
        "2026-10-06T01:00",
        "2026-11-05T00:00",
        720,
      ],
      // In Havana the clamped start lands in the second occurrence of midnight.
      [
        "America/Havana",
        "2026-12-01T12:00",
        "2026-11-01T01:00",
        "2026-12-01T00:00",
        719,
      ],
      [
        "America/New_York",
        "2026-03-12T12:00",
        "2026-02-10T00:00",
        "2026-03-12T00:00",
        719,
      ],
      [
        "America/New_York",
        "2026-01-15T00:30",
        "2025-12-15T00:00",
        "2026-01-14T00:00",
        720,
      ],
    ] as const) {
      process.env.TZ = zone
      const nowMs = Date.parse(now)
      const { from, to } = presetWindowRange(30, nowMs, 30)
      assert.equal(from, expectedFrom, now)
      assert.equal(to, expectedTo, now)
      assert.equal(dateTimeInputStep(from), undefined, now)
      assert.equal(dateTimeInputStep(to), undefined, now)
      const elapsed = Date.parse(to) - Date.parse(from)
      assert.equal(elapsed, expectedHours * 3_600_000, now)
      assert.ok(elapsed > 0 && elapsed <= 720 * 3_600_000, now)
      assert.ok(Date.parse(to) <= nowMs - 3_600_000, now)
    }
    process.env.TZ = "UTC"
    assert.equal(
      localDateTime(Date.parse("2026-12-11T00:00:00.000Z")),
      "2026-12-11T00:00"
    )
    assert.equal(dateTimeInputStep("2026-12-11T00:00"), undefined)
    assert.equal(
      localDateTime(Date.parse("2026-12-11T00:00:15.000Z")),
      "2026-12-11T00:00:15"
    )
    assert.equal(dateTimeInputStep("2026-12-11T00:00:15"), "1")
    assert.equal(
      localDateTime(Date.parse("2026-12-11T00:00:15.345Z")),
      "2026-12-11T00:00:15.345"
    )
    assert.equal(dateTimeInputStep("2026-12-11T00:00:15.345"), "0.001")
  } finally {
    if (previousTZ === undefined) delete process.env.TZ
    else process.env.TZ = previousTZ
  }
})

test("target lookup is on demand and draft creation automatically checks then renders blockers and warnings", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  assert.equal(ui.button("flow.cut"), undefined)
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  assert.equal(
    ui.requests.some((request) => request.url.includes("/signoz/")),
    false
  )
  await ui.click("flow.cut")
  assert.ok(
    ui.requests.some(
      (request) =>
        request.url.endsWith("/signoz/traces/list") &&
        request.body?.agent_uuid === "agent-a" &&
        request.body?.orderBy === "start_time_unix_nano.asc" &&
        request.body?.limit === 3
    )
  )
  assert.match(ui.text(), /telemetryImport\.target\.lookup\.found/)
  // Use local calendar values accepted regardless of the test runner’s time zone.
  const recent = new Date()
  const toInput = (hours: number) => {
    const date = new Date(recent.getTime() - hours * 3600000)
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000)
      .toISOString()
      .slice(0, 16)
  }
  await ui.input("import-from", toInput(48))
  await ui.input("import-to", toInput(24))
  await ui.click("target.createCheck")
  assert.deepEqual(
    ui.requests
      .filter((request) => request.method === "POST")
      .slice(-2)
      .map((request) => request.url),
    [base, `${base}/${jobId}/check`]
  )
  assert.match(
    ui.text(),
    /telemetryImport\.issues\.history_origin_after_window_start/
  )
  assert.match(ui.text(), /telemetryImport\.historyIrreversible/)
  assert.match(ui.text(), /telemetryImport\.issues\.overlapping_source_window/)
  assert.equal(ui.button("actions.start"), undefined)
  ui.observed.blocked = false
  await ui.click("actions.check")
  assert.match(ui.text(), /telemetryImport\.preflight\.estimatedTraces/)
  assert.ok(ui.button("actions.start"))
})

test("editing a blocked draft preserves the wizard and starts a new draft with revised scope and rate", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)
  assert.deepEqual(ui.requests, [])
  const field = (id: string) =>
    document.querySelector<HTMLInputElement>(`#${id}`)?.value
  const currentStep = () =>
    [...document.querySelectorAll('[aria-current="step"]')].find(
      (item) => !item.closest("[hidden]")
    )?.textContent
  await ui.click("flow.checkEnv")
  await ui.click("flow.manual")
  await ui.input("import-langfuse-host", "https://history.example")
  await ui.input("import-langfuse-public", "test-public")
  await ui.input("import-langfuse-secret", "test-secret")
  await ui.input("import-langfuse-rate", "4.5")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  const from = field("import-from")!
  const to = field("import-to")!
  const shortened = localDateTime((Date.parse(from) + Date.parse(to)) / 2)
  // Filling in credentials and selecting a scope can outlast the detail cache.
  const key = ["telemetry-import-readiness", "space-a"]
  ui.client.setQueryData(key, ui.client.getQueryData(key), {
    updatedAt: Date.now() - 31_000,
  })
  await ui.click("target.createCheck")
  assert.match(currentStep() ?? "", /flow\.review/)
  assert.match(
    ui.text(),
    /telemetryImport\.issues\.history_origin_after_window_start/
  )
  assert.equal(ui.button("actions.start"), undefined)

  await ui.click("flow.editScope")
  assert.match(currentStep() ?? "", /flow\.scope/)
  assert.match(
    document.getElementById("import-agent")?.textContent ?? "",
    /Native Agent/
  )
  assert.equal(
    document.querySelector('[title="History project"]')?.textContent,
    "History project"
  )
  assert.equal(field("import-from"), from)
  assert.equal(field("import-to"), to)
  assert.equal(ui.button("flow.days")?.getAttribute("aria-pressed"), "true")

  await ui.click("flow.back")
  assert.match(currentStep() ?? "", /flow\.connect/)
  assert.equal(field("import-langfuse-host"), "https://history.example")
  assert.equal(field("import-langfuse-public"), "test-public")
  assert.equal(field("import-langfuse-secret"), "test-secret")
  assert.equal(field("import-langfuse-rate"), "4.5")
  assert.equal(ui.button("flow.manual")?.getAttribute("aria-selected"), "true")
  assert.ok(ui.button("flow.retest"))
  await ui.input("import-langfuse-rate", "1.5")
  await ui.click("flow.next")
  assert.equal(field("import-from"), from)
  await ui.input("import-from", shortened)

  ui.observed.jobId = "revised-draft"
  ui.observed.blocked = false
  await ui.click("target.createCheck")
  await ui.click("actions.start")
  assert.match(ui.text(), /telemetryImport\.status\.queued/)
  assert.equal(field("import-langfuse-secret"), undefined)
  const creates = ui.requests.filter(
    ({ method, url }) => method === "POST" && url === base
  )
  assert.equal(creates.length, 2)
  assert.equal(creates[0].body?.rate_limit_rps, 4.5)
  assert.deepEqual(creates[1].body, {
    ...creates[0].body,
    window_from: new Date(shortened).toISOString(),
    rate_limit_rps: 1.5,
    replace_job_uuid: jobId,
  })
  for (const suffix of ["readiness", "test-connection"])
    assert.equal(
      ui.requests.filter(({ url }) => url.endsWith(`/${suffix}`)).length,
      1
    )
  assert.equal(
    ui.requests.some(
      ({ method, url }) => method === "POST" && url.endsWith("/cancel")
    ),
    false
  )
  assert.ok(
    ui.requests.some(({ url }) => url === `${base}/revised-draft/start`)
  )
  await ui.click("flow.new")
  assert.ok(ui.button("flow.checkEnv"))
})

test("replacing a draft uses replace_job_uuid atomically across edit scope, delayed check, started jobs, and tab reset", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")

  // Edit scope and create a replacement draft -> passes replace_job_uuid, no POST /cancel.
  await ui.click("flow.editScope")
  ui.observed.jobId = "revised-draft"
  ui.observed.blocked = false
  await ui.click("target.createCheck")
  const createRequests = () =>
    ui.requests.filter(({ method, url }) => method === "POST" && url === base)
  assert.equal(createRequests()[0].body?.replace_job_uuid, undefined)
  assert.equal(createRequests()[1].body?.replace_job_uuid, jobId)
  assert.equal(
    ui.requests.some(
      ({ method, url }) => method === "POST" && url.endsWith("/cancel")
    ),
    false
  )
  assert.equal(ui.observed.createdJobs.get(jobId)?.state, "cancelled")
  assert.equal(
    ui.client.getQueryState(["telemetry-import-job", "space-a", jobId])
      ?.isInvalidated,
    true
  )

  // Cross-tab started job (queued, then running): replacement passes replace_job_uuid,
  // sends no POST /cancel, leaves the started job untouched, and preflight blocks
  // with space_import_already_active while keeping the replacement in draft.
  for (const [startedState, nextId] of [
    ["queued", "third-draft"],
    ["running", "fourth-draft"],
  ] as const) {
    const activeId = ui.observed.jobId
    const activeJob = ui.observed.createdJobs.get(activeId)
    assert.ok(activeJob)
    ui.observed.createdJobs.set(activeId, { ...activeJob, state: startedState })
    await ui.click("flow.editScope")
    ui.observed.jobId = nextId
    await ui.click("target.createCheck")
    assert.equal(createRequests().at(-1)?.body?.replace_job_uuid, activeId)
    assert.equal(ui.observed.createdJobs.get(activeId)?.state, startedState)
    assert.equal(
      ui.requests.some(
        ({ method, url }) => method === "POST" && url.endsWith("/cancel")
      ),
      false
    )
    assert.match(
      ui.text(),
      /telemetryImport\.issues\.space_import_already_active/
    )
    assert.match(ui.text(), /telemetryImport\.status\.draft/)
    assert.equal(ui.button("actions.start"), undefined)
    // Finish the active job before the next case so the next check tests its own blocker/state.
    ui.observed.createdJobs.set(activeId, {
      ...activeJob,
      state: "completed",
      finished_at: finish,
    })
  }

  // Delayed /check (P2): leave setup for Import history after POST /telemetry-imports
  // returns 201 but BEFORE /check resolves -> superseded draft is already cancelled,
  // unchecked draft is not seeded into detail cache, and once /check resolves the
  // history list updates to Ready and opening B immediately shows Ready + Start import.
  await ui.click("flow.editScope")
  let releaseCheck: (() => void) | undefined
  ui.observed.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  ui.observed.jobId = "delayed-check-draft"
  const createButton = ui.button("target.createCheck")
  assert.ok(createButton)
  await act(async () => {
    createButton.click()
  })
  await ui.flushUntil(
    () => createRequests().at(-1)?.body?.replace_job_uuid === "fourth-draft"
  )
  await ui.flushUntil(() =>
    ui.requests.some(
      ({ method, url }) =>
        method === "POST" && url === `${base}/delayed-check-draft/check`
    )
  )
  assert.equal(ui.observed.createdJobs.get("fourth-draft")?.state, "cancelled")
  assert.equal(
    ui.client.getQueryData([
      "telemetry-import-job",
      "space-a",
      "delayed-check-draft",
    ]),
    undefined
  )

  await ui.click("flow.history")
  await ui.flushUntil(() => document.querySelectorAll("tbody tr").length === 5)
  const rows = [...document.querySelectorAll("tbody tr")].map(
    (row) => row.textContent ?? ""
  )
  // Order is newest first: delayed-check-draft (draft), fourth-draft (cancelled),
  // third-draft (completed), revised-draft (completed), job-a (cancelled).
  assert.match(rows[0], /telemetryImport\.status\.draft/)
  assert.match(rows[1], /telemetryImport\.status\.cancelled/)
  assert.match(rows[2], /telemetryImport\.status\.completed/)
  assert.match(rows[3], /telemetryImport\.status\.completed/)
  assert.match(rows[4], /telemetryImport\.status\.cancelled/)

  releaseCheck?.()
  ui.observed.checkGate = null
  await ui.flushUntil(() =>
    /telemetryImport\.status\.ready/.test(
      document.querySelectorAll("tbody tr")[0]?.textContent ?? ""
    )
  )
  // Staying on History: unmounted ImportTargetStep does not hijack navigation.
  assert.equal(document.querySelectorAll("tbody tr").length, 5)

  // Immediately open delayed-check-draft from Import history (no manual refresh,
  // within staleTime) -> shows Ready with Start import enabled.
  const firstInspect = document
    .querySelectorAll("tbody tr")[0]
    ?.querySelector<HTMLButtonElement>("button")
  assert.ok(firstInspect)
  await act(async () => firstInspect.click())
  await ui.flush()
  assert.match(ui.location(), /job=delayed-check-draft/)
  assert.match(ui.text(), /telemetryImport\.status\.ready/)
  assert.equal(ui.button("actions.start")?.disabled, false)

  // Starting a separate new import after leaving setup does NOT send replace_job_uuid.
  await ui.click("flow.new")
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  ui.observed.jobId = "fresh-draft"
  await ui.click("target.createCheck")
  assert.equal(createRequests().at(-1)?.body?.replace_job_uuid, undefined)
  assert.equal(ui.button("actions.start")?.disabled, false)
  assert.equal(
    ui.requests.some(
      ({ method, url }) => method === "POST" && url.endsWith("/cancel")
    ),
    false
  )
})

test("opening a delayed-check replacement before /check resolves fetches fresh detail and updates to ready", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")

  await ui.click("flow.editScope")
  ui.observed.blocked = false
  let releaseCheck: (() => void) | undefined
  ui.observed.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  ui.observed.jobId = "early-open-draft"
  const createButton = ui.button("target.createCheck")
  assert.ok(createButton)
  await act(async () => {
    createButton.click()
  })
  await ui.flushUntil(() =>
    ui.requests.some(
      ({ method, url }) =>
        method === "POST" && url === `${base}/early-open-draft/check`
    )
  )
  assert.equal(
    ui.client.getQueryData([
      "telemetry-import-job",
      "space-a",
      "early-open-draft",
    ]),
    undefined
  )

  await ui.click("flow.history")
  await ui.flushUntil(() => document.querySelectorAll("tbody tr").length === 2)
  const firstInspect = document
    .querySelectorAll("tbody tr")[0]
    ?.querySelector<HTMLButtonElement>("button")
  assert.ok(firstInspect)
  await act(async () => firstInspect.click())
  await ui.flushUntil(() => /telemetryImport\.status\.draft/.test(ui.text()))
  assert.ok(
    ui.requests.some(
      ({ method, url }) =>
        method === "GET" && url === `${base}/early-open-draft`
    )
  )
  assert.match(ui.location(), /job=early-open-draft/)
  assert.equal(ui.button("actions.start"), undefined)

  releaseCheck?.()
  ui.observed.checkGate = null
  await ui.flushUntil(() => ui.button("actions.start")?.disabled === false)
  assert.match(ui.text(), /telemetryImport\.status\.ready/)
})

for (const [action, expectedState] of [
  ["start", "queued"],
  ["cancel", "cancelled"],
] as const) {
  test(`late /check response does not roll back ${expectedState} status in Import details`, async (context) => {
    const ui = await fixture({ blocked: true })
    context.after(ui.close)
    await ui.click("flow.checkEnv")
    await ui.click("connect.test")
    await ui.click("flow.next")
    await ui.select("import-agent", "Native Agent")
    await ui.click("flow.days")
    await ui.click("target.createCheck")

    await ui.click("flow.editScope")
    ui.observed.blocked = false
    let releaseCheckResponse: (() => void) | undefined
    ui.observed.checkResponseGate = new Promise<void>((resolve) => {
      releaseCheckResponse = resolve
    })
    const draftId = `late-check-${expectedState}`
    ui.observed.jobId = draftId
    const createButton = ui.button("target.createCheck")
    assert.ok(createButton)
    await act(async () => {
      createButton.click()
    })
    await ui.flushUntil(
      () => ui.observed.createdJobs.get(draftId)?.state === "ready"
    )

    await ui.click("flow.history")
    await ui.flushUntil(
      () => document.querySelectorAll("tbody tr").length === 2
    )
    const firstInspect = document
      .querySelectorAll("tbody tr")[0]
      ?.querySelector<HTMLButtonElement>("button")
    assert.ok(firstInspect)
    await act(async () => firstInspect.click())
    await ui.flushUntil(() => ui.button("actions.start")?.disabled === false)
    assert.match(ui.text(), /telemetryImport\.status\.ready/)

    if (action === "start") {
      await ui.click("actions.start")
    } else {
      await ui.click("actions.cancel")
      const dialog = document.querySelector('[role="alertdialog"]')
      assert.ok(dialog)
      await ui.click("actions.cancel", dialog)
    }
    await ui.flushUntil(() =>
      new RegExp(`telemetryImport\\.status\\.${expectedState}`).test(ui.text())
    )
    assert.equal(ui.button("actions.start"), undefined)

    const detailGetsBefore = ui.requests.filter(
      ({ method, url }) => method === "GET" && url === `${base}/${draftId}`
    ).length
    ui.observed.checkResponseGate = null
    releaseCheckResponse?.()
    await ui.flushUntil(
      () =>
        ui.requests.filter(
          ({ method, url }) => method === "GET" && url === `${base}/${draftId}`
        ).length > detailGetsBefore
    )
    await ui.flush(20)

    assert.match(
      ui.text(),
      new RegExp(`telemetryImport\\.status\\.${expectedState}`)
    )
    assert.doesNotMatch(ui.text(), /telemetryImport\.status\.ready/)
    assert.equal(ui.button("actions.start"), undefined)
  })
}

test("late in-flight Draft detail GET released after /check does not overwrite Ready", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")

  await ui.click("flow.editScope")
  ui.observed.blocked = false
  let releaseCheck: (() => void) | undefined
  ui.observed.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  const draftId = "stale-detail-draft"
  ui.observed.jobId = draftId
  const createButton = ui.button("target.createCheck")
  assert.ok(createButton)
  await act(async () => {
    createButton.click()
  })
  await ui.flushUntil(() =>
    ui.requests.some(
      ({ method, url }) =>
        method === "POST" && url === `${base}/${draftId}/check`
    )
  )

  await ui.click("flow.history")
  await ui.flushUntil(() => document.querySelectorAll("tbody tr").length === 2)

  let releaseDetail: (() => void) | undefined
  ui.observed.detailResponseGate = new Promise<void>((resolve) => {
    releaseDetail = resolve
  })
  const firstInspect = document
    .querySelectorAll("tbody tr")[0]
    ?.querySelector<HTMLButtonElement>("button")
  assert.ok(firstInspect)
  await act(async () => firstInspect.click())
  await ui.flushUntil(() => ui.observed.detailResponseGate === null)
  assert.equal(
    ui.requests.filter(
      ({ method, url }) => method === "GET" && url === `${base}/${draftId}`
    ).length,
    1
  )

  // Deliver /check (Ready) first while the Draft GET is still held in flight.
  ui.observed.checkGate = null
  releaseCheck?.()
  await ui.flushUntil(
    () =>
      ui.observed.lastHeldDetailSignal?.aborted === true &&
      ui.requests.filter(
        ({ method, url }) => method === "GET" && url === `${base}/${draftId}`
      ).length === 2 &&
      ui.button("actions.start")?.disabled === false
  )
  assert.match(ui.text(), /telemetryImport\.status\.ready/)

  // Now release the held stale Draft GET response and verify Ready is preserved.
  releaseDetail?.()
  await ui.flush(20)
  assert.match(ui.text(), /telemetryImport\.status\.ready/)
  assert.doesNotMatch(ui.text(), /telemetryImport\.status\.draft/)
  assert.equal(ui.button("actions.start")?.disabled, false)
})

for (const [action, expectedState] of [
  ["start", "queued"],
  ["cancel", "cancelled"],
] as const) {
  test(`detail GET triggered by late /check during ${action} does not overwrite ${expectedState}`, async (context) => {
    const ui = await fixture({ blocked: true })
    context.after(ui.close)
    await ui.click("flow.checkEnv")
    await ui.click("connect.test")
    await ui.click("flow.next")
    await ui.select("import-agent", "Native Agent")
    await ui.click("flow.days")
    await ui.click("target.createCheck")

    await ui.click("flow.editScope")
    ui.observed.blocked = false
    let releaseCheckResponse: (() => void) | undefined
    ui.observed.checkResponseGate = new Promise<void>((resolve) => {
      releaseCheckResponse = resolve
    })
    const draftId = `inflight-check-during-${action}`
    ui.observed.jobId = draftId
    const createButton = ui.button("target.createCheck")
    assert.ok(createButton)
    await act(async () => {
      createButton.click()
    })
    await ui.flushUntil(
      () => ui.observed.createdJobs.get(draftId)?.state === "ready"
    )

    await ui.click("flow.history")
    await ui.flushUntil(
      () => document.querySelectorAll("tbody tr").length === 2
    )
    const firstInspect = document
      .querySelectorAll("tbody tr")[0]
      ?.querySelector<HTMLButtonElement>("button")
    assert.ok(firstInspect)
    await act(async () => firstInspect.click())
    await ui.flushUntil(() => ui.button("actions.start")?.disabled === false)
    assert.match(ui.text(), /telemetryImport\.status\.ready/)

    let releaseAction: (() => void) | undefined
    ui.observed.actionGate = new Promise<void>((resolve) => {
      releaseAction = resolve
    })
    if (action === "start") {
      await ui.click("actions.start")
    } else {
      await ui.click("actions.cancel")
      const dialog = document.querySelector('[role="alertdialog"]')
      assert.ok(dialog)
      await ui.click("actions.cancel", dialog)
    }
    await ui.flushUntil(() => ui.observed.actionGate === null)

    let releaseDetail: (() => void) | undefined
    ui.observed.detailResponseGate = new Promise<void>((resolve) => {
      releaseDetail = resolve
    })
    ui.observed.checkResponseGate = null
    releaseCheckResponse?.()
    await ui.flushUntil(() => ui.observed.detailResponseGate === null)

    releaseAction?.()
    await ui.flushUntil(
      () =>
        ui.observed.lastHeldDetailSignal?.aborted === true &&
        new RegExp(`telemetryImport\\.status\\.${expectedState}`).test(
          ui.text()
        )
    )
    assert.equal(ui.button("actions.start"), undefined)

    releaseDetail?.()
    await ui.flush(20)
    assert.match(
      ui.text(),
      new RegExp(`telemetryImport\\.status\\.${expectedState}`)
    )
    assert.doesNotMatch(ui.text(), /telemetryImport\.status\.ready/)
    assert.equal(ui.button("actions.start"), undefined)
  })
}

test("first-load Import history list GET held across /check updates to Ready automatically", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")

  await ui.click("flow.editScope")
  ui.observed.blocked = false
  let releaseCheck: (() => void) | undefined
  ui.observed.checkGate = new Promise<void>((resolve) => {
    releaseCheck = resolve
  })
  const draftId = "first-load-history-draft"
  ui.observed.jobId = draftId
  const createButton = ui.button("target.createCheck")
  assert.ok(createButton)
  await act(async () => {
    createButton.click()
  })
  await ui.flushUntil(() =>
    ui.requests.some(
      ({ method, url }) =>
        method === "POST" && url === `${base}/${draftId}/check`
    )
  )

  let releaseList: (() => void) | undefined
  ui.observed.listResponseGate = new Promise<void>((resolve) => {
    releaseList = resolve
  })
  await ui.click("flow.history")
  await ui.flushUntil(() => ui.observed.listResponseGate === null)
  const listGets = () =>
    ui.requests.filter(
      ({ method, url }) => method === "GET" && url.startsWith(`${base}?`)
    ).length
  assert.equal(listGets(), 1)

  ui.observed.checkGate = null
  releaseCheck?.()
  await ui.flushUntil(
    () =>
      ui.observed.lastHeldListSignal?.aborted === true &&
      listGets() === 2 &&
      /telemetryImport\.status\.ready/.test(
        document.querySelectorAll("tbody tr")[0]?.textContent ?? ""
      )
  )

  releaseList?.()
  await ui.flush(20)
  const firstRow = document.querySelectorAll("tbody tr")[0]?.textContent ?? ""
  assert.match(firstRow, /telemetryImport\.status\.ready/)
  assert.doesNotMatch(firstRow, /telemetryImport\.status\.draft/)
})

test("start conflict prompts for Check and lifecycle consequences are confirmed explicitly", async (context) => {
  const ui = await fixture({
    path: "/settings/telemetry-import?job=job-a",
    state: "ready",
    staleOnStart: true,
  })
  context.after(ui.close)
  await ui.flushUntil(() => !!ui.button("actions.start"))
  await ui.click("actions.start")
  assert.match(
    ui.text(),
    /telemetryImport\.issues\.telemetry_import_check_required/
  )
  assert.equal(ui.button("actions.start"), undefined)
  await ui.click("actions.check")
  await ui.click("actions.start")
  await ui.click("actions.pause")
  assert.match(ui.text(), /telemetryImport\.status\.paused/)
  await ui.click("actions.resume")
  assert.match(ui.text(), /telemetryImport\.status\.queued/)
  await ui.click("actions.cancel")
  assert.equal(
    ui.requests.filter((request) => request.url.endsWith("/cancel")).length,
    0
  )
  let dialog = document.querySelector('[role="alertdialog"]')
  assert.ok(dialog)
  assert.match(
    dialog.textContent ?? "",
    /telemetryImport\.confirm\.cancel\.body/
  )
  await ui.click("confirm.keep", dialog)
  await ui.click("actions.cancel")
  dialog = document.querySelector('[role="alertdialog"]')
  assert.ok(dialog)
  await ui.click("actions.cancel", dialog)
  assert.match(ui.text(), /telemetryImport\.status\.cancelled/)
  assert.equal(ui.button("actions.retry-failed"), undefined)
  await ui.click("actions.close")
  dialog = document.querySelector('[role="alertdialog"]')
  assert.ok(dialog)
  assert.match(
    dialog.textContent ?? "",
    /telemetryImport\.confirm\.close\.body/
  )
  await ui.click("actions.close", dialog)
  assert.match(ui.text(), /telemetryImport\.status\.closed/)
  assert.deepEqual(
    ui.requests
      .filter((request) => request.method === "POST")
      .map((request) => request.url.split("/").at(-1)),
    ["start", "check", "start", "pause", "resume", "cancel", "close"]
  )
})

async function pollingJob(context: TestContext, state: ImportJobState) {
  context.mock.timers.enable({
    apis: ["Date", "setInterval", "setTimeout"],
    now: Date.parse(start),
  })
  const ui = await fixture({ path: jobRoute, state })
  context.after(ui.close)
  const tick = async (ms: number) => {
    await act(async () => context.mock.timers.tick(ms))
    // Flush React Query's notifications after the request settles.
    await act(async () => context.mock.timers.tick(0))
  }
  const reads = () =>
    ui.requests.filter(({ url }) => url === `${base}/${jobId}`).length
  await tick(0)
  assert.ok(ui.button("jobs.refresh"))
  return { ui, tick, reads }
}

for (const [state, failure, automatic] of [
  ["queued", "network", true],
  ["running", 408, true],
  ["running", 429, true],
  ["running", 503, true],
  ["running", 403, false],
  ["running", 404, false],
] as const) {
  test(`${state} detail recovers ${automatic ? "automatically" : "on manual refresh"} after ${failure} failure`, async (context) => {
    const { ui, tick, reads } = await pollingJob(context, state)
    const warning = "telemetryImport.jobs.refreshFailed"

    ui.observed.detailFailure = failure
    await tick(importRefreshInterval)
    await tick(1_000)
    await tick(2_000)
    assert.ok(ui.text().includes(warning))
    assert.ok(ui.text().includes(`telemetryImport.status.${state}`))
    assert.equal(reads(), 4) // Initial load, failed poll and two retries.

    ui.observed.detailFailure = undefined
    ui.observed.state = "completed"
    await tick(importRefreshInterval)
    assert.equal(reads(), automatic ? 5 : 4)
    if (!automatic) {
      await act(async () => ui.button("jobs.refresh")?.click())
      await tick(0)
    }
    assert.ok(ui.text().includes("telemetryImport.status.completed"))
    assert.ok(!ui.text().includes(warning))
    await tick(importRefreshInterval)
    assert.equal(reads(), 5)
  })
}

for (const status of [429, 503]) {
  test(`detail respects Retry-After on ${status} for both retries and the next poll`, async (context) => {
    const { ui, tick, reads } = await pollingJob(context, "running")
    ui.observed.detailFailure = status
    const failAfter = async (ms: number) => {
      ui.observed.detailRetryAfter =
        status === 429 ? "60" : new Date(Date.now() + ms + 60_000).toUTCString()
      await tick(ms)
    }
    await failAfter(importRefreshInterval)
    for (const count of [2, 3]) {
      await tick(59_999)
      assert.equal(reads(), count)
      await failAfter(1)
    }
    assert.ok(ui.text().includes("telemetryImport.jobs.refreshFailed"))
    ui.observed.detailFailure = undefined
    await tick(59_999)
    assert.equal(reads(), 4)
    await tick(1)
    assert.equal(reads(), 5)
    assert.ok(!ui.text().includes("telemetryImport.jobs.refreshFailed"))
    ui.observed.state = "completed"
    await tick(importRefreshInterval)
    assert.ok(ui.text().includes("telemetryImport.status.completed"))
    await tick(importRefreshInterval)
    assert.equal(reads(), 6)
  })
}

test("active detail polls and offers retry only when a failed delivery is eligible", async (context) => {
  const ui = await fixture({
    path: "/settings/telemetry-import?job=job-a",
    state: "running",
  })
  context.after(ui.close)
  await ui.flush()
  ui.observed.state = "completed_with_errors"
  await ui.flush(4200)
  await ui.flush()
  assert.equal(
    ui.requests.filter((request) => request.url === `${base}/${jobId}`).length,
    2
  )
  assert.match(ui.text(), /telemetryImport\.status\.completed_with_errors/)
  await ui.click("actions.retry-failed")
  assert.match(ui.text(), /telemetryImport\.status\.queued/)
  assert.equal(
    ui.requests.filter((request) => request.url.endsWith("/retry-failed"))
      .length,
    1
  )
})

for (const screen of [
  "settings",
  "onboarding",
  "dashboard",
  "notice",
] as const) {
  test(`${screen} shows its import entry only to an admin`, async () => {
    for (const role of [1, 2, 3]) {
      const ui = await fixture({ screen, role, personal: role === 1 })
      try {
        await ui.flush()
        const href = ui.link()?.getAttribute("href")
        assert.equal(
          href,
          role === 1
            ? `/settings/telemetry-import?spaceId=space-a${screen === "settings" ? "" : "&source=langfuse"}`
            : undefined
        )
        assert.equal(
          ui.requests.some((request) =>
            request.url.includes("/telemetry-imports")
          ),
          false
        )
      } finally {
        await ui.close()
      }
    }
  })
}

test("Team Space admin sees the settings entry", async (context) => {
  const ui = await fixture({ screen: "settings" })
  context.after(ui.close)
  await ui.flush()
  assert.equal(
    ui.link()?.getAttribute("href"),
    "/settings/telemetry-import?spaceId=space-a"
  )
})

test("Langfuse onboarding waits for verification before showing the admin shortcut", async (context) => {
  const ui = await fixture({ screen: "onboarding", verified: false })
  context.after(ui.close)
  assert.equal(ui.link(), null)
})

test("browser Back returns from job detail to import history and then to new import", async (context) => {
  const ui = await fixture({ state: "ready" })
  context.after(ui.close)
  assert.equal(ui.location(), "/settings/telemetry-import")
  await ui.click("flow.history")
  assert.equal(ui.location(), "/settings/telemetry-import?view=history")
  await ui.openJob()
  assert.equal(
    ui.location(),
    `/settings/telemetry-import?view=history&job=${jobId}`
  )
  await ui.flushUntil(() => ui.button("actions.start")?.disabled === false)

  await ui.goBack()
  assert.equal(ui.location(), "/settings/telemetry-import?view=history")
  assert.ok(ui.button("jobs.inspectProject"))

  await ui.goBack()
  assert.equal(ui.location(), "/settings/telemetry-import")
  assert.ok(ui.button("flow.checkEnv"))
})

test("step 1 validates rate limit inline and disables Next until valid", async (context) => {
  const ui = await fixture()
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  assert.equal(ui.button("flow.next")?.disabled, false)

  const rateInput = () =>
    document.querySelector<HTMLInputElement>("#import-langfuse-rate")!
  const errorNode = () => document.querySelector("#import-langfuse-rate-error")

  for (const invalid of ["0", "", "-1", "0.05"]) {
    await ui.input("import-langfuse-rate", invalid)
    assert.equal(ui.button("flow.next")?.disabled, true)
    assert.equal(rateInput().getAttribute("aria-invalid"), "true")
    assert.equal(
      errorNode()?.textContent,
      "telemetryImport.issues.invalid_rate_limit"
    )
    assert.equal(rateInput().closest("details")?.open, true)
  }

  await ui.input("import-langfuse-rate", "0.1")
  assert.equal(ui.button("flow.next")?.disabled, false)
  assert.equal(rateInput().getAttribute("aria-invalid"), null)
  assert.equal(errorNode(), null)
  await ui.click("flow.next")
  assert.ok(document.querySelector("#import-from"))
})

test("switching to import history clears in-memory manual credentials", async (context) => {
  const ui = await fixture()
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("flow.manual")
  await ui.input("import-langfuse-secret", "manual-secret")
  assert.equal(
    document.querySelector<HTMLInputElement>("#import-langfuse-secret")?.value,
    "manual-secret"
  )

  await ui.click("flow.history")
  assert.equal(document.querySelector("#import-langfuse-secret"), null)
  await ui.click("flow.new")
  assert.ok(ui.button("flow.checkEnv"))
  assert.equal(document.querySelector("#import-langfuse-secret"), null)
})

test("attempting to collapse Advanced settings with an invalid rate does not collapse on first valid digit", async (context) => {
  const ui = await fixture()
  context.after(ui.close)
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")

  const summary = [...document.querySelectorAll("summary")].find((el) =>
    el.textContent?.includes("telemetryImport.connect.advanced")
  )
  assert.ok(summary)
  const details = summary.closest("details")
  assert.ok(details)
  const rateInput = () =>
    document.querySelector<HTMLInputElement>("#import-langfuse-rate")!

  // Open Advanced settings, clear rate, then attempt to collapse.
  await act(async () => summary.click())
  assert.equal(details.open, true)
  await ui.input("import-langfuse-rate", "")
  assert.equal(ui.button("flow.next")?.disabled, true)

  await act(async () => summary.click())
  assert.equal(details.open, true)
  assert.equal(ui.button("flow.next")?.disabled, true)

  // Refocus and enter "1.5" sequentially ("1" flips rateValid -> true).
  await act(async () => rateInput().focus())
  assert.equal(document.activeElement, rateInput())
  await ui.input("import-langfuse-rate", "1")
  assert.equal(details.open, true)
  assert.equal(document.activeElement, rateInput())
  await ui.input("import-langfuse-rate", "1.5")
  assert.equal(details.open, true)
  assert.equal(rateInput().value, "1.5")
  assert.equal(document.activeElement, rateInput())
  assert.equal(ui.button("flow.next")?.disabled, false)

  // Once valid, clicking summary collapses normally.
  await act(async () => summary.click())
  assert.equal(details.open, false)

  // Continue to Step 2 and verify rate_limit_rps: 1.5 is submitted.
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")
  const create = ui.requests.find(
    ({ method, url }) => method === "POST" && url === base
  )
  assert.equal(create?.body?.rate_limit_rps, 1.5)
})

test("leaving setup to Import history clears stale Step 3 confirmation before Browser Back", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)

  // Manual connection -> Step 2 -> Step 3 (blocked draft offering Edit scope).
  await ui.click("flow.checkEnv")
  await ui.click("flow.manual")
  await ui.input("import-langfuse-host", "https://history.example")
  await ui.input("import-langfuse-public", "test-public")
  await ui.input("import-langfuse-secret", "test-secret")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")
  assert.equal(
    ui.location(),
    `/settings/telemetry-import?job=${jobId}&view=history`
  )
  assert.ok(ui.button("flow.editScope"))

  // Edit scope returns to Step 2 while setup is still mounted.
  await ui.click("flow.editScope")
  assert.equal(ui.location(), "/settings/telemetry-import")
  assert.ok(document.querySelector("#import-from"))

  // Switch to Import history, unmounting setup and clearing manual secrets.
  await ui.click("flow.history")
  assert.equal(ui.location(), "/settings/telemetry-import?view=history")
  assert.equal(document.querySelector("#import-langfuse-secret"), null)

  // Browser Back #1 -> fresh Step 1; Browser Back #2 -> job detail without Edit scope.
  await ui.goBack()
  assert.equal(ui.location(), "/settings/telemetry-import")
  assert.ok(ui.button("flow.checkEnv"))
  assert.equal(document.querySelector("#import-langfuse-secret"), null)

  await ui.goBack()
  assert.equal(
    ui.location(),
    `/settings/telemetry-import?job=${jobId}&view=history`
  )
  assert.equal(ui.button("flow.editScope"), undefined)
  assert.equal(
    document.querySelector("h1")?.textContent,
    "telemetryImport.flow.detail"
  )
  assert.equal(document.querySelectorAll('[aria-current="step"]').length, 0)
  assert.ok(ui.button("flow.new"))
  assert.equal(document.querySelector("#import-langfuse-secret"), null)
})

test("leaving setup via Browser Back to Import history clears stale Step 3 confirmation on Forward", async (context) => {
  const ui = await fixture({
    blocked: true,
    path: "/settings/telemetry-import?view=history",
  })
  context.after(ui.close)

  await ui.click("flow.new")
  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  await ui.click("target.createCheck")
  assert.ok(ui.button("flow.editScope"))

  // Back #1 -> Step 2 (setup still mounted), Back #2 -> Import history (setup unmounts).
  await ui.goBack()
  assert.ok(document.querySelector("#import-from"))
  await ui.goBack()
  assert.equal(ui.location(), "/settings/telemetry-import?view=history")

  // Forward twice -> job detail must NOT offer Edit scope.
  await ui.goForward()
  assert.ok(ui.button("flow.checkEnv"))
  await ui.goForward()
  assert.equal(
    ui.location(),
    `/settings/telemetry-import?job=${jobId}&view=history`
  )
  assert.equal(ui.button("flow.editScope"), undefined)
  assert.equal(
    document.querySelector("h1")?.textContent,
    "telemetryImport.flow.detail"
  )
})

test("retainDateTimeInputStep preserves active precision across leading-zero and empty edits and widens when needed", () => {
  assert.equal(retainDateTimeInputStep("1", "2026-12-11T01:23:00"), "1")
  assert.equal(retainDateTimeInputStep("1", "2026-12-11T01:23"), "1")
  assert.equal(retainDateTimeInputStep("1", ""), "1")
  assert.equal(retainDateTimeInputStep("1", "2026-12-11T01:23:15.345"), "0.001")

  assert.equal(
    retainDateTimeInputStep("0.001", "2026-12-11T01:23:15.000"),
    "0.001"
  )
  assert.equal(retainDateTimeInputStep("0.001", "2026-12-11T01:23:15"), "0.001")
  assert.equal(retainDateTimeInputStep("0.001", "2026-12-11T01:23"), "0.001")
  assert.equal(retainDateTimeInputStep("0.001", ""), "0.001")

  assert.equal(
    retainDateTimeInputStep(undefined, "2026-12-11T01:23"),
    undefined
  )
  assert.equal(retainDateTimeInputStep(undefined, "2026-12-11T01:23:05"), "1")
  assert.equal(
    retainDateTimeInputStep(undefined, "2026-12-11T01:23:15.056"),
    "0.001"
  )
})

test("step 2 retains datetime input precision across leading-zero edits and resets on presets", async (context) => {
  const previousTZ = process.env.TZ
  process.env.TZ = "UTC"
  context.after(() => {
    if (previousTZ === undefined) delete process.env.TZ
    else process.env.TZ = previousTZ
  })
  const ui = await fixture({ cutoverTimestamp: "2026-12-11T01:23:15.345Z" })
  context.after(ui.close)

  await ui.click("flow.checkEnv")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.cut")

  const toInput = () => document.querySelector<HTMLInputElement>("#import-to")!
  assert.equal(toInput().value, "2026-12-11T01:23:15.345")
  assert.equal(toInput().getAttribute("step"), "0.001")

  // Intermediate zero / incomplete values during editing must not drop step="0.001".
  await ui.input("import-to", "2026-12-11T01:23:15")
  assert.equal(toInput().getAttribute("step"), "0.001")
  await ui.input("import-to", "")
  assert.equal(toInput().getAttribute("step"), "0.001")
  await ui.input("import-to", "2026-12-11T01:23:15.056")
  assert.equal(toInput().getAttribute("step"), "0.001")

  await ui.input("import-from", "2026-12-10T01:23")
  await ui.click("target.createCheck")
  const create = ui.requests.find(
    ({ method, url }) => method === "POST" && url === base
  )
  assert.equal(create?.body?.window_to, "2026-12-11T01:23:15.056Z")

  // Returning to Step 2 and choosing a preset resets precision back to minute-level.
  await ui.click("flow.editScope")
  await ui.click("flow.days")
  assert.equal(toInput().getAttribute("step"), null)
  assert.equal(
    document
      .querySelector<HTMLInputElement>("#import-from")
      ?.getAttribute("step"),
    null
  )
})

test("Edit scope reopens Step 2 directly after Browser Back, Wizard Back to Step 1, and Browser Forward", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)

  // Reach Step 3 with a manual connection.
  await ui.click("flow.checkEnv")
  await ui.click("flow.manual")
  await ui.input("import-langfuse-host", "https://history.example")
  await ui.input("import-langfuse-public", "test-public")
  await ui.input("import-langfuse-secret", "test-secret")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  const originalFrom =
    document.querySelector<HTMLInputElement>("#import-from")?.value
  const originalTo =
    document.querySelector<HTMLInputElement>("#import-to")?.value
  assert.ok(originalFrom && originalTo)

  await ui.click("target.createCheck")
  assert.equal(
    ui.location(),
    `/settings/telemetry-import?job=${jobId}&view=history`
  )
  assert.ok(ui.button("flow.editScope"))

  // Browser Back -> Step 2, then Wizard Back -> Step 1.
  await ui.goBack()
  assert.equal(ui.location(), "/settings/telemetry-import")
  assert.equal(
    document.querySelector("#import-from")?.closest("[hidden]"),
    null
  )
  await ui.click("flow.back")
  assert.equal(
    document.querySelector("#import-langfuse-host")?.closest("[hidden]"),
    null
  )
  assert.notEqual(
    document.querySelector("#import-from")?.closest("[hidden]"),
    null
  )
  assert.match(
    document.querySelector('[aria-current="step"]')?.textContent ?? "",
    /telemetryImport\.flow\.connect/
  )

  // Browser Forward -> Step 3 without changing anything, then Edit scope -> Step 2 directly.
  await ui.goForward()
  assert.equal(
    ui.location(),
    `/settings/telemetry-import?job=${jobId}&view=history`
  )
  assert.ok(ui.button("flow.editScope"))

  await ui.click("flow.editScope")
  assert.equal(ui.location(), "/settings/telemetry-import")
  assert.equal(
    document.querySelector("#import-from")?.closest("[hidden]"),
    null
  )
  assert.notEqual(
    document.querySelector("#import-langfuse-host")?.closest("[hidden]"),
    null
  )
  assert.match(
    document.querySelector('[aria-current="step"]')?.textContent ?? "",
    /telemetryImport\.flow\.scope/
  )
  assert.equal(
    document.querySelector<HTMLInputElement>("#import-from")?.value,
    originalFrom
  )
  assert.equal(
    document.querySelector<HTMLInputElement>("#import-to")?.value,
    originalTo
  )
})

test("Edit scope stays on Step 1 when connection or rate was invalidated before Browser Forward", async (context) => {
  const ui = await fixture({ blocked: true })
  context.after(ui.close)

  await ui.click("flow.checkEnv")
  await ui.click("flow.manual")
  await ui.input("import-langfuse-host", "https://history.example")
  await ui.input("import-langfuse-public", "test-public")
  await ui.input("import-langfuse-secret", "test-secret")
  await ui.click("connect.test")
  await ui.click("flow.next")
  await ui.select("import-agent", "Native Agent")
  await ui.click("flow.days")
  const originalFrom =
    document.querySelector<HTMLInputElement>("#import-from")?.value
  await ui.click("target.createCheck")

  // Invalidate Step 1 rate before returning to Step 3 via Browser Forward.
  await ui.goBack()
  await ui.click("flow.back")
  await ui.input("import-langfuse-rate", "0")
  assert.equal(ui.button("flow.next")?.disabled, true)

  await ui.goForward()
  assert.ok(ui.button("flow.editScope"))
  await ui.click("flow.editScope")
  assert.equal(ui.location(), "/settings/telemetry-import")
  assert.equal(
    document.querySelector("#import-langfuse-host")?.closest("[hidden]"),
    null
  )
  assert.notEqual(
    document.querySelector("#import-from")?.closest("[hidden]"),
    null
  )
  assert.match(
    document.querySelector('[aria-current="step"]')?.textContent ?? "",
    /telemetryImport\.flow\.connect/
  )
  assert.equal(
    document.querySelector("#import-langfuse-rate-error")?.textContent,
    "telemetryImport.issues.invalid_rate_limit"
  )

  // Fixing the rate lets Edit scope reopen Step 2 directly with the range intact.
  await ui.input("import-langfuse-rate", "2")
  await ui.goBack()
  assert.ok(ui.button("flow.editScope"))
  await ui.click("flow.editScope")
  assert.equal(
    document.querySelector("#import-from")?.closest("[hidden]"),
    null
  )
  assert.equal(
    document.querySelector<HTMLInputElement>("#import-from")?.value,
    originalFrom
  )

  // Invalidating the manual connection before returning to Step 3 keeps Edit scope on Step 1.
  await ui.click("flow.back")
  await ui.input("import-langfuse-secret", "changed-secret")
  await ui.goBack()
  assert.ok(ui.button("flow.editScope"))
  await ui.click("flow.editScope")
  assert.equal(
    document.querySelector("#import-langfuse-host")?.closest("[hidden]"),
    null
  )
  assert.equal(document.querySelector("#import-from"), null)
  assert.match(
    document.querySelector('[aria-current="step"]')?.textContent ?? "",
    /telemetryImport\.flow\.connect/
  )
})
