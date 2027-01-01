import type { EvidenceRow } from "./evidence.ts"
import { groupLabel } from "./grouping.ts"

export const MIN_RUN = 2

type Tool = {
  label: string
  service: string | null
  mcp: string | null
  toolErrors: number
  toolKnown: number
}

export type ConsecutiveRun = Tool & {
  refs: number[]
  start: number
  end: number
  success: { ref: number; position: number } | null
}

export type ConsecutiveSummary = {
  runs: ConsecutiveRun[]
  tools: number
  eligible: number
}

type Sibling = {
  row: EvidenceRow
  ref: number
  tool?: Tool
  start: bigint | null
}

function nanos(ms: number) {
  return BigInt(Math.round(ms * 1_000_000))
}

function orderTime(row: EvidenceRow) {
  if (row.startNs !== undefined) return BigInt(row.startNs)
  if (row.startMs !== null) return nanos(row.startMs)
  // End and duration can place a barrier, never establish a reported start.
  if (row.endNs !== undefined && row.durationMs !== null)
    return BigInt(row.endNs) - nanos(row.durationMs)
  return null
}

function ambiguousRefs(siblings: Sibling[]) {
  if (siblings.some(({ row, start }) => row.startMs === null && start !== null))
    siblings.sort((a, b) => {
      if (a.start === b.start) return 0
      if (a.start === null) return 1
      return b.start === null || a.start < b.start ? -1 : 1
    })
  const ambiguous = new Set<number>()
  let previous: Sibling | undefined
  let maxEnd: bigint | null = null
  for (const call of siblings) {
    const { row, ref, start } = call
    if (row.callType !== "tool") continue
    if (row.parentMissing || row.startMs === null) ambiguous.add(ref)
    if (start === null) continue
    if (previous?.start === start || (maxEnd !== null && start < maxEnd)) {
      if (previous) ambiguous.add(previous.ref)
      ambiguous.add(ref)
    }
    previous = call
    const end =
      row.endNs !== undefined
        ? BigInt(row.endNs)
        : row.durationMs === null
          ? null
          : start + nanos(row.durationMs)
    if (end !== null && (maxEnd === null || end > maxEnd)) maxEnd = end
  }
  return ambiguous
}

export function detectConsecutiveToolFailures(
  rows: readonly EvidenceRow[]
): ConsecutiveSummary {
  const tools = new Map<string, Tool>()
  const parents = new Map<string, Sibling[]>()
  let eligible = 0
  for (const [index, row] of rows.entries()) {
    if (row.callType === "model") continue
    let tool: Tool | undefined
    if (row.callType === "tool" && !row.toolMasked) {
      const label = groupLabel(row.toolTarget?.tool ?? row.tool ?? row.name)
      if (label) {
        const service = groupLabel(row.service)
        const mcp = groupLabel(row.toolTarget?.mcp ?? row.mcp)
        const key = JSON.stringify([service, mcp, label])
        tool = tools.get(key)
        if (!tool) {
          tool = { label, service, mcp, toolErrors: 0, toolKnown: 0 }
          tools.set(key, tool)
        }
        if (row.status !== "unknown") tool.toolKnown++
        if (row.status === "error") tool.toolErrors++
      }
    }
    if (!row.parentId) continue
    const siblings = parents.get(row.parentId) ?? []
    siblings.push({ row, ref: index + 1, tool, start: orderTime(row) })
    parents.set(row.parentId, siblings)
  }

  const runs: ConsecutiveRun[] = []
  const matched = new Set<Tool>()
  for (const siblings of parents.values()) {
    const unordered = ambiguousRefs(siblings)
    let position = 0
    let active: Tool | undefined
    let refs: number[] = []
    let start = 0
    function finish(success: ConsecutiveRun["success"] = null) {
      if (active && refs.length >= MIN_RUN) {
        matched.add(active)
        runs.push({
          ...active,
          refs,
          start,
          end: start + refs.length - 1,
          success,
        })
      }
      active = undefined
      refs = []
    }
    for (const { row, ref, tool } of siblings) {
      if (row.callType === "tool") position++
      if (!tool || unordered.has(ref) || row.status === "unknown") {
        finish()
        continue
      }
      eligible++
      if (row.status === "error") {
        if (tool !== active) {
          finish()
          active = tool
          start = position
        }
        refs.push(ref)
      } else {
        finish(tool === active ? { ref, position } : null)
      }
    }
    finish()
  }
  runs.sort((a, b) => b.refs.length - a.refs.length || a.refs[0] - b.refs[0])
  return { runs, tools: matched.size, eligible }
}
