import type { SkillOverview, SkillStat } from "./types"

export function knownCount(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? value
    : null
}

/** Use the full-window, name-keyed catalogue, never the bounded history preview. */
export function skillFailureSummary(
  stats: ReadonlyMap<string, Pick<SkillStat, "failedReads" | "errors">>,
  overview?: Pick<SkillOverview, "skillCount" | "failedReads" | "errors">
) {
  function category(field: "failedReads" | "errors") {
    const names = new Set<string>()
    let complete = overview?.skillCount === stats.size
    let sum = 0
    for (const [name, stat] of stats) {
      const count = knownCount(stat[field])
      if (count === null) {
        complete = false
        continue
      }
      sum += count
      if (count > 0) names.add(name)
    }
    // Legacy summaries can omit a total. Only a complete set of counters
    // supports reconstructing it. Known matches are still filterable.
    return {
      names,
      affected: complete ? names.size : null,
      total:
        overview?.[field] === undefined && complete
          ? sum
          : knownCount(overview?.[field]),
    }
  }
  const read = category("failedReads")
  const invocation = category("errors")
  return {
    read,
    invocation,
    all: new Set([...read.names, ...invocation.names]),
  }
}

export type SkillFailureSummary = ReturnType<typeof skillFailureSummary>
