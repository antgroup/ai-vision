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
  const data = rows.map((row, index) => {
    const memberships: number[] = []
    function add(kind: GroupKind, value?: string | null) {
      const label = value?.trim()
      if (!label || /^(unknown|undefined|null|filtered|redacted)$/i.test(label))
        return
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

export type ToolFailureRun = {
  first: number
  refs: number[]
  successRef?: number
}

export function toolFailureRuns(rows: EvidenceRow[]): ToolFailureRun[] {
  // 先保留所有工具事件，再检查相邻关系。按工具或状态提前过滤会拼接不连续的失败。
  const calls = rows.flatMap((row, index) =>
    row.callType === "tool" ? [{ row, ref: index + 1 }] : []
  )
  const positions = new Map<string, number>()
  const runs: ToolFailureRun[] = []
  let pending: ToolFailureRun | undefined
  let busyUntil = -Infinity
  for (const [i, { row, ref }] of calls.entries()) {
    const { startMs, durationMs, parentId, tool } = row
    const position = parentId ? (positions.get(parentId) ?? 0) + 1 : 0
    if (parentId) positions.set(parentId, position)
    const previous = calls[i - 1]?.row
    const next = calls[i + 1]?.row.startMs
    if (
      startMs === null ||
      durationMs === null ||
      durationMs < 0 ||
      !Number.isFinite(startMs) ||
      !Number.isFinite(durationMs)
    ) {
      pending = undefined
      continue
    }
    // 同时排除重叠区间的两端。长调用还可能覆盖后面的多个短调用。
    const end = startMs + durationMs
    const ambiguous =
      startMs < busyUntil ||
      previous?.startMs === startMs ||
      (typeof next === "number" && (next <= startMs || next < end))
    busyUntil = Math.max(busyUntil, end)
    if (
      ambiguous ||
      !parentId ||
      row.parentMissing ||
      !tool?.trim() ||
      /^(unknown|undefined|null|filtered|redacted)$/i.test(tool.trim()) ||
      !row.id
    ) {
      pending = undefined
      continue
    }
    if (
      parentId !== previous?.parentId ||
      tool !== previous?.tool ||
      row.mcp !== previous?.mcp ||
      row.service !== previous?.service
    )
      pending = undefined
    if (row.status === "error") {
      pending ??= { first: position, refs: [] }
      pending.refs.push(ref)
      if (pending.refs.length === 2) runs.push(pending)
    } else {
      if (row.status === "ok" && pending && pending.refs.length >= 2)
        pending.successRef = ref
      pending = undefined
    }
  }
  return runs
}
