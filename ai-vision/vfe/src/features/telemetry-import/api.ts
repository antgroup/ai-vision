import { ApiBusinessError, api, fetchWithAuth } from "@/lib/api"
import type {
  ConnectionResult,
  CreateJobPayload,
  ImportJobAction,
  ImportJobDetail,
  ImportReadiness,
  ImportReport,
  ImportJobSummary,
  JobList,
  ListJobsParams,
  SourceConnection,
  VerifiedTraces,
  VerifiedTracesParams,
} from "./types"

type Envelope<T> = {
  code: number | string
  message?: string
  error_code?: string
  error_key?: string
  data: T
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object"
    ? (value as Record<string, unknown>)
    : {}
}

function identifier(value: unknown) {
  return typeof value === "string" && /^[a-z][a-z0-9_]{0,95}$/.test(value)
    ? value
    : undefined
}

const aliases: Record<string, string> = {
  source_invalid_credentials: "source_credentials_invalid",
  unauthorized: "source_credentials_invalid",
  unsupported_api_generation: "source_api_generation_unsupported",
}

export function normalizeTelemetryImportErrorKey(rawKey: unknown) {
  const key = identifier(rawKey)
  return key && (Object.hasOwn(aliases, key) ? aliases[key] : key)
}

export function parseTelemetryImportError(error: unknown) {
  const body = record(error)
  const data = record(body.data)
  const status =
    typeof body.statusCode === "number" ? body.statusCode : undefined
  const rawKey =
    identifier(data.error_key) ??
    identifier(data.error_code) ??
    identifier(body.error_key) ??
    identifier(body.error_code) ??
    identifier(body.errorCode) ??
    identifier(body.code) ??
    (body.code === 429 || status === 429 ? "throttled" : undefined)
  const key = normalizeTelemetryImportErrorKey(rawKey)
  const blockers =
    data.blocking_errors ??
    data.blockers ??
    body.blocking_errors ??
    body.blockers
  const message =
    (rawKey && body.message === rawKey) ||
    (key === "telemetry_import_journal_expired" &&
      body.message ===
        "Telemetry import trace journal expired 30 days after job close")
      ? String(body.message)
      : undefined
  const expiredAt =
    key === "telemetry_import_journal_expired" &&
    typeof data.expired_at === "string" &&
    Number.isFinite(Date.parse(data.expired_at))
      ? data.expired_at
      : undefined
  return {
    key,
    status,
    ...(expiredAt ? { expiredAt } : {}),
    blockers: Array.isArray(blockers)
      ? blockers
          .map(normalizeTelemetryImportErrorKey)
          .filter((blocker): blocker is string => blocker !== undefined)
      : [],
    message,
  }
}

function unwrap<T>(response: Envelope<T>): T {
  if (response.code !== 0) {
    throw new ApiBusinessError(
      response.code,
      response.message ?? "",
      undefined,
      response.data,
      undefined,
      undefined,
      response.error_code ?? response.error_key
    )
  }
  return response.data
}

function basePath(spaceId: string) {
  return `/spaces/${encodeURIComponent(spaceId)}/telemetry-imports`
}

function jobPath(spaceId: string, jobUuid: string) {
  return `${basePath(spaceId)}/${encodeURIComponent(jobUuid)}`
}

function withParams(path: string, params: object = {}) {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) search.set(key, String(value))
  }
  return search.size ? `${path}?${search}` : path
}

function get<T>(path: string, signal?: AbortSignal) {
  return api.get<Envelope<T>>(path, { signal, cache: "no-store" }).then(unwrap)
}

function post<T>(path: string, data?: unknown, signal?: AbortSignal) {
  return api.post<Envelope<T>>(path, data, { signal }).then(unwrap)
}

function action(actionName: ImportJobAction) {
  return (spaceId: string, jobUuid: string) =>
    post<ImportJobDetail>(`${jobPath(spaceId, jobUuid)}/${actionName}`)
}

export const telemetryImportApi = {
  getReadiness: (spaceId: string, signal?: AbortSignal) =>
    get<ImportReadiness>(`${basePath(spaceId)}/readiness`, signal),
  testConnection: (
    spaceId: string,
    payload: SourceConnection,
    signal?: AbortSignal
  ) =>
    post<ConnectionResult>(
      `${basePath(spaceId)}/test-connection`,
      payload,
      signal
    ),
  listJobs: (spaceId: string, params?: ListJobsParams, signal?: AbortSignal) =>
    get<JobList>(withParams(basePath(spaceId), params), signal),
  createJob: (spaceId: string, payload: CreateJobPayload) =>
    post<ImportJobDetail>(basePath(spaceId), payload),
  getJob: (spaceId: string, jobUuid: string, signal?: AbortSignal) =>
    get<ImportJobDetail>(jobPath(spaceId, jobUuid), signal),
  checkJob: action("check"),
  startJob: action("start"),
  pauseJob: action("pause"),
  resumeJob: action("resume"),
  cancelJob: action("cancel"),
  retryFailedJob: action("retry-failed"),
  closeJob: action("close"),
  getReport: (spaceId: string, jobUuid: string, signal?: AbortSignal) =>
    get<ImportReport>(`${jobPath(spaceId, jobUuid)}/report`, signal),
  getVerifiedTraces: (
    spaceId: string,
    jobUuid: string,
    params?: VerifiedTracesParams,
    signal?: AbortSignal
  ) =>
    get<VerifiedTraces>(
      withParams(`${jobPath(spaceId, jobUuid)}/verified-traces`, params),
      signal
    ),
  async downloadImportedTraceIds(spaceId: string, jobUuid: string) {
    const response = await fetchWithAuth(
      `${jobPath(spaceId, jobUuid)}/imported-trace-ids`,
      {
        headers: { Accept: "application/x-ndjson, application/json" },
        cache: "no-store",
      }
    )
    if (!response.ok) {
      const body = record(await response.json().catch(() => null))
      throw new ApiBusinessError(
        response.status,
        String(body.message ?? ""),
        response.status,
        body.data,
        undefined,
        undefined,
        identifier(body.error_code ?? body.error_key) ??
          (response.status === 410
            ? "telemetry_import_journal_expired"
            : undefined)
      )
    }
    const filename =
      response.headers
        .get("Content-Disposition")
        ?.match(/filename="([a-zA-Z0-9_-]+\.ndjson)"/)?.[1] ??
      `telemetry-import-${jobUuid}-trace-ids.ndjson`
    return { blob: await response.blob(), filename }
  },
}

export const importJobQueryKey = (spaceId: string, job: string) =>
  ["telemetry-import-job", spaceId, job] as const
export const importJobsQueryKey = (spaceId: string) =>
  ["telemetry-import-jobs", spaceId] as const

export function importReadinessQuery(spaceId: string) {
  return {
    queryKey: ["telemetry-import-readiness", spaceId],
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      telemetryImportApi.getReadiness(spaceId, signal),
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  }
}

export const verifiedTracesQueryKey = (spaceId: string, jobUuid: string) =>
  ["telemetry-import-verified-traces", spaceId, jobUuid] as const

export function isJournalExpired(error: unknown) {
  const { key, status } = parseTelemetryImportError(error)
  return status === 410 || key === "telemetry_import_journal_expired"
}

export function verifiedTracesQuery(
  job: Pick<ImportJobSummary, "space_uuid" | "uuid" | "state">,
  params?: VerifiedTracesParams,
  onJournalExpired?: (error: unknown) => void
) {
  return {
    queryKey: [
      ...verifiedTracesQueryKey(job.space_uuid, job.uuid),
      job.state,
      params,
    ] as const,
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      telemetryImportApi
        .getVerifiedTraces(job.space_uuid, job.uuid, params, signal)
        .catch((error: unknown) => {
          if (isJournalExpired(error)) onJournalExpired?.(error)
          throw error
        }),
    retry: false,
  }
}
