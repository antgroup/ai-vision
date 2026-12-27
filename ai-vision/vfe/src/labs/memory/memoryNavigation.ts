import {
  buildAgentScopedUrl,
  getAgentProductFromSearch,
  getAgentUuidFromSearch,
  getSpaceIdFromSearch,
} from "@/agents/lib/agentDashboardRoute"

export function powerContextAccess(permissions: readonly string[] = []) {
  if (permissions.includes("space.settings.manage")) return "manage"
  if (permissions.includes("telemetry.trace.read_sensitive")) return "browse"
  return null
}

export function isPowerContextView({
  pathname,
  search,
}: Pick<Location, "pathname" | "search">) {
  return (
    pathname === "/labs/memory" &&
    new URLSearchParams(search).get("view") === "powercontext"
  )
}

// Keep the observation window and Agent identity across views. The server
// drawer's server/tab parameters belong to the catalogue only.
export function memoryUrl(search: string, view?: "powercontext") {
  const current = new URLSearchParams(search)
  const params = new URLSearchParams()
  if (view) params.set("view", view)
  for (const key of ["range", "from", "to"]) {
    const value = current.get(key)
    if (value) params.set(key, value)
  }
  return buildAgentScopedUrl(
    "/labs/memory",
    getAgentProductFromSearch(search) ?? "",
    params.toString(),
    getAgentUuidFromSearch(search),
    getSpaceIdFromSearch(search)
  )
}

export function powerContextUrl(search: string) {
  return memoryUrl(search, "powercontext")
}
