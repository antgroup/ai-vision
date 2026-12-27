import { useQuery } from "@tanstack/react-query"
import { getSpaceAgents } from "@/agents/lib/observabilityV2Api"
import { verifiedTracesQueryKey } from "./api"

// Share a job-local snapshot with the heading without changing the selected Agent.
// Refresh job invalidates this prefix, while journal polling updates only its page.
export function useImportAgents(
  spaceId: string,
  jobUuid: string,
  enabled: boolean
) {
  return useQuery({
    queryKey: [...verifiedTracesQueryKey(spaceId, jobUuid), "agents"],
    queryFn: ({ signal }) => getSpaceAgents(spaceId, signal),
    enabled,
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
}
