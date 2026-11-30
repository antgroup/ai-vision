import { api, ApiBusinessError } from "@/lib/api"

const INVALID_SIGNATURE = "SHARE_SIGNATURE_INVALID"
const INVALID_SIGNATURE_CODE = 3023
const SHARED_TRACE_UPSTREAM_FAILURE_CODE = 3013

export function getSignedLink<T>(path: string, signal: AbortSignal) {
  // These endpoints authenticate with the URL signature.
  return api.get<T>(path, {
    signal,
    skipAuthRedirect: true,
    skipAuthRefresh: true,
  })
}

export function isInvalidSignedLinkError(error: unknown) {
  if (!(error instanceof ApiBusinessError) || error.statusCode !== 401) {
    return false
  }

  return (
    error.code === INVALID_SIGNATURE_CODE ||
    error.message === INVALID_SIGNATURE ||
    (typeof error.data === "object" &&
      error.data !== null &&
      "error_key" in error.data &&
      error.data.error_key === INVALID_SIGNATURE)
  )
}

export function isRetryableSharedTraceError(error: unknown) {
  if (!(error instanceof Error)) return false

  // The share trace endpoint can wrap an upstream trace failure as a 400.
  if (
    error instanceof ApiBusinessError &&
    error.code === SHARED_TRACE_UPSTREAM_FAILURE_CODE
  ) {
    return true
  }

  const status = "statusCode" in error ? error.statusCode : undefined
  return status === undefined || (typeof status === "number" && status >= 500)
}
