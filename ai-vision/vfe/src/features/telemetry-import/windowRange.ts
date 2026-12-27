export const HOUR_MS = 60 * 60 * 1000
export const DAY_MS = 24 * HOUR_MS

export function localDateTime(milliseconds: number) {
  return new Date(
    milliseconds - new Date(milliseconds).getTimezoneOffset() * 60_000
  )
    .toISOString()
    .slice(0, 23)
}

export function presetWindowRange(
  days: number,
  now: number,
  maxWindowDays: number
) {
  const cutoff = now - HOUR_MS
  const end = new Date(cutoff)
  end.setHours(0, 0, 0, 0)
  // A timezone transition can move a nonexistent midnight past the cutoff.
  if (end.getTime() > cutoff) end.setHours(-24, 0, 0, 0)
  const to = localDateTime(end.getTime())
  const endMs = Date.parse(to)

  const start = new Date(end)
  // setHours applies the offset in local calendar days, including DST changes.
  start.setHours(-24 * days, 0, 0, 0)
  const earliestStart = endMs - maxWindowDays * DAY_MS
  let startMs = Math.max(
    start.getTime() < endMs ? start.getTime() : endMs - days * DAY_MS,
    earliestStart
  )
  let from = localDateTime(startMs)
  // Parsing an ambiguous local time picks the earlier occurrence. Advance
  // past the overlap if that would make the submitted window too long.
  let parsedStart = Date.parse(from)
  while (parsedStart < earliestStart) {
    startMs += earliestStart - parsedStart
    from = localDateTime(startMs)
    parsedStart = Date.parse(from)
  }
  return { from, to }
}
