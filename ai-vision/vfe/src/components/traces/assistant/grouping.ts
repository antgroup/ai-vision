import { isVisibleTraceTag } from "../../traces-otel/format.ts"
import type { EvidenceRow } from "./evidence"

export type GroupKind = "tool" | "model" | "mcp" | "skill" | "media"

function groupLabel(value?: string | null) {
  const label = value?.trim()
  if (label && !/^(unknown|undefined|null|filtered|redacted)$/i.test(label))
    return label
}

export type ToolFailureRun = {
  // Positions count sibling tools. References address the original span list.
  first: number
  refs: number[]
  successRef?: number
}

function knownIdentity(value?: string) {
  const label = groupLabel(value)
  return (
    label && isVisibleTraceTag(label) && !/^unknown_service(?:$|:)/i.test(label)
  )
}

// Mark both sides of a tie or overlap, including short calls inside a longer
// sibling's interval. A rounded latency can hide an overlap in Langfuse.
function toolOrder(rows: EvidenceRow[]) {
  const ids = new Map<string, number>()
  const untimed = new Set<string>()
  const ambiguous = new Set<EvidenceRow>()
  const siblings = new Map<
    string,
    { last: EvidenceRow; start: bigint; until: bigint }
  >()
  for (const row of rows) {
    ids.set(row.id, (ids.get(row.id) ?? 0) + 1)
    if (row.callType !== "tool" || !row.parentId) continue
    if (row.startMs === null) {
      // A missing start sorts last but could interrupt any pair under this parent.
      untimed.add(row.parentId)
      continue
    }
    const start = BigInt(row.startNs ?? Math.round(row.startMs * 1e6))
    const duration =
      row.durationMs === null ? null : Math.round(row.durationMs * 1e6)
    let end = row.endNs === undefined ? null : BigInt(row.endNs)
    if (end === null && duration !== null && Number.isSafeInteger(duration))
      end = start + BigInt(duration)
    if (end === null || end < start) ambiguous.add(row)
    const prior = siblings.get(row.parentId)
    if (prior && (start <= prior.start || start < prior.until)) {
      ambiguous.add(prior.last)
      ambiguous.add(row)
    }
    const until = end ?? start
    siblings.set(row.parentId, {
      last: row,
      start,
      until: prior && prior.until > until ? prior.until : until,
    })
  }
  return { ids, untimed, ambiguous }
}

// Scan the original start order. Grouping or filtering first would hide
// interruptions and could make unrelated failures look consecutive.
export function toolFailureRuns(rows: EvidenceRow[]) {
  const { ids, untimed, ambiguous } = toolOrder(rows)
  const runs: ToolFailureRun[] = []
  const positions = new Map<string, number>()
  let pending: ToolFailureRun | undefined
  for (const [index, row] of rows.entries()) {
    if (row.callType !== "tool" || !row.parentId) {
      pending = undefined
      continue
    }
    const position = (positions.get(row.parentId) ?? 0) + 1
    positions.set(row.parentId, position)
    if (
      row.parentMissing ||
      row.parentId === row.id ||
      ids.get(row.parentId) !== 1 ||
      !row.id?.trim() ||
      ids.get(row.id) !== 1 ||
      !knownIdentity(row.service) ||
      !knownIdentity(row.tool) ||
      untimed.has(row.parentId) ||
      ambiguous.has(row)
    ) {
      pending = undefined
      continue
    }
    const previous = rows[index - 1]
    if (
      pending &&
      (row.parentId !== previous.parentId ||
        row.service !== previous.service ||
        row.tool?.trim() !== previous.tool?.trim() ||
        row.mcp !== previous.mcp)
    )
      pending = undefined
    if (row.status !== "error") {
      if (pending && row.status === "ok") pending.successRef = index + 1
      pending = undefined
      continue
    }
    pending ??= { first: position, refs: [] }
    pending.refs.push(index + 1)
    if (pending.refs.length === 2) runs.push(pending)
  }
  return runs
}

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
  const data = rows.map((row, index) => {
    const memberships: number[] = []
    function add(kind: GroupKind, value?: string | null) {
      const label = groupLabel(value)
      if (!label) return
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
    }
    if (row.callType === "tool") {
      add("tool", row.tool ?? row.name)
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
  return {
    data,
    labels,
    overlap: reporters.map((ids) => mayOverlap(ids, parents)),
  }
}
