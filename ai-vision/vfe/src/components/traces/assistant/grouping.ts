import type { EvidenceRow } from "./evidence"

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
  const parentIndexes = new Map<string, number>()
  const services: (string | undefined)[] = [undefined]
  const serviceIndexes = new Map<string, number>()
  const validLabel = (value?: string | null) => {
    const label = value?.trim()
    return label && !/^(unknown|undefined|null|filtered|redacted)$/i.test(label)
      ? label
      : undefined
  }
  const data = rows.map((row, index) => {
    const memberships: number[] = []
    function add(kind: GroupKind, value?: string | null): number | null {
      const label = validLabel(value)
      if (!label) return null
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
      return id
    }
    let toolKey: number | null = null
    if (row.callType === "tool") {
      toolKey = add("tool", row.tool ?? row.name)
      add("mcp", row.mcp)
    }
    if (row.callType === "model") add("model", row.model)
    add("skill", row.skill)
    if (row.media) for (const kind of new Set(row.media)) add("media", kind)
    let parentKey: number | null = 0
    if (row.parentMissing) {
      parentKey = null
    } else if (row.parentId !== null) {
      let id = parentIndexes.get(row.parentId)
      if (id === undefined) {
        id = parentIndexes.size + 1
        parentIndexes.set(row.parentId, id)
      }
      parentKey = id
    }
    const serviceLabel = validLabel(row.service)
    let serviceKey = 0
    if (serviceLabel) {
      let id = serviceIndexes.get(serviceLabel)
      if (id === undefined) {
        id = services.length
        serviceIndexes.set(serviceLabel, id)
        services.push(serviceLabel)
      }
      serviceKey = id
    }
    return {
      ref: index + 1,
      callType: row.callType ?? "unknown",
      durationMs: row.durationMs,
      tokens: row.tokens,
      status: row.status === "unknown" ? null : row.status,
      startMs: row.startMs,
      skill: !!row.skill,
      media: !!row.media?.length,
      parentKey,
      serviceKey,
      toolKey,
      memberships,
    }
  })
  return {
    data,
    labels,
    services,
    overlap: reporters.map((ids) => mayOverlap(ids, parents)),
  }
}
