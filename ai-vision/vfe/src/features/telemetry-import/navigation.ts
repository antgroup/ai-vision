const path = "/settings/telemetry-import"

export function telemetryImportPath(
  spaceId?: string | null,
  options?: { source?: string; job?: string }
) {
  const search = new URLSearchParams()
  if (spaceId) search.set("spaceId", spaceId)
  if (options?.source) search.set("source", options.source)
  if (options?.job) search.set("job", options.job)
  return search.size ? `${path}?${search}` : path
}

export function isTelemetryImportPath(pathname: string) {
  return pathname === path || pathname === `${path}/`
}

export function canManageTelemetryImport(
  space?: { role?: number | null; permissions?: string[] } | null
) {
  return (
    space?.role === 1 ||
    space?.permissions?.includes("telemetry_history_import.manage") === true
  )
}
