export const managementStatuses = ["上线", "调试中", "下线"] as const
export type ManagementStatus = (typeof managementStatuses)[number]

export const statusKeys = {
  上线: "diagnose.diagnoser.management.online",
  调试中: "diagnose.diagnoser.management.debugging",
  下线: "diagnose.diagnoser.management.offline",
  unknown: "diagnose.diagnoser.management.unknown",
}
export function managementStatus(value: unknown): ManagementStatus | "unknown" {
  return managementStatuses.find((status) => status === value) ?? "unknown"
}

export function categoryPath(spec: Record<string, unknown>): string[] {
  const path = spec.category_path
  if (
    Array.isArray(path) &&
    path.length &&
    path.every((item) => typeof item === "string" && item.trim())
  )
    return path.map((item) => item.trim())
  return typeof spec.category === "string" && spec.category.trim()
    ? [spec.category.trim()]
    : []
}
export function pathStartsWith(path: string[], prefix: string[]) {
  return prefix.every((part, index) => part === path[index])
}
