import type { Config, Insight } from "./api"

export const MODEL_BATCH_SIZE = 40
export type CalendarPeriod = Exclude<Config["period"], "rolling" | undefined>

export function isCalendar(period: Config["period"]): period is CalendarPeriod {
  return period === "yesterday" || period === "previous_week"
}

export function periodDays(period: CalendarPeriod) {
  return period === "yesterday" ? 1 : 7
}

function range(start: number, end: number, zone: string, locale: string) {
  const date = new Intl.DateTimeFormat(locale, {
    timeZone: zone,
    dateStyle: "medium",
  })
  const first = date.format(start)
  const last = date.format(end - 1)
  return (first === last ? first : first + " – " + last) + " · " + zone
}

// The server stores the final boundaries. Preview using local calendar dates
// instead of fixed 24-hour intervals when daylight saving changes.
export function previewPeriod(period: CalendarPeriod, locale: string) {
  const end = new Date()
  end.setHours(0, 0, 0, 0)
  if (period === "previous_week")
    end.setDate(end.getDate() - ((end.getDay() + 6) % 7))
  const start = new Date(end)
  start.setDate(start.getDate() - periodDays(period))
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
  return { zone, label: range(start.getTime(), end.getTime(), zone, locale) }
}

export function reportPeriod(job: Insight, locale: string) {
  const { period, time_zone, window_start_ms, window_end_ms } = job
  if (
    !isCalendar(period) ||
    !time_zone ||
    typeof window_start_ms !== "number" ||
    typeof window_end_ms !== "number"
  )
    return null
  return range(window_start_ms, window_end_ms, time_zone, locale)
}
