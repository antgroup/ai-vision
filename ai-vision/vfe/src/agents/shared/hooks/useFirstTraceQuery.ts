import { useMemo } from "react"
import { useQuery, useQueryClient } from "@tanstack/react-query"

import {
  isTraceBusyError,
  isTracePreparationError,
  traceListRetryPolicy,
} from "@/agents/traces/tracePreparation"
import { nativeApi } from "@/components/traces-otel/api"
import { ApiBusinessError, throwOnApiError } from "@/lib/api"

function preparationWindow(error: unknown) {
  if (!(error instanceof ApiBusinessError)) return
  const { from, to } = (error.data ?? {}) as { from?: unknown; to?: unknown }
  if (
    typeof from === "number" &&
    typeof to === "number" &&
    Number.isSafeInteger(from) &&
    Number.isSafeInteger(to) &&
    from < to
  )
    return { from, to }
}

// A manual retry gets a new AbortSignal, but a stopped 3039 still belongs to
// the same preparation. Keep it until completion or a scope change.
function createFirstTraceCheck(
  spaceId: string,
  product: string,
  agentUuid?: string | null
) {
  let pending: ReturnType<typeof preparationWindow>
  return async (signal: AbortSignal) => {
    try {
      const response = await nativeApi.post<{
        code: number
        message?: string
        data: { meta: { totalItems: number } }
      }>(
        `/spaces/${spaceId}/signoz/traces/list`,
        {
          page: 1,
          limit: 1,
          agent_product: product,
          agent_uuid: agentUuid,
          ...(pending ?? {
            from: new Date(Date.now() - 30 * 60_000).toISOString(),
          }),
        },
        { signal }
      )
      const count = throwOnApiError(response).data.meta.totalItems
      if (!signal.aborted) pending = undefined
      return count
    } catch (error) {
      if (!signal.aborted) {
        if (isTracePreparationError(error) || isTraceBusyError(error))
          pending ??= preparationWindow(error)
        else pending = undefined
      }
      throw error
    }
  }
}

export function useFirstTraceQuery({
  queryKeyPrefix,
  spaceId,
  product,
  agentUuid,
  poll,
  beforeRequest,
  retryOtherErrors,
}: {
  queryKeyPrefix: string[]
  spaceId: string
  product: string
  agentUuid?: string | null
  poll: boolean
  beforeRequest?: () => Promise<unknown>
  retryOtherErrors?: boolean
}) {
  const client = useQueryClient()
  const queryKey = [...queryKeyPrefix, spaceId, product, agentUuid]
  const check = useMemo(
    () => createFirstTraceCheck(spaceId, product, agentUuid),
    [spaceId, product, agentUuid]
  )
  const policy = traceListRetryPolicy(client, queryKey, { retryOtherErrors })
  return useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      if (beforeRequest) await beforeRequest()
      return check(signal)
    },
    enabled: !!spaceId && !!agentUuid,
    ...policy,
    retry: (attempt, error) =>
      (!isTracePreparationError(error) || !!preparationWindow(error)) &&
      policy.retry(attempt, error),
    refetchOnWindowFocus: ({ state }) => state.status !== "error",
    refetchOnReconnect: ({ state }) => state.status !== "error",
    refetchInterval: ({ state }) =>
      poll &&
      state.fetchStatus === "idle" &&
      state.status === "success" &&
      state.data === 0
        ? 5000
        : false,
  })
}
