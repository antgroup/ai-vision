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

function identified(value?: string | null) {
  const label = value?.trim()
  if (label && !/^(unknown|undefined|null|filtered|redacted)$/i.test(label))
    return label
}

export type FailureRun = {
  label: string
  service?: string
  // Position among the tool calls under one parent, not a trace reference.
  first: number
  refs: number[]
  successRef?: number
}

// Compare neighbors under each parent in start order. Calls that overlap, or
// share a start, take one slot together because either could have come first.
// An unknown end overlaps every later call. Only tool calls take a position, so
// the model call that decides on a retry does not split the attempts around it.
export function failureRuns(rows: EvidenceRow[]): FailureRun[] {
  const branches = new Map<string, { row: EvidenceRow; ref: number }[]>()
  for (const [index, row] of rows.entries()) {
    if (row.callType !== "tool" || !row.parentId) continue
    const calls = branches.get(row.parentId) ?? []
    calls.push({ row, ref: index + 1 })
    branches.set(row.parentId, calls)
  }
  const runs: FailureRun[] = []
  for (const calls of branches.values()) {
    const slots: (typeof calls)[] = []
    let start = -1
    let until = -1
    for (const call of calls) {
      const { interval } = call.row
      // A call with no known start could belong between any two others.
      if (!interval) {
        slots.length = 0
        break
      }
      if (interval.start < until || interval.start === start)
        slots.at(-1)?.push(call)
      else slots.push([call])
      start = interval.start
      until = Math.max(until, interval.end ?? Infinity)
    }
    let position = 0
    let run: FailureRun | undefined
    for (const slot of slots) {
      const [{ row, ref }] = slot
      const label =
        slot.length === 1 && !row.parentMissing
          ? identified(row.tool ?? row.name)
          : undefined
      const same = run?.label === label && run?.service === row.service
      if (label && row.status === "error") {
        if (!run || !same) {
          run = { label, service: row.service, first: position + 1, refs: [] }
          runs.push(run)
        }
        run.refs.push(ref)
      } else {
        if (run && same && row.status === "ok") run.successRef = ref
        run = undefined
      }
      position += slot.length
    }
  }
  return runs
    .filter(({ refs }) => refs.length > 1)
    .sort((a, b) => a.refs[0] - b.refs[0])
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
      const label = identified(value)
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
