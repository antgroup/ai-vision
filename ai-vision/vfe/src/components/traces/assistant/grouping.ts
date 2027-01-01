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

function interval(row: EvidenceRow) {
  if (row.toolIntervalNs === null) return
  if (row.toolIntervalNs)
    return {
      start: BigInt(row.toolIntervalNs.start),
      end: BigInt(row.toolIntervalNs.end),
    }
  const { startMs, durationMs } = row
  if (
    startMs === null ||
    durationMs === null ||
    durationMs < 0 ||
    !Number.isFinite(startMs) ||
    !Number.isFinite(durationMs)
  )
    return
  // 只有缺少原始端点的相对时间才可安全换算，纪元时间不能靠毫秒浮点数恢复。
  const offset = Math.round(startMs * 1_000_000)
  const length = Math.round(durationMs * 1_000_000)
  if (!Number.isSafeInteger(offset) || !Number.isSafeInteger(length)) return
  const start = BigInt(offset)
  return { start, end: start + BigInt(length) }
}

export function toolFailureRuns(rows: EvidenceRow[]): ToolFailureRun[] {
  // 同一父级内判断并发。外层工具覆盖子调用的时间段，不会让子调用彼此重叠。
  const calls = rows.flatMap((row, index) =>
    row.callType === "tool"
      ? [
          {
            row,
            ref: index + 1,
            time: interval(row),
            ambiguous: false,
            position: 0,
          },
        ]
      : []
  )
  const siblings = new Map<
    string,
    { last: (typeof calls)[number]; end: bigint }
  >()
  for (const call of calls) {
    const {
      time,
      row: { parentId },
    } = call
    if (!parentId) continue
    const branch = siblings.get(parentId)
    call.position = (branch?.last.position ?? 0) + 1
    const end = branch?.end ?? -1n
    if (time && branch) {
      const previous = branch.last.time
      if (time.start < end || time.start === previous?.start)
        call.ambiguous = true
      if (
        previous &&
        (time.start < previous.end || time.start === previous.start)
      )
        branch.last.ambiguous = true
    }
    siblings.set(parentId, {
      last: call,
      end: time && time.end > end ? time.end : end,
    })
  }

  // 保留原始工具顺序与全局引用。不同父级的调用仍会中断当前序列。
  const runs: ToolFailureRun[] = []
  let pending: ToolFailureRun | undefined
  for (const [i, { row, ref, position, time, ambiguous }] of calls.entries()) {
    const { parentId, tool } = row
    const previous = calls[i - 1]?.row
    if (
      !time ||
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
