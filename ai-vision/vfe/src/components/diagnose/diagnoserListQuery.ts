import type { QueryFunctionContext } from "@tanstack/react-query"
import { listDiagnosers } from "./diagnoserApi"

export function diagnoserListFailure(error: unknown) {
  const httpStatus =
    error instanceof Error && "statusCode" in error
      ? error.statusCode
      : undefined
  return { httpStatus, scopeLost: httpStatus === 403 || httpStatus === 404 }
}

export function diagnoserListQuery(
  spaceId: string,
  agentUuid: string,
  refreshTick: number
) {
  return {
    queryKey: ["diagnosers", spaceId, agentUuid, refreshTick] as const,
    enabled: !!spaceId && !!agentUuid,
    // Cancelling a paused retry on navigation can restore the pre-fetch list.
    retry: (failureCount: number, error: unknown) =>
      failureCount < 1 && !diagnoserListFailure(error).scopeLost,
    async queryFn({ client, queryKey }: QueryFunctionContext) {
      const query = client.getQueryCache().find({ queryKey, exact: true })
      const request = query?.promise
      try {
        return await listDiagnosers(spaceId, agentUuid)
      } catch (error) {
        // The response can arrive after navigation. Only the current request
        // may discard this scope's last result, even during automatic retries.
        if (
          diagnoserListFailure(error).scopeLost &&
          query?.state.data !== undefined &&
          query.promise === request
        ) {
          query.setState({
            data: undefined,
            dataUpdatedAt: 0,
            status: "pending",
          })
        }
        throw error
      }
    },
  }
}
