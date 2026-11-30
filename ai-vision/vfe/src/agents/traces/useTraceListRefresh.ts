import { useLayoutEffect, useRef } from "react"
import {
  useQueryClient,
  type FetchStatus,
  type QueryKey,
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

export function useTraceListRefresh({
  refresh,
  queryKey,
  fetchStatus,
  localSort,
  enabled,
}: {
  refresh?: TraceListRefresh
  queryKey: QueryKey
  fetchStatus: FetchStatus
  localSort?: string
  enabled: boolean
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
  }, [enabled, fetchStatus, queryClient, queryKey, refresh, selection])
}
