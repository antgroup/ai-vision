import { useId } from "react"
import { useQuery } from "@tanstack/react-query"
import { api, ApiBusinessError } from "@/lib/api"

const INVALID_SIGNATURE = "SHARE_SIGNATURE_INVALID"
const INVALID_SIGNATURE_CODE = 3023
const SHARED_TRACE_UPSTREAM_FAILURE_CODE = 3013

export function useSignedLinkQuery<T>(path: string | null, visit = 0) {
  const readerId = useId()
  const { data, error, isError, isFetching, isPending, refetch } = useQuery({
    // Each open or drill-down validates independently of prior readers.
    queryKey: ["signedLink", readerId, path, visit],
    queryFn: ({ signal }) =>
      api.get<T>(path!, {
        cache: "no-store",
        signal,
        // These endpoints authenticate with the URL signature.
        skipAuthRedirect: true,
        skipAuthRefresh: true,
      }),
    enabled: path !== null,
    gcTime: 0,
    retry: false,
    networkMode: "always",
  })
  return {
    data: isFetching || isError ? undefined : data,
    error,
    isLoading: path !== null && (isFetching || isPending),
    refetch,
  }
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

export function isMissingSharedTraceError(error: unknown) {
  return (
    (error instanceof Error &&
      "statusCode" in error &&
      error.statusCode === 404) ||
    (error instanceof ApiBusinessError &&
      (error.code === 3019 || error.code === 3025))
  )
}
