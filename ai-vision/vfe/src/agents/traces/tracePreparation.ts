import type { QueryClient, QueryKey } from "@tanstack/react-query"
import { ApiBusinessError } from "@/lib/api"

export function isTraceCapacityError(
  error: unknown
): error is ApiBusinessError {
  return error instanceof ApiBusinessError && Number(error.code) === 3036
}

export function isTraceBusyError(error: unknown): boolean {
  return error instanceof ApiBusinessError && Number(error.code) === 3037
}

export function isTracePreparationError(
  error: unknown
): error is ApiBusinessError {
  return error instanceof ApiBusinessError && Number(error.code) === 3039
}

export function isTracePreparationFailed(
  error: unknown
): error is ApiBusinessError {
  return error instanceof ApiBusinessError && Number(error.code) === 3040
}

// An exact ID is inspected synchronously (3036). A prepared window reports
// the same limit as a failed job (3040). Both codes also have other causes.
export function isTraceContentInspectionLimit(error: unknown): boolean {
  if (!isTraceCapacityError(error) && !isTracePreparationFailed(error))
    return false
  const { data } = error
  return (
    data !== null &&
    typeof data === "object" &&
    "reason" in data &&
    data.reason === "content_inspection_limit"
  )
}

export function isTracePreparationRangeError(error: unknown): boolean {
  return error instanceof ApiBusinessError && Number(error.code) === 3041
}

// Check short jobs promptly, then ease off. The usual 2s server minimum
// gives 122s of scheduled waits without increasing the 15-poll request cap.
const MAX_PREPARATION_DELAY = 10_000
function preparationDelay(attempt: number, error: ApiBusinessError) {
  const seconds = error.retryAfter?.trim() ?? ""
  const minimum = /^\d+$/.test(seconds) ? Number(seconds) * 1_000 : 0
  return Math.max(
    minimum,
    2_000,
    Math.min(MAX_PREPARATION_DELAY, attempt * 2_000)
  )
}

// Create one policy per query. TanStack Query captures both callbacks for
// the fetch, counts all failures together and starts a fresh fetch at zero.
export function traceListRetryPolicy(
  queryClient: QueryClient,
  queryKey: QueryKey,
  { retryOtherErrors = true }: { retryOtherErrors?: boolean } = {}
) {
  let busyRetries = 0
  let otherRetries = 0
  const pollAttempt = (failures: number) =>
    Math.max(0, failures - busyRetries - otherRetries)

  return {
    retry(failureCount: number, error: Error) {
      if (failureCount === 0) {
        busyRetries = 0
        otherRetries = 0
      }
      if (
        isTraceCapacityError(error) ||
        isTracePreparationFailed(error) ||
        isTracePreparationRangeError(error)
      )
        return false
      if (isTracePreparationError(error)) {
        const attempt = pollAttempt(failureCount)
        return (
          attempt < 15 &&
          preparationDelay(attempt, error) <= MAX_PREPARATION_DELAY
        )
      }
      if (isTraceBusyError(error)) {
        if (busyRetries) return false
        busyRetries++
        return true
      }
      if (!retryOtherErrors || failureCount > 0) return false
      otherRetries++
      return true
    },
    retryDelay(failureCount: number, error: Error) {
      if (isTracePreparationError(error))
        return preparationDelay(pollAttempt(failureCount), error)
      // A retryable non-poll error always gets its first retry delay, even
      // when it follows several preparation polls.
      const configured =
        queryClient.getQueryDefaults(queryKey).retryDelay ??
        queryClient.getDefaultOptions().queries?.retryDelay
      return typeof configured === "function"
        ? configured(0, error)
        : (configured ?? 1_000)
    },
  }
}
