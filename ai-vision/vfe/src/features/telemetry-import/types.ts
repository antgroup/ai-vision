export const importSourceTypes = ["langfuse"] as const
export type ImportSourceType = (typeof importSourceTypes)[number]

export interface ReusableDatasource {
  id: number
  source_type: string
  name: string
  host: string
  is_default: boolean
}

export interface EligibleAgent {
  uuid: string
  name: string
  custom_name?: string | null
  agent_product: string
  status: number
}

export type ResolveImportTarget = (
  uuid: string,
  fallbackProduct?: string
) => { name: string; disabled: boolean }

export interface MemoryHeadroom {
  limit_bytes: number | null
  used_bytes: number | null
  available_bytes: number | null
  pressure: boolean | null
}

export interface HistoryOrigin {
  start: string | null
  future_skew_seconds: number
  max_windows: number
  required_windows: number | null
  valid: boolean
  error_key: string | null
}

export interface ImportReadiness {
  enabled: boolean
  supported_sources: string[]
  supported_api_generations: Record<string, string[]>
  worker_mode: string
  worker_mode_supported: boolean
  backend_replicas: number
  single_replica_supported: boolean
  wake_path: string
  wake_path_writable: boolean
  job_limits: {
    max_window_days: number
    max_traces: number
    max_running: number
    write_rate_limit_rps: number
  }
  memory_headroom: MemoryHeadroom
  history_origin: HistoryOrigin
  reusable_datasources?: ReusableDatasource[]
  eligible_agents?: EligibleAgent[]
}

export type SourceConnection =
  | {
      source_type: ImportSourceType
      use_space_datasource: true
      source_datasource_id?: number
    }
  | {
      source_type: ImportSourceType
      host: string
      public_key: string
      secret_key: string
    }

export interface SourceProject {
  id: string
  name: string
}

export interface ConnectionResult {
  projects: SourceProject[]
  canonical_origin: string
  api_generation: string
  scores_api_generation?: string | null
  rtt_ms: number
}

export type CreateJobPayload = SourceConnection & {
  target_agent_uuid: string
  source_project_id?: string
  window_from: string
  window_to: string
  rate_limit_rps?: number
  replace_job_uuid?: string
}

export type ImportJobState =
  | "draft"
  | "ready"
  | "queued"
  | "running"
  | "pausing"
  | "paused"
  | "cancelling"
  | "cancelled"
  | "completed"
  | "completed_with_errors"
  | "failed"
  | "closed"

export type ImportJobAction =
  | "check"
  | "start"
  | "pause"
  | "resume"
  | "cancel"
  | "retry-failed"
  | "close"

export const importPreflightErrors = [
  "target_agent_unavailable",
  "target_datasource_unavailable",
  "space_import_already_active",
  "multiple_backend_replicas",
  "unsupported_worker_mode",
  "wake_path_unwritable",
  "history_origin_missing",
  "history_origin_invalid",
  "history_origin_in_future",
  "history_origin_after_window_start",
  "history_window_capacity_exceeded",
  "history_window_settings_invalid",
  "invalid_window",
  "window_end_too_recent",
  "window_limit_exceeded",
  "trace_limit_exceeded",
  "invalid_rate_limit",
] as const

export const importWarningKeys = [
  "memory_pressure",
  "native_trace_limit_warning",
  "media_references_stay_external",
  "overlapping_source_window",
] as const
export type ImportWarningKey = (typeof importWarningKeys)[number]

export const importErrorKeys = [
  ...importPreflightErrors,
  "target_agent_not_found",
  "target_agent_not_owned",
  "source_unreachable",
  "source_rate_limited",
  "source_address_blocked",
  "source_credentials_invalid",
  "source_api_generation_unsupported",
  "source_transport_unavailable",
  "source_datasource_unavailable",
  "source_datasource_selection_required",
  "source_project_selection_required",
  "source_project_unavailable",
  "source_estimate_failed",
  "source_credentials_erased",
  "source_credentials_unavailable",
  "source_connection_failed",
  "source_origin_invalid",
  "source_failed",
  "source_changed",
  "source_cursor_stalled",
  "collector_endpoint_missing",
  "collector_auth_failed",
  "collector_ingest_token_failed",
  "collector_write_rate_invalid",
  "collector_timeout",
  "collector_unreachable",
  "collector_rejected",
  "collector_overloaded",
  "write_timeout",
  "invalid_collector_response",
  "partial_acceptance",
  "id_collision",
  "unsupported_id_scheme",
  "invalid_verification_result",
  "verification_limit_exceeded",
  "replay_bounds_unavailable",
  "telemetry_import_disabled",
  "telemetry_import_worker_error",
  "telemetry_import_check_required",
  "telemetry_import_preflight_blocked",
  "telemetry_import_changed_during_check",
  "telemetry_import_journal_expired",
  "telemetry_import_bounds_unavailable",
  "telemetry_import_not_found",
  "invalid_job_state",
  "invalid_telemetry_import_request",
  "no_retryable_traces",
  "verify_mismatch_circuit_breaker",
  "unsupported_source_type",
  "throttled",
  "permission_denied",
] as const
export type ImportErrorKey = (typeof importErrorKeys)[number]

export interface WindowEstimate {
  estimated_traces: number
  estimated_raw_bytes: number
  estimated_duration_seconds: number
  media_references_detected: boolean
}

export interface PreflightResult {
  passed: boolean
  blocking_errors: string[]
  warnings: string[]
  estimate: WindowEstimate | null
  memory_headroom: MemoryHeadroom
  checked_at: string
}

type Counts = Record<string, number>

export const nonSuccessDeliveryStates = [
  "delivery_uncertain",
  "rejected",
  "partially_rejected",
  "verify_mismatch",
  "absent_after_write",
  "source_failed",
  "source_changed",
  "span_too_large",
  "id_collision",
  "trace_without_observations",
  "verification_limit_exceeded",
] as const

export interface ImportStage {
  id: number
  stage_from: string
  stage_to: string
  state:
    | "pending"
    | "discovering"
    | "discovered"
    | "split"
    | "fetching"
    | "completed"
    | "failed"
    | "skipped"
  discovered_count: number
  fetched_count: number
  verified_count: number
  failed_count: number
}

export interface ImportJobSummary {
  uuid: string
  space_uuid: string
  target_agent_uuid: string
  target_agent_product?: string
  source_type: string
  source_host: string
  source_project_id: string
  source_project_name: string
  credential_source: "manual" | "space_datasource"
  source_datasource_id: number | null
  source_config: Partial<
    Pick<ConnectionResult, "api_generation" | "scores_api_generation">
  >
  window_from: string
  window_to: string
  rate_limit_rps: number
  mapping_version: number
  id_scheme: number
  state: ImportJobState
  counters: Counts
  last_error_code: string
  gmt_create: string
  gmt_modified: string
  finished_at: string | null
  closed_at: string | null
}

export interface SourceNamespace {
  source_type: string
  canonical_source_origin: string
  source_project_id: string
  target_agent_uuid: string
}

export interface ImportJobDetail extends ImportJobSummary {
  source_namespace: SourceNamespace
  preflight_result: PreflightResult | Record<string, never>
  heartbeat_at: string | null
  journal_pruned_at: string | null
  stages: ImportStage[]
  delivery_breakdown: Counts
  source_completeness_breakdown: Counts
}

export interface ListJobsParams {
  source_type?: string
  page?: number
  pageSize?: number
}

export interface JobList {
  items: ImportJobSummary[]
  total: number
}

export interface VerifiedTracesParams {
  cursor?: string
  limit?: number
  mapped_session_id?: string
}

export interface VerifiedTrace {
  mapped_trace_id: string
  mapped_session_id: string | null
  navigation_from_ms: number
  navigation_to_ms: number
  observed_start_ns: number
  observed_end_ns: number
  expected_span_count: number
  source_completeness: string
  incomplete_source_warning: boolean
  verified_at: string | null
}

export interface VerifiedTraces {
  job_uuid: string
  space_uuid: string
  target_agent_uuid: string
  status:
    | "verified_available"
    | "pending_verification"
    | "unchanged_only"
    | "no_verified_writes"
  already_present_count: number
  non_success_count: number
  items: VerifiedTrace[]
  next_cursor: string | null
  has_more: boolean
}

interface BatchCounters {
  batches_sent: number
  partial_acceptances: number
  rejected_spans: number
  timeouts: number
  retries: number
  backoff_events: number
}

export interface ImportReport {
  job_uuid: string
  space_uuid: string
  target_agent_uuid: string
  source_type: string
  source_namespace: SourceNamespace
  mapping_version: number
  id_scheme: number
  job_state: ImportJobState
  execution_outcome:
    | "completed"
    | "completed_with_errors"
    | "failed"
    | "cancelled"
    | null
  window: { from: string; to: string }
  started_at: string | null
  finished_at: string | null
  closed_at: string | null
  aivision_version: string
  job_settings: { rate_limit_rps: number; api_generation: string | null }
  counts: Counts
  delivery: Counts
  source_completeness: Counts
  verified_totals: {
    traces: number
    spans: number
    known_usage: Record<string, number | null>
    usage_coverage: {
      billable_calls: number
      known_calls: number
      complete: boolean
      unknown_reason: string | null
    }
  }
  batch_audit: BatchCounters & { by_stage: Record<string, BatchCounters> }
  anomalies: Counts
  left_behind: {
    scores_left_behind: number | null
    reason?: string
    window_bounded?: boolean
  }
  non_success_source_trace_ids: Record<
    string,
    { count: number; source_trace_ids: string[]; truncated: boolean }
  >
  non_success_id_cap: number
  non_success_ids_truncated: boolean
}
