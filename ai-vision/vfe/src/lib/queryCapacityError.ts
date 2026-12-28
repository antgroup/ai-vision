export type CapacityErrorCategory =
  | "busy"
  | "page_encoded_limit"
  | "window_source_limit"
  | "single_trace_limit"
  | "single_span_limit"
  | "content_inspection_limit"
  | "generic_capacity"

export type CapacityErrorSurface =
  | "traceList"
  | "metrics"
  | "pricing"
  | "detail"

export interface CapacityErrorInfo {
  category: CapacityErrorCategory
  reason: string | null
  retryable: boolean
  limitBytes?: number
  limitTraces?: number
  limitSpans?: number
  limitSpanBytes?: number
}

const CAPACITY_REASON_MAP: Record<string, CapacityErrorCategory> = {
  page_encoded_limit: "page_encoded_limit",
  page_byte_limit: "page_encoded_limit",
  page_size_limit: "page_encoded_limit",
  page_budget_exceeded: "page_encoded_limit",
  preparation_page_payload_limit: "page_encoded_limit",
  window_source_limit: "window_source_limit",
  window_budget_exceeded: "window_source_limit",
  recovery_window_limit: "window_source_limit",
  window_resource_limit: "window_source_limit",
  preparation_candidate_limit: "window_source_limit",
  preparation_cache_limit: "window_source_limit",
  single_trace_limit: "single_trace_limit",
  source_trace_payload_limit: "single_trace_limit",
  trace_payload_limit: "single_trace_limit",
  trace_size_limit: "single_trace_limit",
  source_span_capacity: "single_trace_limit",
  single_span_limit: "single_span_limit",
  span_payload_limit: "single_span_limit",
  span_size_limit: "single_span_limit",
  content_inspection_limit: "content_inspection_limit",
}

function positiveInt(value: unknown): number | undefined {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0
    ? value
    : undefined
}

function errorRecord(error: unknown): Record<string, unknown> | null {
  return error !== null && typeof error === "object"
    ? (error as Record<string, unknown>)
    : null
}

function errorDataRecord(
  record: Record<string, unknown>
): Record<string, unknown> | null {
  const candidate = record.data ?? record.details
  return candidate !== null && typeof candidate === "object"
    ? (candidate as Record<string, unknown>)
    : null
}

export function classifyCapacityError(
  error: unknown
): CapacityErrorInfo | null {
  if (!(error instanceof Error)) return null
  const record = errorRecord(error)
  if (!record) return null
  const data = errorDataRecord(record)
  const rawCode =
    record.code !== undefined
      ? Number(record.code)
      : data?.trace_query_code !== undefined
        ? Number(data.trace_query_code)
        : Number.NaN
  const traceQueryCode =
    data?.trace_query_code !== undefined
      ? Number(data.trace_query_code)
      : Number.NaN
  const statusCode =
    typeof record.statusCode === "number"
      ? record.statusCode
      : typeof record.status === "number"
        ? record.status
        : Number.NaN
  const rawReason =
    typeof data?.reason === "string" && data.reason.trim()
      ? data.reason.trim().toLowerCase()
      : null

  const budgetFields = {
    ...(positiveInt(data?.limit_bytes) !== undefined
      ? { limitBytes: positiveInt(data?.limit_bytes) }
      : {}),
    ...(positiveInt(data?.limit_traces) !== undefined
      ? { limitTraces: positiveInt(data?.limit_traces) }
      : {}),
    ...(positiveInt(data?.limit_spans) !== undefined
      ? { limitSpans: positiveInt(data?.limit_spans) }
      : {}),
    ...(positiveInt(data?.limit_span_bytes) !== undefined
      ? { limitSpanBytes: positiveInt(data?.limit_span_bytes) }
      : {}),
  }

  if (rawCode === 3037 || traceQueryCode === 3037 || statusCode === 429) {
    return {
      category: "busy",
      reason: rawReason,
      retryable: true,
      ...budgetFields,
    }
  }

  const isCapacityStatus =
    rawCode === 3036 || traceQueryCode === 3036 || statusCode === 413
  if (isCapacityStatus) {
    const mapped = rawReason ? CAPACITY_REASON_MAP[rawReason] : undefined
    return {
      category: mapped ?? "generic_capacity",
      reason: rawReason,
      retryable: false,
      ...budgetFields,
    }
  }

  // Prepared trace lists report deterministic per-trace/window capacity limits via 3040.
  if (
    (rawCode === 3040 || traceQueryCode === 3040) &&
    rawReason &&
    rawReason in CAPACITY_REASON_MAP
  ) {
    return {
      category: CAPACITY_REASON_MAP[rawReason],
      reason: rawReason,
      retryable: false,
      ...budgetFields,
    }
  }

  return null
}

export function capacityErrorMessageKey(
  info: CapacityErrorInfo,
  surface: CapacityErrorSurface = "traceList"
): string {
  switch (info.category) {
    case "busy":
      return surface === "traceList"
        ? "traceLabels.listBusy"
        : "queryCapacity.busy"
    case "page_encoded_limit":
      return surface === "pricing"
        ? "queryCapacity.pageEncodedLimitNoPage"
        : "queryCapacity.pageEncodedLimit"
    case "window_source_limit":
      return surface === "traceList"
        ? "queryCapacity.windowSourceLimit"
        : "queryCapacity.windowSourceLimitNoPage"
    case "single_trace_limit":
      return surface === "detail"
        ? "queryCapacity.singleTraceLimitDetail"
        : "queryCapacity.singleTraceLimit"
    case "single_span_limit":
      return "queryCapacity.singleSpanLimit"
    case "content_inspection_limit":
      return "traceLabels.listContentInspectionLimit"
    case "generic_capacity":
    default:
      if (surface === "pricing") return "modelPricing.inventory.error"
      if (surface === "metrics") return "queryCapacity.genericWindow"
      if (surface === "detail") return "queryCapacity.genericDetail"
      return "traceFilters.queryCapacity"
  }
}
