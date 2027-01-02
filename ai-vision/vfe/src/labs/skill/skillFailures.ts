import type { SkillOverview, SkillStat } from "./types"

type FailureCounts = Partial<Pick<SkillStat, "errors" | "failedReads">>

function isCount(value: number | undefined): value is number {
  return value !== undefined && Number.isSafeInteger(value) && value >= 0
}

/** Use the same unique catalogue names as the cards. A bounded history
 * preview cannot establish either full-window totals or affected names. */
export function skillFailures(
  byName: ReadonlyMap<string, FailureCounts>,
  overview?: Partial<SkillOverview>
) {
  function category(field: keyof FailureCounts) {
    const names = new Set<string>()
    let known = 0
    let complete = (overview?.skillCount ?? byName.size) === byName.size
    for (const [name, stat] of byName) {
      const count = stat[field]
      if (!isCount(count)) {
        complete = false
        continue
      }
      if (count > 0) names.add(name)
      known += count
    }
    const total = overview?.[field]
    // An aggregate may cover more rows than the names supplied by a legacy
    // response. Keep its count without claiming an exact number of skills.
    return {
      names,
      total: isCount(total)
        ? total >= known
          ? total
          : null
        : complete
          ? known
          : null,
      complete: complete && (!isCount(total) || total === known),
    }
  }

  return { reads: category("failedReads"), calls: category("errors") }
}

export type SkillFailures = ReturnType<typeof skillFailures>
