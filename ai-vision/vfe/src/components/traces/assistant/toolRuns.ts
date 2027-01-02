import type { EvidenceRow } from "./evidence"
import { parseTimestampNs } from "../../traces-otel/format.ts"

interface Timing {
  start: bigint | null
  end?: string | null
  durationNs?: number | string
  service: unknown
}

function endTime({ start, end, durationNs }: Timing) {
  if (end) return parseTimestampNs(end)
  if (start === null || durationNs === undefined) return null
  if (typeof durationNs === "number" && !Number.isSafeInteger(durationNs))
    return null
  return /^\d+$/.test(String(durationNs)) ? start + BigInt(durationNs) : null
}

/** Mark neighbouring calls on newly projected rows. Keep the service names
 * and exact timestamps local to this pass, outside AVA and model inputs. */
export function markToolSequences(
  rows: EvidenceRow[],
  timing: (index: number) => Timing
) {
  const siblings = new Map<string, number[]>()
  const ids = new Set<string>()
  const duplicate = new Set<string>()
  rows.forEach(({ id, parentId }, i) => {
    if (ids.has(id)) duplicate.add(id)
    ids.add(id)
    if (!parentId) return
    const group = siblings.get(parentId)
    if (group) group.push(i)
    else siblings.set(parentId, [i])
  })

  for (const [parent, indexes] of siblings) {
    if (indexes.length < 2 || !ids.has(parent) || duplicate.has(parent))
      continue
    // An unplaced sibling could have occurred anywhere in this sequence.
    const times = indexes.map(timing)
    if (times.some((t) => t.start === null)) continue
    let through = -1n
    let previous:
      | { row: EvidenceRow; service: string; index: number }
      | undefined
    for (const [j, i] of indexes.entries()) {
      const row = rows[i]
      const time = times[j]
      const start = time.start!
      const end = endTime(time)
      const next = times[j + 1]?.start
      // Keep the furthest end, including unrelated and enclosing calls.
      // A tie or overlap disqualifies both sides, even zero-length calls.
      const ambiguous =
        start < through ||
        start === times[j - 1]?.start ||
        (typeof next === "bigint" &&
          (start === next || (end !== null && next < end)))
      if (end === null || end < start) break
      if (end > through) through = end
      const service =
        typeof time.service === "string" ? time.service.trim() : ""
      if (
        ambiguous ||
        row.parentMissing ||
        row.callType !== "tool" ||
        !row.id ||
        row.id === parent ||
        duplicate.has(row.id) ||
        (!service && !row.mcp) ||
        !row.tool?.trim() ||
        row.status === "unknown"
      ) {
        previous = undefined
        continue
      }
      if (
        previous &&
        previous.service === service &&
        previous.row.mcp === row.mcp &&
        previous.row.tool === row.tool
      ) {
        previous.row.toolSequence ??= previous.index + 1
        row.toolSequence = previous.row.toolSequence
      }
      previous = { row, service, index: i }
    }
  }
}

export interface ToolFailureRun {
  failures: number[]
  nextSuccess?: number
}

/** Local one-based references, independent of the capped group citations. */
export function toolFailureRuns(rows: EvidenceRow[]) {
  const result = new Map<string, ToolFailureRun[]>()
  const active = new Map<number, ToolFailureRun>()
  rows.forEach(({ toolSequence, tool, status }, i) => {
    if (!toolSequence || !tool) return
    const run = active.get(toolSequence)
    if (status !== "error") {
      if (run && status === "ok") run.nextSuccess = i + 1
      active.delete(toolSequence)
    } else if (!run) {
      active.set(toolSequence, { failures: [i + 1] })
    } else {
      run.failures.push(i + 1)
      if (run.failures.length === 2) {
        const key = tool.trim()
        const matches = result.get(key)
        if (matches) matches.push(run)
        else result.set(key, [run])
      }
    }
  })
  return result
}
