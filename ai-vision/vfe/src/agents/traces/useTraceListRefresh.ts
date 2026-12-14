import { useEffect, useLayoutEffect, useRef } from "react"
import {
  useQuery,
  useQueryClient,
  type FetchStatus,
  type QueryKey,
  type QueryFunctionContext,
} from "@tanstack/react-query"

export type TraceListWindow = readonly [
  from: string,
  to: string,
  refresh: number,
]

export type TraceListRefresh = {
  requestedTick: number
  manualTick: number
  timeSelectionKey: string
  admit: () => void
}

// List keys end with the request window and refresh generation. The other
// fields identify the selected list independently of polling.
function traceListSelection(queryKey: QueryKey) {
  return JSON.stringify(queryKey.slice(0, -1))
}

export function keepTraceListPage<T>(
  queryKey: QueryKey,
  previousData: T | undefined,
  previousQueryKey: QueryKey | undefined
) {
  if (
    previousQueryKey &&
    traceListSelection(queryKey) === traceListSelection(previousQueryKey)
  ) {
    return previousData
  }
}

// Keep one observer per user selection. A newer list can arrive while its
// previews or facet options are loading. Finish the active request, then fetch
// the latest window and IDs while the successful result remains visible.
export function useTraceListDetailsQuery<T>({
  request,
  queryFn,
  ...options
}: {
  queryKey: QueryKey
  request: QueryKey
  queryFn: (context: QueryFunctionContext) => Promise<T>
  enabled: boolean
  retry?: boolean
}) {
  const { queryKey, enabled } = options
  const requestKey = JSON.stringify([queryKey, request])
  const failedAttempt = useRef<{ requestKey: string; error: unknown } | null>(
    null
  )
  const { data, error, isError, isFetching, fetchStatus, refetch } = useQuery({
    ...options,
    queryFn: async (context) => {
      try {
        const value = await queryFn(context)
        // React Query accepts or discards the batch marker with its response.
        return { requestKey, value }
      } catch (error) {
        failedAttempt.current = { requestKey, error }
        throw error
      }
    },
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  })
  const completedRequest = data?.requestKey
  useEffect(() => {
    if (!enabled || fetchStatus !== "idle" || completedRequest === requestKey)
      return
    // Leave a failed batch to the query's retry policy or the user's Retry.
    // A cancelled request reverts to the previous cached result and error.
    const failure = failedAttempt.current
    if (
      isError &&
      failure?.requestKey === requestKey &&
      failure.error === error
    )
      return
    void refetch({ cancelRefetch: false })
  }, [
    enabled,
    fetchStatus,
    completedRequest,
    requestKey,
    isError,
    error,
    refetch,
  ])
  return { data: data?.value, isError, isFetching, refetch }
}

export function useTraceListRefresh({
  refresh,
  queryKey,
  fetchStatus,
  localSort,
  enabled,
  suspendTimer = false,
}: {
  refresh?: TraceListRefresh
  queryKey: QueryKey
  fetchStatus: FetchStatus
  localSort?: string
  enabled: boolean
  suspendTimer?: boolean
}) {
  const queryClient = useQueryClient()
  const selection = JSON.stringify([traceListSelection(queryKey), localSort])
  const last = useRef({
    requestedTick: refresh?.requestedTick,
    manualTick: refresh?.manualTick,
    selection,
    pendingManual: false,
  })

  // Commit an admitted window before the next user action can target a list key.
  useLayoutEffect(() => {
    if (!refresh) return
    const { requestedTick, manualTick, admit } = refresh
    const previous = last.current
    const manual = manualTick !== previous.manualTick
    const timer = requestedTick !== previous.requestedTick
    const sameSelection = selection === previous.selection
    last.current = {
      requestedTick,
      manualTick,
      selection,
      pendingManual: false,
    }

    if (!enabled || !sameSelection) return
    // Stop also supersedes any refresh queued before the stop. A new
    // explicit refresh can still admit a new window.
    if (suspendTimer && !manual) return
    const pendingManual = manual || previous.pendingManual
    if (!timer && !pendingManual) return
    // The cache may have started a fetch since the observer rendered.
    const busy =
      fetchStatus !== "idle" ||
      queryClient.getQueryState(queryKey)?.fetchStatus !== "idle"
    if (busy) {
      // Timer ticks are covered by the active request. Keep an explicit
      // refresh queued for this selection until the request settles.
      last.current.pendingManual = pendingManual
      return
    }
    admit()
  }, [
    enabled,
    fetchStatus,
    queryClient,
    queryKey,
    refresh,
    selection,
    suspendTimer,
  ])
}
