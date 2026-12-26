import type { Diagnoser } from "../types"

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

export interface CategoryOption {
  key: string
  label: string
  children?: CategoryOption[]
}

const legacyCategoryLabels = new Map([
  ["outcome", "diagnose.diagnoser.catOutcome"],
  ["process", "diagnose.diagnoser.catProcess"],
  ["safety", "diagnose.diagnoser.catSafety"],
  ["system", "diagnose.diagnoser.catSystem"],
])

export function directoryCategory(spec: Record<string, unknown>) {
  const path = spec.category_path
  if (
    Array.isArray(path) &&
    path.length &&
    path.every((item) => typeof item === "string" && item.trim())
  )
    return { categoryPath: path.map((item: string) => item.trim()) }
  const category = typeof spec.category === "string" ? spec.category.trim() : ""
  const levels = category.split("/").map((level) => level.trim())
  return {
    categoryPath: !category ? [] : levels.every(Boolean) ? levels : [category],
    legacyCategoryLabelKey: legacyCategoryLabels.get(category),
  }
}

export function categoryPath(spec: Record<string, unknown>): string[] {
  return directoryCategory(spec).categoryPath
}
export function pathStartsWith(path: string[], prefix: string[]) {
  return prefix.every((part, index) => part === path[index])
}

export function matchesDiagnoserName(
  { name, originalName }: Pick<Diagnoser, "name" | "originalName">,
  search: string
) {
  const keyword = search.trim().toLowerCase()
  if (!keyword) return true
  return [name, originalName].some((value) =>
    value?.toLowerCase().includes(keyword)
  )
}

export function changedSpecFields(
  initial: Record<string, unknown>,
  next: Record<string, unknown>
) {
  const changes: Record<string, unknown> = {}
  for (const key of new Set([...Object.keys(initial), ...Object.keys(next)])) {
    if (JSON.stringify(initial[key]) !== JSON.stringify(next[key])) {
      changes[key] = next[key] ?? null
    }
  }
  return changes
}

// Keep fields outside the form and the original representation of legacy defaults.
export function copyDraftSpec(
  source: Record<string, unknown>,
  initial: Record<string, unknown>,
  next: Record<string, unknown>
) {
  const spec = { ...source, ...changedSpecFields(initial, next) }
  if (next.category_path) spec.category_path = next.category_path
  if (!next.model_connection_uuid) delete spec.model_connection_uuid
  return spec
}
