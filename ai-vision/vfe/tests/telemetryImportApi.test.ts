import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { nativeUiHarness } from "./nativeUiHarness.ts"
import {
  importJobProgress,
  reconcileImportJob,
} from "../src/features/telemetry-import/jobProgress.ts"
import { importErrorKeys } from "../src/features/telemetry-import/types.ts"
import type {
  ImportJobDetail,
  ImportJobSummary,
} from "../src/features/telemetry-import/types"

const core = nativeUiHarness({ "@/lib/schemas/space": {} }).load<
  typeof import("../src/lib/api")
>("lib/api.ts")
const {
  telemetryImportApi,
  parseTelemetryImportError,
  normalizeTelemetryImportErrorKey,
} = nativeUiHarness({
  "@/lib/api": core,
}).load<typeof import("../src/features/telemetry-import/api")>(
  "features/telemetry-import/api.ts"
)
const { telemetryImportPath, isTelemetryImportPath, canManageTelemetryImport } =
  nativeUiHarness().load<
    typeof import("../src/features/telemetry-import/navigation")
  >("features/telemetry-import/navigation.ts")

test("import links encode Space, source and job and match only the settings route", () => {
  assert.equal(telemetryImportPath(), "/settings/telemetry-import")
  assert.equal(
    telemetryImportPath("A/B", { source: "langfuse", job: "import A" }),
    "/settings/telemetry-import?spaceId=A%2FB&source=langfuse&job=import+A"
  )
  assert.equal(isTelemetryImportPath("/settings/telemetry-import/"), true)
  assert.equal(isTelemetryImportPath("/settings/telemetry-imported"), false)
  assert.equal(canManageTelemetryImport({ role: 1 }), true)
  assert.equal(canManageTelemetryImport({ role: 2, permissions: [] }), false)
  assert.equal(canManageTelemetryImport({ role: 3 }), false)
  assert.equal(
    canManageTelemetryImport({
      permissions: ["telemetry_history_import.manage"],
    }),
    true
  )
})

test("progress counts only backend failure outcomes and preserves missing or pruned totals", () => {
  const summary = {
    counters: { verified: 0, discovered: 17 },
  } as ImportJobSummary
  assert.deepEqual(importJobProgress(summary), {
    discovered: 17,
    verified: 0,
    already_present: undefined,
    accepted_unverified: undefined,
    failed: undefined,
  })
  const delivery = {
    source_failed: 1,
    source_changed: 1,
    rejected: 1,
    partially_rejected: 1,
    span_too_large: 1,
    verification_limit_exceeded: 1,
    id_collision: 1,
    trace_without_observations: 1,
    absent_after_write: 1,
    verify_mismatch: 1,
    delivery_uncertain: 11,
    pending: 12,
    discovered: 13,
    pending_dispatch: 14,
    accepted_unverified: 15,
    verified: 16,
    already_present: 17,
  }
  const detail = {
    ...summary,
    counters: { ...summary.counters, failed: 0 },
    delivery_breakdown: delivery,
    journal_pruned_at: null,
  } as ImportJobDetail
  assert.deepEqual(importJobProgress(detail), {
    discovered: 108,
    verified: 16,
    already_present: 17,
    accepted_unverified: 15,
    failed: 21,
  })
  assert.deepEqual(
    importJobProgress({
      ...detail,
      journal_pruned_at: "2026-12-21T00:00:00Z",
    }),
    { ...importJobProgress(summary), failed: 0 }
  )
})

test("uncertain deliveries reconcile a completed job and its history counters", () => {
  const summary = {
    state: "running",
    counters: { discovered: 13, verified: 10, failed: 0 },
    gmt_modified: "2026-12-10T00:00:00Z",
  } as ImportJobSummary
  const detail = {
    ...summary,
    state: "completed_with_errors",
    delivery_breakdown: { verified: 10, delivery_uncertain: 3 },
    gmt_modified: "2026-12-11T00:00:00Z",
  } as ImportJobDetail
  const expected = {
    discovered: 13,
    verified: 10,
    already_present: 0,
    accepted_unverified: 0,
    failed: 3,
  }
  const history = reconcileImportJob(summary, detail)
  assert.equal(history.state, "completed_with_errors")
  assert.deepEqual(importJobProgress(history), expected)
  assert.deepEqual(importJobProgress(detail), expected)
})

test("worker codes and structured request errors share normalized, localized keys", () => {
  const rawToKey = {
    source_invalid_credentials: "source_credentials_invalid",
    source_failed: "source_failed",
    collector_endpoint_missing: "collector_endpoint_missing",
    collector_auth_failed: "collector_auth_failed",
    collector_ingest_token_failed: "collector_ingest_token_failed",
    collector_write_rate_invalid: "collector_write_rate_invalid",
    source_cursor_stalled: "source_cursor_stalled",
    id_collision: "id_collision",
    verification_limit_exceeded: "verification_limit_exceeded",
    telemetry_import_worker_error: "telemetry_import_worker_error",
    future_worker_error: "future_worker_error",
  }
  for (const [rawKey, key] of Object.entries(rawToKey)) {
    assert.equal(normalizeTelemetryImportErrorKey(rawKey), key)
    const parsed = parseTelemetryImportError({
      data: { error_code: rawKey, blockers: [rawKey] },
    })
    assert.equal(parsed.key, key)
    assert.deepEqual(parsed.blockers, [key])
  }
  assert.equal(normalizeTelemetryImportErrorKey("constructor"), "constructor")
  assert.equal(
    normalizeTelemetryImportErrorKey("Unstructured error"),
    undefined
  )
  for (const locale of ["en-US", "zh-CN", "ja-JP"]) {
    const { telemetryImport } = JSON.parse(
      readFileSync(
        new URL(`../src/i18n/locales/${locale}.json`, import.meta.url),
        "utf8"
      )
    )
    for (const key of importErrorKeys) {
      assert.ok(telemetryImport.issues[key], `${locale} missing ${key}`)
    }
    assert.match(telemetryImport.issues.unknownCode, /\{\{code\}\}/)
  }
})

test("an empty delivery breakdown preserves the job's aggregate counters", () => {
  const counters = {
    discovered: 9,
    verified: 1,
    already_present: 0,
    accepted_unverified: 2,
    failed: 6,
  }
  const detail = {
    counters,
    delivery_breakdown: {},
    journal_pruned_at: null,
  } as ImportJobDetail
  assert.deepEqual(importJobProgress(detail), counters)
})

test("V1 client forwards session, CSRF, query filters and the exclusive source payload", async (context) => {
  context.mock.method(globalThis, "fetch", async () =>
    Response.json({ code: 0, data: {} })
  )
  const original = Object.getOwnPropertyDescriptor(globalThis, "document")
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: { cookie: "csrftoken=fixture-token" },
  })
  context.after(() => {
    if (original) Object.defineProperty(globalThis, "document", original)
    else Reflect.deleteProperty(globalThis, "document")
  })
  const signal = new AbortController().signal
  const source = {
    source_type: "langfuse",
    use_space_datasource: true,
    source_datasource_id: 12,
  } as const
  await telemetryImportApi.getReadiness("A/B", signal)
  await telemetryImportApi.testConnection("A/B", source, signal)
  await telemetryImportApi.listJobs("A/B", { page: 2, pageSize: 10 })
  await telemetryImportApi.getVerifiedTraces("A/B", "uuid", {
    cursor: "12",
    limit: 2,
    mapped_session_id:
      "imp1-a52d5d1ee035fe10c0411e00b963974c810f3e56ec73247a3bec12161a21507b",
  })
  await telemetryImportApi.createJob("A/B", {
    ...source,
    target_agent_uuid: "target",
    window_from: "2026-12-10T00:00:00Z",
    window_to: "2026-12-11T00:00:00Z",
  })
  await telemetryImportApi.retryFailedJob("A/B", "uuid")
  const fetchMock = globalThis.fetch as typeof fetch & {
    mock: { calls: { arguments: [string, RequestInit] }[] }
  }
  const requests = fetchMock.mock.calls.map((call) => call.arguments)
  const base = "/api/v1/spaces/A%2FB/telemetry-imports"
  assert.deepEqual(
    requests.map(([url]) => url),
    [
      `${base}/readiness`,
      `${base}/test-connection`,
      `${base}?page=2&pageSize=10`,
      `${base}/uuid/verified-traces?cursor=12&limit=2&mapped_session_id=imp1-a52d5d1ee035fe10c0411e00b963974c810f3e56ec73247a3bec12161a21507b`,
      base,
      `${base}/uuid/retry-failed`,
    ]
  )
  assert.ok(requests.every(([, options]) => options.credentials === "include"))
  assert.equal(requests[0][1].signal, signal)
  assert.equal(requests[1][1].signal, signal)
  assert.equal(
    new Headers(requests[1][1].headers).get("X-CSRFToken"),
    "fixture-token"
  )
  assert.deepEqual(JSON.parse(String(requests[1][1].body)), source)
  assert.equal(JSON.parse(String(requests[4][1].body)).source_datasource_id, 12)
})

test("parses nested blockers and top-level journal expiry while dropping unstructured messages", async (context) => {
  context.mock.method(globalThis, "fetch", async (url: string) =>
    url.endsWith("/report")
      ? Response.json(
          {
            code: 410,
            error_code: "telemetry_import_journal_expired",
            message:
              "Telemetry import trace journal expired 30 days after job close",
            data: { expired_at: "2026-12-20T13:14:00Z" },
          },
          { status: 410 }
        )
      : Response.json(
          {
            code: 409,
            message: "Unexpected upstream secret: fake-secret",
            data: {
              error_key: "telemetry_import_check_required",
              blocking_errors: ["invalid_window", 5],
            },
          },
          { status: 409 }
        )
  )
  await assert.rejects(telemetryImportApi.getJob("space", "job"), (error) => {
    assert.deepEqual(parseTelemetryImportError(error), {
      key: "telemetry_import_check_required",
      blockers: ["invalid_window"],
      status: 409,
      message: undefined,
    })
    return true
  })
  await assert.rejects(
    telemetryImportApi.getReport("space", "job"),
    (error) => {
      assert.equal(
        parseTelemetryImportError(error).key,
        "telemetry_import_journal_expired"
      )
      assert.equal(parseTelemetryImportError(error).status, 410)
      assert.equal(
        parseTelemetryImportError(error).expiredAt,
        "2026-12-20T13:14:00Z"
      )
      assert.match(parseTelemetryImportError(error).message ?? "", /30 days/)
      return true
    }
  )
  assert.equal(
    parseTelemetryImportError({
      data: { error_key: "unsupported_api_generation" },
    }).key,
    "source_api_generation_unsupported"
  )
})

test("downloads NDJSON with the session and surfaces an expired export as HTTP 410", async (context) => {
  let expired = false
  context.mock.method(
    globalThis,
    "fetch",
    async (_url: string, options: RequestInit) => {
      assert.equal(options.credentials, "include")
      assert.match(
        new Headers(options.headers).get("Accept") ?? "",
        /application\/x-ndjson/
      )
      return expired
        ? Response.json({ code: 410, message: "Expired" }, { status: 410 })
        : new Response('{"outcome":"verified"}\n', {
            headers: {
              "Content-Type": "application/x-ndjson",
              "Content-Disposition":
                'attachment; filename="telemetry-import-job-trace-ids.ndjson"',
            },
          })
    }
  )
  const result = await telemetryImportApi.downloadImportedTraceIds(
    "space",
    "job"
  )
  assert.equal(result.filename, "telemetry-import-job-trace-ids.ndjson")
  assert.equal(await result.blob.text(), '{"outcome":"verified"}\n')
  expired = true
  await assert.rejects(
    telemetryImportApi.downloadImportedTraceIds("space", "job"),
    (error) => {
      assert.equal(
        parseTelemetryImportError(error).key,
        "telemetry_import_journal_expired"
      )
      assert.equal(parseTelemetryImportError(error).status, 410)
      return true
    }
  )
})
