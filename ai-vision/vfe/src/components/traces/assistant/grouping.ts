import type { EvidenceRow } from "./evidence"
import { annotateConsecutiveToolFailures } from "./consecutiveFailures.ts"

export type GroupKind = "tool" | "model" | "mcp" | "skill" | "media"

// A parent may report its descendants' usage. Do not add the same observation
// twice or claim an additive subtotal for nested reporters in the same group.
function mayOverlap(ids: string[], parents: Map<string, string | null>) {
  if (ids.length < 2) return false
  const members = new Set(ids)
  if (members.size !== ids.length) return true
  const visited = new Set<string>()
  for (const id of ids) {
    let parent = parents.get(id)
    while (parent && !visited.has(parent)) {
      if (members.has(parent)) return true
      visited.add(parent)
      parent = parents.get(parent)
    }
  }
  return false
}

// Only opaque group numbers go into the AVA interpreter. Keep labels and
// identifiers here so neither can become query code or object property names.
export function groupRows(rows: EvidenceRow[]) {
  const labels: { kind: GroupKind; label: string }[] = []
  const indexes = new Map<string, number>()
  const reporters: string[][] = []
  const parents = new Map(rows.map((row) => [row.id, row.parentId]))
  const toolLabels: (string | null)[] = new Array(rows.length).fill(null)
  const toolGroupIds: (number | null)[] = new Array(rows.length).fill(null)
  const baseRows = rows.map((row, index) => {
    const memberships: number[] = []
    function add(kind: GroupKind, value?: string | null) {
      const label = value?.trim()
      if (!label || /^(unknown|undefined|null|filtered|redacted)$/i.test(label))
        return null
      const key = kind + ":" + label
      let id = indexes.get(key)
      if (id === undefined) {
        id = labels.length
        indexes.set(key, id)
        labels.push({ kind, label })
        reporters.push([])
      }
      memberships.push(id)
      if (row.tokens !== null) reporters[id].push(row.id)
      return { id, label }
    }
    if (row.callType === "tool") {
      const toolGroup = add("tool", row.tool ?? row.name)
      if (toolGroup) {
        toolLabels[index] = toolGroup.label
        toolGroupIds[index] = toolGroup.id
      }
      add("mcp", row.mcp)
    }
    if (row.callType === "model") add("model", row.model)
    add("skill", row.skill)
    if (row.media) for (const kind of new Set(row.media)) add("media", kind)
    return {
      ref: index + 1,
      callType: row.callType ?? "unknown",
      durationMs: row.durationMs,
      tokens: row.tokens,
      status: row.status === "unknown" ? null : row.status,
      startMs: row.startMs,
      skill: !!row.skill,
      media: !!row.media?.length,
      memberships,
    }
  })
  const consecutive = annotateConsecutiveToolFailures(rows, toolLabels)
  const data = baseRows.map((row, index) => ({
    ...row,
    toolGroup: toolGroupIds[index],
    failureRun: consecutive[index].failureRun,
    runSeq: consecutive[index].runSeq,
    runRecovery: consecutive[index].runRecovery,
  }))
  return {
    data,
    labels,
    overlap: reporters.map((ids) => mayOverlap(ids, parents)),
  }
}
