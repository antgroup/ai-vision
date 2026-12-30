import type { Page, Route } from "@playwright/test"
import type {
  ImportJobDetail,
  ImportJobState,
  ImportJobSummary,
  ImportReadiness,
  ImportReport,
  PreflightResult,
  VerifiedTrace,
  VerifiedTraces,
} from "../../src/features/telemetry-import/types"
import { guideFixture, type FixtureState } from "./productGuide.fixtures"
import { mcpPage, prepare } from "./traceLabs.fixtures"

const spaceId = "space-a"
const agent = "Codex"
const agentUuid = "agent"
const jobId = "a317c267-2d6b-4d50-8139-ceb36cd87953"
const project = "Checkout history"
const host = "https://history.example"
const from = "2026-12-10T00:00:00.000Z"
const stageEdge = "2026-12-10T12:00:00.000Z"
const to = "2026-12-11T00:00:00.000Z"
const now = "2026-12-13T12:00:00.000Z"
const expiredAt = "2027-01-12T12:00:00.000Z"
const scoped = { spaceId, agent, agent_uuid: agentUuid }
const traceScope = { ...scoped, source_system: "signoz" }
const pagePath = "/settings/telemetry-import"
const wizard = `${pagePath}?spaceId=${spaceId}&source=langfuse`
const jobPath = `${pagePath}?spaceId=${spaceId}&job=${jobId}`
const importApi = `/api/v1/spaces/${spaceId}/telemetry-imports`
const nativeApi = `/api/v1/spaces/${spaceId}/signoz`
const namespace = {
  source_type: "langfuse",
  canonical_source_origin: host,
  source_project_id: "checkout-project",
  target_agent_uuid: agentUuid,
}
const memory = {
  limit_bytes: 4_294_967_296,
  used_bytes: 1_073_741_824,
  available_bytes: 3_221_225_472,
  pressure: false,
}
const preflight: PreflightResult = {
  passed: true,
  blocking_errors: [],
  warnings: [
    "memory_pressure",
    "media_references_stay_external",
    "overlapping_source_window",
  ],
  estimate: {
    estimated_traces: 42,
    estimated_raw_bytes: 2_097_152,
    estimated_duration_seconds: 65,
    media_references_detected: true,
  },
  memory_headroom: memory,
  checked_at: now,
}
const failingId = "cf71e431dda54c4483f626e135297c14"
const instantId = "35fbd94e127a4c8280ceaec3b357198c"
const stageId = "82d67b60998047aaa9b47ad923ae93cf"
const newerId = "f8a46dc89156467d913e9ca420879281"
const rawSession = " Checkout/会話 #7 "
const mappedSession =
  "imp1-a52d5d1ee035fe10c0411e00b963974c810f3e56ec73247a3bec12161a21507b"

function verifiedTrace(
  id: string,
  start: string,
  end: string,
  expectedSpans = 1
): VerifiedTrace {
  const startMs = Date.parse(start)
  const endMs = Date.parse(end)
  return {
    mapped_trace_id: id,
    mapped_session_id: id === failingId ? mappedSession : null,
    navigation_from_ms: startMs,
    navigation_to_ms: endMs + 1,
    observed_start_ns: startMs * 1_000_000,
    observed_end_ns: endMs * 1_000_000,
    expected_span_count: expectedSpans,
    source_completeness: id === failingId ? "missing_parent" : "complete",
    incomplete_source_warning: id === failingId,
    verified_at: now,
  }
}

const failing = verifiedTrace(
  failingId,
  "2026-12-10T23:59:55.000Z",
  "2026-12-11T00:00:08.000Z",
  3
)
const instant = verifiedTrace(
  instantId,
  "2026-12-10T02:05:01.321Z",
  "2026-12-10T02:05:01.321Z"
)
const crossesStage = verifiedTrace(
  stageId,
  "2026-12-10T11:59:57.000Z",
  "2026-12-10T12:00:13.000Z"
)
const newer = verifiedTrace(
  newerId,
  "2026-12-11T03:07:00.000Z",
  "2026-12-11T03:07:02.000Z"
)

const ok = (route: Route, data: unknown) =>
  route.fulfill({ json: { code: 0, message: "success", data } })
const error = (
  route: Route,
  status: number,
  key: string,
  data: Record<string, unknown> = {}
) =>
  route.fulfill({
    status,
    json: { code: status, message: key, error_code: key, data },
  })

function timeBounds(row: VerifiedTrace) {
  return {
    from: new Date(row.navigation_from_ms).toISOString(),
    to: new Date(row.navigation_to_ms).toISOString(),
  }
}

type Journal = VerifiedTraces["status"] | "expired"

async function fixture(
  page: Page,
  {
    role = 1,
    personal = false,
    locale = "en-US",
    dark = false,
    state = "draft",
    journal = "pending_verification",
    saved = true,
    enabled = true,
    useClock = false,
  }: {
    role?: number
    personal?: boolean
    locale?: "en-US" | "zh-CN" | "ja-JP"
    dark?: boolean
    state?: ImportJobState
    journal?: Journal
    saved?: boolean
    enabled?: boolean
    useClock?: boolean
  } = {}
) {
  await prepare(page, locale)
  await page.addInitScript((dark) => {
    localStorage.setItem("theme", dark ? "dark" : "light")
  }, dark)
  const time = new Date(journal === "expired" ? "2027-01-13T12:00:00Z" : now)
  if (useClock) await page.clock.install({ time })
  else await page.clock.setFixedTime(time)
  await mcpPage(page, {
    navigate: false,
    routeAcrossPages: true,
    spaceRole: role,
    spaceType: personal ? 1 : 2,
    spacePermissions:
      role === 1
        ? ["telemetry_history_import.manage", "diagnosis.execute"]
        : [],
  })

  const imports: { method: string; url: URL; body: unknown }[] = []
  const native: { url: URL; body: unknown }[] = []
  const unexpected: string[] = []
  const requestURLs: URL[] = []
  const controls = {
    jobId,
    state,
    enabled,
    journal: journal as Journal,
    saved,
    blocked: false,
    detail: {} as Partial<ImportJobDetail>,
    listSnapshot: undefined as ImportJobSummary | undefined,
    eligibleAgents: [
      { uuid: agentUuid, name: "Codex", agent_product: agent, status: 1 },
    ] as NonNullable<ImportReadiness["eligible_agents"]>,
    sessionFilter: mappedSession,
    sessionMatches: [failing] as VerifiedTrace[],
    connectionError: undefined as { status: number; key: string } | undefined,
    sourceConnection:
      "space_datasource" as ImportJobDetail["credential_source"],
    failCancelIds: new Set<string>(),
    createdJobs: new Map<string, ImportJobDetail>(),
    checkGate: null as Promise<void> | null,
    checkResponseGate: null as Promise<void> | null,
    actionGate: null as Promise<void> | null,
    detailResponseGate: null as Promise<void> | null,
    listResponseGate: null as Promise<void> | null,
  }
  const readiness = (): ImportReadiness => ({
    enabled: controls.enabled,
    supported_sources: ["langfuse"],
    supported_api_generations: { langfuse: ["legacy"] },
    worker_mode: "embedded",
    worker_mode_supported: true,
    backend_replicas: 1,
    single_replica_supported: true,
    wake_path: "/tmp/import-wake",
    wake_path_writable: true,
    job_limits: {
      max_window_days: 30,
      max_traces: 10_000,
      max_running: 1,
      write_rate_limit_rps: 5,
    },
    memory_headroom: memory,
    history_origin: {
      start: "2026-11-01T00:00:00.000Z",
      future_skew_seconds: 0,
      max_windows: 50,
      required_windows: 2,
      valid: true,
      error_key: null,
    },
    reusable_datasources: [
      {
        id: 42,
        source_type: "langfuse",
        name: "Saved Langfuse",
        host,
        is_default: true,
      },
    ],
    eligible_agents: controls.eligibleAgents,
  })
  const activeImportStates = new Set<ImportJobState>([
    "queued",
    "running",
    "pausing",
    "cancelling",
    "paused",
  ])
  const hasOtherActiveJob = (targetId: string) =>
    [...controls.createdJobs.values()].some(
      (item) => item.uuid !== targetId && activeImportStates.has(item.state)
    )
  function job(): ImportJobDetail {
    const hasVerified =
      controls.journal === "verified_available" ||
      controls.journal === "expired"
    const failed = ["completed_with_errors", "failed", "closed"].includes(
      controls.state
    )
    const alreadyPresent = controls.journal === "unchanged_only" ? 2 : 0
    const blockingErrors = [
      ...(controls.blocked ? ["history_origin_after_window_start"] : []),
      ...(hasOtherActiveJob(controls.jobId)
        ? ["space_import_already_active"]
        : []),
    ]
    return {
      uuid: controls.jobId,
      space_uuid: spaceId,
      target_agent_uuid: agentUuid,
      target_agent_product: agent,
      source_type: "langfuse",
      source_host: host,
      source_project_id: namespace.source_project_id,
      source_project_name: project,
      source_namespace: namespace,
      credential_source: controls.sourceConnection,
      source_datasource_id:
        controls.sourceConnection === "space_datasource" ? 42 : null,
      source_config: { api_generation: "legacy", scores_api_generation: "v2" },
      window_from: from,
      window_to: to,
      rate_limit_rps: 5,
      mapping_version: 1,
      id_scheme: 1,
      state: controls.state,
      counters: { discovered: 42, fetched: 19, verified: hasVerified ? 1 : 0 },
      last_error_code: "",
      gmt_create: now,
      gmt_modified: now,
      finished_at: failed || controls.state === "completed" ? now : null,
      closed_at: controls.state === "closed" ? now : null,
      heartbeat_at: controls.state === "running" ? now : null,
      journal_pruned_at: null,
      preflight_result: blockingErrors.length
        ? {
            ...preflight,
            passed: false,
            blocking_errors: blockingErrors,
            estimate: null,
          }
        : preflight,
      stages: [
        {
          id: 1,
          stage_from: from,
          stage_to: stageEdge,
          state: "completed",
          discovered_count: 19,
          fetched_count: 19,
          verified_count: hasVerified ? 1 : 0,
          failed_count: 0,
        },
        {
          id: 2,
          stage_from: stageEdge,
          stage_to: to,
          state: "fetching",
          discovered_count: 23,
          fetched_count: 3,
          verified_count: 0,
          failed_count: 0,
        },
      ],
      delivery_breakdown: {
        ...(hasVerified ? { verified: 1 } : {}),
        ...(failed ? { source_failed: 1 } : {}),
        ...(alreadyPresent ? { already_present: alreadyPresent } : {}),
        ...(controls.state === "running" ? { accepted_unverified: 3 } : {}),
      },
      source_completeness_breakdown: hasVerified ? { missing_parent: 1 } : {},
      ...controls.detail,
    }
  }
  function report(): ImportReport {
    const detail = job()
    return {
      job_uuid: controls.jobId,
      space_uuid: spaceId,
      target_agent_uuid: agentUuid,
      source_type: "langfuse",
      source_namespace: namespace,
      mapping_version: 1,
      id_scheme: 1,
      job_state: detail.state,
      execution_outcome:
        detail.state === "closed"
          ? "completed_with_errors"
          : detail.state === "completed" ||
              detail.state === "failed" ||
              detail.state === "completed_with_errors" ||
              detail.state === "cancelled"
            ? detail.state
            : null,
      window: { from, to },
      started_at: now,
      finished_at: detail.finished_at,
      closed_at: detail.closed_at,
      aivision_version: "0.8.0",
      job_settings: { rate_limit_rps: 5, api_generation: "legacy" },
      counts: {
        discovered_traces: 42,
        fetched_traces: 19,
        verified: detail.delivery_breakdown.verified ?? 0,
        non_success: detail.delivery_breakdown.source_failed ?? 0,
      },
      delivery: detail.delivery_breakdown,
      source_completeness: detail.source_completeness_breakdown,
      verified_totals: {
        traces: detail.delivery_breakdown.verified ?? 0,
        spans: detail.delivery_breakdown.verified ? 3 : 0,
        known_usage: { input: 0, output: null, total: null },
        usage_coverage: {
          billable_calls: 1,
          known_calls: 0,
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
        backoff_events: 0,
        by_stage: {},
      },
      anomalies: { end_time_missing: 1 },
      left_behind: { scores_left_behind: 4, window_bounded: true },
      non_success_source_trace_ids: {
        source_failed: {
          count: 1,
          source_trace_ids: ["source-checkout-timeout"],
          truncated: false,
        },
      },
      non_success_id_cap: 100,
      non_success_ids_truncated: false,
    }
  }
  const steps = new Map<string, { from: ImportJobState; to: ImportJobState }>([
    ["start", { from: "ready", to: "queued" }],
    ["pause", { from: "queued", to: "paused" }],
    ["resume", { from: "paused", to: "queued" }],
    ["cancel", { from: "queued", to: "cancelled" }],
    ["retry-failed", { from: "completed_with_errors", to: "queued" }],
    ["close", { from: "completed_with_errors", to: "closed" }],
  ])

  await page.route(/\/telemetry-imports(?:[/?]|$)/, async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const method = request.method()
    const body = request.postData() ? request.postDataJSON() : undefined
    imports.push({ method, url, body })
    if (role !== 1) return error(route, 403, "permission_denied")
    const endpoint = url.pathname.replace(importApi, "")
    if (method === "GET" && endpoint === "/readiness")
      return ok(route, readiness())
    if (method === "POST" && endpoint === "/test-connection") {
      return controls.connectionError
        ? error(
            route,
            controls.connectionError.status,
            controls.connectionError.key
          )
        : ok(route, {
            canonical_origin: host,
            api_generation: "legacy",
            scores_api_generation: "v2",
            rtt_ms: 24,
            projects: [{ id: namespace.source_project_id, name: project }],
          })
    }
    if (method === "GET" && endpoint === "") {
      const payload =
        controls.createdJobs.size > 0 && !controls.listSnapshot
          ? (() => {
              const items = [...controls.createdJobs.values()]
                .reverse()
                .map((item) => {
                  const summary: Partial<ImportJobDetail> = { ...item }
                  delete summary.delivery_breakdown
                  return summary
                })
              return { items, total: items.length }
            })()
          : (() => {
              const summary: Partial<ImportJobDetail> = {
                ...(controls.listSnapshot ?? job()),
              }
              delete summary.delivery_breakdown
              return {
                items: controls.saved ? [summary] : [],
                total: Number(controls.saved),
              }
            })()
      const gate = controls.listResponseGate
      if (gate) {
        controls.listResponseGate = null
        await gate
        await ok(route, payload).catch(() => undefined)
        return
      }
      return ok(route, payload)
    }
    if (method === "POST" && endpoint === "") {
      controls.saved = true
      controls.state = "draft"
      controls.sourceConnection = body.use_space_datasource
        ? "space_datasource"
        : "manual"
      const created: ImportJobDetail = {
        ...job(),
        preflight_result: {},
      }
      const replaceId =
        typeof body?.replace_job_uuid === "string"
          ? body.replace_job_uuid
          : undefined
      if (replaceId && replaceId !== created.uuid) {
        const previous = controls.createdJobs.get(replaceId)
        if (
          previous &&
          (previous.state === "draft" || previous.state === "ready")
        ) {
          controls.createdJobs.set(replaceId, {
            ...previous,
            state: "cancelled",
            finished_at: now,
          })
        }
      }
      controls.createdJobs.set(created.uuid, created)
      return ok(route, created)
    }
    if (method === "GET" && endpoint === `/${controls.jobId}`) {
      const snapshot = job()
      const gate = controls.detailResponseGate
      if (gate) {
        controls.detailResponseGate = null
        await gate
        await ok(route, snapshot).catch(() => undefined)
        return
      }
      return ok(route, snapshot)
    }
    const detailMatch = method === "GET" ? endpoint.match(/^\/([^/]+)$/) : null
    if (detailMatch) {
      const existing = controls.createdJobs.get(
        decodeURIComponent(detailMatch[1])
      )
      if (existing) return ok(route, existing)
    }
    const cancelMatch =
      method === "POST" ? endpoint.match(/^\/([^/]+)\/cancel$/) : null
    if (cancelMatch) {
      const targetId = decodeURIComponent(cancelMatch[1])
      if (controls.failCancelIds.has(targetId)) {
        return error(route, 409, "invalid_job_state")
      }
      if (
        targetId === controls.jobId &&
        ["draft", "ready", "queued", "paused"].includes(controls.state)
      ) {
        const gate = controls.actionGate
        if (gate) {
          controls.actionGate = null
          await gate
        }
        controls.state = "cancelled"
        const cancelled = { ...job(), finished_at: now }
        if (controls.createdJobs.has(targetId))
          controls.createdJobs.set(targetId, cancelled)
        return ok(route, cancelled)
      }
      const previous = controls.createdJobs.get(targetId)
      if (
        previous &&
        ["draft", "ready", "queued", "paused"].includes(previous.state)
      ) {
        const cancelled: ImportJobDetail = {
          ...previous,
          state: "cancelled",
          finished_at: now,
        }
        controls.createdJobs.set(targetId, cancelled)
        return ok(route, cancelled)
      }
    }
    const subpath = endpoint.replace(`/${controls.jobId}/`, "")
    if (method === "GET" && subpath === "report") return ok(route, report())
    if (
      method === "GET" &&
      ["verified-traces", "imported-trace-ids"].includes(subpath)
    ) {
      if (controls.journal === "expired")
        return error(route, 410, "telemetry_import_journal_expired", {
          job_uuid: controls.jobId,
          expired_at: expiredAt,
        })
      if (subpath === "imported-trace-ids") {
        return route.fulfill({
          headers: {
            "Content-Type": "application/x-ndjson",
            "Content-Disposition":
              'attachment; filename="checkout-trace-ids.ndjson"',
          },
          body: `${JSON.stringify({ source_trace_id: "checkout-first-turn", mapped_trace_id: failingId, outcome: "verified" })}\n`,
        })
      }
      const lookup = url.searchParams.get("mapped_session_id")
      const cursor = url.searchParams.get("cursor")
      const more =
        controls.journal === "verified_available" && !lookup && !cursor
      return ok(route, {
        job_uuid: controls.jobId,
        space_uuid: spaceId,
        target_agent_uuid: agentUuid,
        status: controls.journal,
        already_present_count: controls.journal === "unchanged_only" ? 2 : 0,
        non_success_count: controls.journal === "no_verified_writes" ? 1 : 0,
        items:
          controls.journal !== "verified_available"
            ? []
            : lookup
              ? lookup === controls.sessionFilter
                ? controls.sessionMatches
                : []
              : cursor
                ? [crossesStage]
                : [...controls.sessionMatches, instant],
        next_cursor: more ? "stage-2-cursor" : null,
        has_more: more,
      } satisfies VerifiedTraces)
    }
    if (method === "POST" && subpath === "check") {
      if (controls.checkGate) await controls.checkGate
      const blocked = controls.blocked || hasOtherActiveJob(controls.jobId)
      controls.state = blocked ? "draft" : "ready"
      const checked = job()
      if (controls.createdJobs.has(checked.uuid))
        controls.createdJobs.set(checked.uuid, checked)
      if (controls.checkResponseGate) await controls.checkResponseGate
      return ok(route, checked)
    }
    const transition = steps.get(subpath)
    if (method === "POST" && transition?.from === controls.state) {
      const gate = controls.actionGate
      if (gate) {
        controls.actionGate = null
        await gate
      }
      controls.state = transition.to
      const updated = job()
      if (controls.createdJobs.has(updated.uuid))
        controls.createdJobs.set(updated.uuid, updated)
      return ok(route, updated)
    }
    unexpected.push(`${method} ${url.pathname}`)
    return error(route, 409, "invalid_job_state")
  })

  page.context().on("request", (request) => {
    const url = new URL(request.url())
    requestURLs.push(url)
    if (url.pathname.startsWith(nativeApi))
      native.push({
        url,
        body: request.postData() ? request.postDataJSON() : undefined,
      })
  })
  return { imports, native, controls, unexpected, job, report, requestURLs }
}

const emptyList = {
  data: [],
  meta: { page: 1, limit: 20, totalItems: 0, totalPages: 0, complete: true },
}

async function entryPoints(page: Page, role: number, personal: boolean) {
  const guide: FixtureState = {
    guidePending: false,
    savedFramework: null,
    runs: 0,
    unexpected: [],
  }
  await page.route(
    /\/api\/(?:v[12]\/spaces\/space-a\/|public\/onboarding\/)/,
    (route) => {
      const request = route.request()
      const url = new URL(request.url())
      const { pathname } = url
      if (pathname.endsWith("/settings")) {
        return ok(route, {
          id: spaceId,
          name: "Review space",
          type: personal ? 1 : 2,
          description: null,
          billing_owner: "reviewer",
          role,
          permissions: role === 1 ? ["telemetry_history_import.manage"] : [],
        })
      }
      if (pathname.endsWith("/datasource-config"))
        return ok(route, {
          traceSources: ["langfuse", "signoz"],
          defaultSource: "langfuse",
          eventSources: [],
        })
      if (pathname.endsWith("/members") || pathname.endsWith("/space-keys"))
        return ok(route, { items: [] })
      if (pathname.includes("/lf/")) return ok(route, emptyList)
      if (
        pathname.endsWith("/agents") ||
        pathname.includes("/onboarding/") ||
        pathname.includes("/onboarding-credential") ||
        pathname.includes("/mark-connected") ||
        pathname.includes("/signoz/")
      ) {
        const { status, body } = guideFixture(
          pathname,
          request.method(),
          request.postData() ? request.postDataJSON() : null,
          guide,
          url.searchParams
        )
        return route.fulfill({ status, json: body })
      }
      return route.fallback()
    }
  )
  await page.route("**/api/v1/spaces", async (route) => {
    const { body } = guideFixture("/api/v1/spaces", "GET", null, guide)
    const {
      data: { items },
    } = body as { data: { items: Record<string, unknown>[] } }
    return ok(route, {
      items: items.map((space) => ({
        ...space,
        name: "Review space",
        type: personal ? 1 : 2,
        role,
        is_owner: personal,
        permissions: role === 1 ? ["telemetry_history_import.manage"] : [],
      })),
    })
  })
}

function traceModel(row: VerifiedTrace) {
  const bounds = timeBounds(row)
  const end = new Date(row.navigation_to_ms - 1).toISOString()
  const errored = row.mapped_trace_id === failingId
  const baseSpan = {
    trace_id: row.mapped_trace_id,
    span_id: "1111111111111111",
    name: errored ? "Checkout agent failed" : "Checkout agent completed",
    start_time_unix_nano: bounds.from,
    end_time_unix_nano: end,
    status_code: errored ? 2 : 1,
    status_message: errored ? "Payment authorization timed out" : "",
    resource: {
      "aivision.agent.id": agentUuid,
      ...(row.mapped_trace_id !== newerId
        ? { "aivision.import.source": "langfuse" }
        : {}),
    },
    attributes: {
      "langfuse.observation.type": "agent",
      ...(errored ? { "session.id": mappedSession } : {}),
    },
  }
  const spans = errored
    ? [
        baseSpan,
        {
          ...baseSpan,
          span_id: "2222222222222222",
          parent_span_id: baseSpan.span_id,
          name: "Generate checkout response",
          status_code: 1,
          status_message: "",
          attributes: {
            "langfuse.observation.type": "generation",
            "langfuse.observation.model.name": "checkout-model",
            "langfuse.observation.usage_details":
              '{"input":120000,"output":8420,"total":128420}',
          },
        },
        {
          ...baseSpan,
          span_id: "3333333333333333",
          parent_span_id: baseSpan.span_id,
          name: "authorize_payment",
          attributes: {
            "langfuse.observation.type": "tool",
            "langfuse.observation.level": "ERROR",
            "langfuse.observation.status_message":
              "Payment authorization timed out",
            "langfuse.observation.input": '{"amount":120,"currency":"USD"}',
          },
        },
      ]
    : [baseSpan]
  return {
    traceId: row.mapped_trace_id,
    sessionId: row.mapped_session_id,
    spans,
    meta: { complete: true },
    semantics: {
      rootObservationId: baseSpan.span_id,
      rootSelectionReason: "fixture",
      missingParentIds: [],
      input: null,
      output: null,
      outputState: "unknown",
      ...(errored
        ? { usage: { input: 120_000, output: 8_420, total: 128_420 } }
        : {}),
    },
  }
}

async function mockNative(page: Page) {
  const rows = [failing, instant, crossesStage, newer]
  await page.context().route(`**${nativeApi}/**`, (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const id = url.pathname.match(/\/trace\/([^/]+)\/detail$/)?.[1]
    const spanId = url.pathname.match(/\/spans?\/([^/]+)\/detail$/)?.[1]
    const row = rows.find((item) => item.mapped_trace_id === id)
    if (row) {
      const bounds = timeBounds(row)
      const query = url.searchParams
      return Date.parse(query.get("from") ?? "") <= Date.parse(bounds.from) &&
        Date.parse(query.get("to") ?? "") >= Date.parse(bounds.to) &&
        query.get("agent_uuid") === agentUuid
        ? ok(route, traceModel(row))
        : route.fulfill({
            status: 404,
            json: { code: 3019, message: "Telemetry record not found" },
          })
    }
    if (spanId) {
      const span = traceModel(failing).spans.find(
        (item) => item.span_id === spanId
      )
      if (span) return ok(route, span)
    }
    if (url.pathname.endsWith("/traces/list")) {
      const range = request.postDataJSON() as { from: string; to: string }
      const matching = [failing, newer].filter(
        ({ navigation_from_ms }) =>
          Date.parse(range.from) <= navigation_from_ms &&
          navigation_from_ms < Date.parse(range.to)
      )
      return ok(route, {
        data: matching.map((item) => ({
          ...traceModel(item).spans[0],
          session_id: item.mapped_session_id,
          span_count: item.expected_span_count,
          usage:
            item === failing
              ? { input: 120_000, output: 8_420, total: 128_420 }
              : null,
        })),
        meta: {
          ...emptyList.meta,
          totalItems: matching.length,
          totalPages: matching.length ? 1 : 0,
        },
      })
    }
    if (url.pathname.endsWith("/sessions/list")) return ok(route, emptyList)
    if (/\/(traces|sessions)\/(io|usage)$/.test(url.pathname))
      return ok(route, { data: [] })
    if (url.pathname.endsWith("/trace-count")) return ok(route, { count: 0 })
    return route.fallback()
  })
}

export {
  agentUuid,
  crossesStage,
  emptyList,
  entryPoints,
  error,
  expiredAt,
  failing,
  failingId,
  fixture,
  from,
  host,
  importApi,
  instant,
  instantId,
  jobId,
  jobPath,
  mappedSession,
  mockNative,
  namespace,
  nativeApi,
  newer,
  newerId,
  ok,
  project,
  rawSession,
  spaceId,
  stageEdge,
  stageId,
  timeBounds,
  to,
  traceScope,
  wizard,
}
