import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import {
  capacityErrorMessageKey,
  classifyCapacityError,
} from "../src/lib/queryCapacityError.ts"
import { nativeUiHarness } from "./nativeUiHarness.ts"

function loadLocale(name: string): Record<string, unknown> {
  return JSON.parse(
    readFileSync(
      new URL(`../src/i18n/locales/${name}.json`, import.meta.url),
      "utf8"
    )
  ) as Record<string, unknown>
}

function resolveKey(locale: Record<string, unknown>, key: string): unknown {
  return key
    .split(".")
    .reduce<unknown>(
      (current, segment) =>
        current && typeof current === "object"
          ? (current as Record<string, unknown>)[segment]
          : undefined,
      locale
    )
}

test("classifyCapacityError differentiates 429 busy and structured 413 limits with safe fallback", () => {
  const mkError = (props: Record<string, unknown>) =>
    Object.assign(new Error("upstream error"), props)

  const busy = classifyCapacityError(
    mkError({
      code: 3037,
      statusCode: 429,
      data: { reason: "query_capacity_busy" },
    })
  )
  assert.deepEqual(busy, {
    category: "busy",
    reason: "query_capacity_busy",
    retryable: true,
  })
  assert.equal(
    capacityErrorMessageKey(busy!, "traceList"),
    "traceLabels.listBusy"
  )
  assert.equal(capacityErrorMessageKey(busy!, "pricing"), "queryCapacity.busy")
  assert.equal(capacityErrorMessageKey(busy!, "metrics"), "queryCapacity.busy")

  const pageLimit = classifyCapacityError(
    mkError({
      code: 3036,
      statusCode: 413,
      data: { reason: "page_encoded_limit", limit_bytes: 25165824 },
    })
  )
  assert.deepEqual(pageLimit, {
    category: "page_encoded_limit",
    reason: "page_encoded_limit",
    retryable: false,
    limitBytes: 25165824,
  })
  assert.equal(
    capacityErrorMessageKey(pageLimit!, "traceList"),
    "queryCapacity.pageEncodedLimit"
  )
  assert.equal(
    capacityErrorMessageKey(pageLimit!, "pricing"),
    "queryCapacity.pageEncodedLimitNoPage"
  )

  const windowLimit = classifyCapacityError(
    mkError({
      code: 413,
      status: 413,
      data: {
        trace_query_code: 3036,
        reason: "window_source_limit",
        limit_bytes: 536870912,
        limit_traces: 50000,
        limit_spans: 500000,
        limit_span_bytes: 16777216,
      },
    })
  )
  assert.deepEqual(windowLimit, {
    category: "window_source_limit",
    reason: "window_source_limit",
    retryable: false,
    limitBytes: 536870912,
    limitTraces: 50000,
    limitSpans: 500000,
    limitSpanBytes: 16777216,
  })
  assert.equal(
    capacityErrorMessageKey(windowLimit!, "traceList"),
    "queryCapacity.windowSourceLimit"
  )
  assert.equal(
    capacityErrorMessageKey(windowLimit!, "metrics"),
    "queryCapacity.windowSourceLimitNoPage"
  )

  for (const reason of ["single_trace_limit", "source_trace_payload_limit"]) {
    const info = classifyCapacityError(
      mkError({ code: 3036, statusCode: 413, data: { reason } })
    )
    assert.equal(info?.category, "single_trace_limit")
    assert.equal(info?.retryable, false)
    assert.equal(
      capacityErrorMessageKey(info!, "traceList"),
      "queryCapacity.singleTraceLimit"
    )
    assert.equal(
      capacityErrorMessageKey(info!, "detail"),
      "queryCapacity.singleTraceLimitDetail"
    )
  }

  for (const reason of ["single_span_limit", "span_payload_limit"]) {
    const info = classifyCapacityError(
      mkError({ code: 3036, statusCode: 413, data: { reason } })
    )
    assert.equal(info?.category, "single_span_limit")
    assert.equal(info?.retryable, false)
    assert.equal(
      capacityErrorMessageKey(info!, "metrics"),
      "queryCapacity.singleSpanLimit"
    )
  }

  const generic = classifyCapacityError(
    mkError({ code: 3036, statusCode: 413 })
  )
  assert.deepEqual(generic, {
    category: "generic_capacity",
    reason: null,
    retryable: false,
  })
  assert.equal(
    capacityErrorMessageKey(generic!, "traceList"),
    "traceFilters.queryCapacity"
  )
  assert.equal(
    capacityErrorMessageKey(generic!, "pricing"),
    "modelPricing.inventory.error"
  )
  assert.equal(
    capacityErrorMessageKey(generic!, "metrics"),
    "queryCapacity.genericWindow"
  )

  // Prepared list 3040 classifies known structured capacity reasons and leaves unknown 3040 untouched.
  const preparedTraceLimit = classifyCapacityError(
    mkError({
      code: 3040,
      statusCode: 409,
      data: { reason: "source_trace_payload_limit" },
    })
  )
  assert.equal(preparedTraceLimit?.category, "single_trace_limit")
  assert.equal(preparedTraceLimit?.retryable, false)

  for (const reason of [
    "preparation_candidate_limit",
    "preparation_cache_limit",
  ]) {
    const preparedWindowLimit = classifyCapacityError(
      mkError({
        code: 3040,
        statusCode: 409,
        data: { reason },
      })
    )
    assert.deepEqual(preparedWindowLimit, {
      category: "window_source_limit",
      reason,
      retryable: false,
    })
    assert.equal(
      capacityErrorMessageKey(preparedWindowLimit!, "traceList"),
      "queryCapacity.windowSourceLimit"
    )
  }

  const preparedPageLimit = classifyCapacityError(
    mkError({
      code: 3040,
      statusCode: 409,
      data: { reason: "preparation_page_payload_limit" },
    })
  )
  assert.deepEqual(preparedPageLimit, {
    category: "page_encoded_limit",
    reason: "preparation_page_payload_limit",
    retryable: false,
  })
  assert.equal(
    capacityErrorMessageKey(preparedPageLimit!, "traceList"),
    "queryCapacity.pageEncodedLimit"
  )

  const preparedBusy = classifyCapacityError(
    mkError({
      code: 3037,
      statusCode: 429,
      data: { reason: "preparation_busy" },
    })
  )
  assert.equal(preparedBusy?.category, "busy")
  assert.equal(preparedBusy?.retryable, true)

  assert.equal(
    classifyCapacityError(
      mkError({
        code: 3040,
        statusCode: 409,
        data: { reason: "unknown_failure" },
      })
    ),
    null
  )
  assert.equal(classifyCapacityError(new Error("network failed")), null)
})

test("observabilityV2Api preserves V2 capacity details and Retry-After on 413/429 errors", async () => {
  const originalFetch = globalThis.fetch
  const originalDocument = globalThis.document
  Object.defineProperty(globalThis, "document", {
    value: { cookie: "csrftoken=test-csrf" },
    configurable: true,
  })
  const v2Api = nativeUiHarness({
    "@/lib/api": { refreshAccessToken: async () => ({ status: "invalid" }) },
  }).load<{
    postAgentDashboardQuery: (input: {
      spaceId: string
      agentProduct: string
      payload: Record<string, unknown>
      encrypted: boolean
    }) => Promise<unknown>
  }>("agents/lib/observabilityV2Api.ts")

  try {
    globalThis.fetch = async () =>
      new Response(
        JSON.stringify({
          code: 413,
          message: "Trace query window exceeds the source data budget",
          error: {
            type: "AGENT_QUERY_RESOURCE_LIMIT",
            details: {
              trace_query_code: 3036,
              reason: "window_source_limit",
              limit_bytes: 536870912,
            },
          },
        }),
        { status: 413, headers: { "Content-Type": "application/json" } }
      )

    await assert.rejects(
      () =>
        v2Api.postAgentDashboardQuery({
          spaceId: "space-a",
          agentProduct: "langfuse",
          payload: { queryKey: "framework.overview.event_stream" },
          encrypted: false,
        }),
      (error: unknown) => {
        const classified = classifyCapacityError(error)
        assert.equal(classified?.category, "window_source_limit")
        assert.equal(classified?.limitBytes, 536870912)
        assert.equal(classified?.retryable, false)
        return true
      }
    )

    globalThis.fetch = async () =>
      new Response(
        JSON.stringify({
          code: 429,
          message: "Query capacity is busy",
          error: {
            type: "AGENT_QUERY_BUSY",
            details: {
              trace_query_code: 3037,
              reason: "query_capacity_busy",
            },
          },
        }),
        {
          status: 429,
          headers: {
            "Content-Type": "application/json",
            "Retry-After": "8",
          },
        }
      )

    await assert.rejects(
      () =>
        v2Api.postAgentDashboardQuery({
          spaceId: "space-a",
          agentProduct: "langfuse",
          payload: { queryKey: "framework.overview.event_stream" },
          encrypted: false,
        }),
      (error: unknown) => {
        const classified = classifyCapacityError(error)
        assert.equal(classified?.category, "busy")
        assert.equal(classified?.retryable, true)
        assert.equal((error as { retryAfter?: string }).retryAfter, "8")
        return true
      }
    )
  } finally {
    globalThis.fetch = originalFetch
    Object.defineProperty(globalThis, "document", {
      value: originalDocument,
      configurable: true,
    })
  }
})

test("all capacity error i18n keys exist across en-US, zh-CN, and ja-JP locales", () => {
  const keys = [
    "queryCapacity.busy",
    "queryCapacity.pageEncodedLimit",
    "queryCapacity.pageEncodedLimitNoPage",
    "queryCapacity.windowSourceLimit",
    "queryCapacity.windowSourceLimitNoPage",
    "queryCapacity.singleTraceLimit",
    "queryCapacity.singleTraceLimitDetail",
    "queryCapacity.singleSpanLimit",
    "queryCapacity.genericWindow",
    "queryCapacity.genericDetail",
    "queryCapacity.reducePageSize",
  ]
  for (const localeName of ["en-US", "zh-CN", "ja-JP"]) {
    const locale = loadLocale(localeName)
    for (const key of keys) {
      const value = resolveKey(locale, key)
      assert.equal(
        typeof value,
        "string",
        `Missing ${key} in ${localeName}.json`
      )
      assert.ok(
        (value as string).trim().length > 0,
        `Empty ${key} in ${localeName}.json`
      )
    }
  }
})
