import { parseTimestampNs } from "../../components/traces-otel/format.ts"

const LOCAL_DATETIME_RE =
  /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$/

function pad2(value: number): string {
  return String(value).padStart(2, "0")
}

/** Format the browser local timezone offset at the exact instant (DST-aware). */
export function formatUtcOffsetAt(date: Date): string {
  const offset = -date.getTimezoneOffset()
  if (offset === 0) return "UTC"
  const sign = offset > 0 ? "+" : "-"
  const abs = Math.abs(offset)
  const hours = Math.floor(abs / 60)
  const minutes = abs % 60
  return minutes > 0
    ? `UTC${sign}${hours}:${pad2(minutes)}`
    : `UTC${sign}${hours}`
}

/** Format an ISO-8601 offset suffix like +08:00, -04:00, or Z at the exact instant. */
export function formatIsoOffsetSuffix(date: Date): string {
  const offset = -date.getTimezoneOffset()
  if (offset === 0) return "Z"
  const sign = offset > 0 ? "+" : "-"
  const abs = Math.abs(offset)
  const hours = Math.floor(abs / 60)
  const minutes = abs % 60
  return `${sign}${pad2(hours)}:${pad2(minutes)}`
}

/** Format a Date as an explicit offset-bearing ISO timestamp in browser local time. */
export function formatIsoWithLocalOffset(date: Date): string {
  const ms = date.getMilliseconds()
  const fraction = ms > 0 ? `.${String(ms).padStart(3, "0")}` : ""
  return (
    `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}` +
    `T${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}` +
    `${fraction}${formatIsoOffsetSuffix(date)}`
  )
}

/** Parse ISO-8601 or epoch-nanosecond text into a Date without rounding up across boundaries. */
export function parsePricingInstant(
  value: string | null | undefined
): Date | null {
  if (!value) return null
  const nanos = parseTimestampNs(value)
  if (nanos === null) return null
  const ms = Number(nanos / 1_000_000n)
  const date = new Date(ms)
  return Number.isFinite(date.getTime()) ? date : null
}

/** Convert ISO or epoch-nanosecond timestamp into an exact UTC ISO string (preserving ns precision). */
export function toExactUtcIso(value: string | null | undefined): string | null {
  if (!value) return null
  const nanos = parseTimestampNs(value)
  if (nanos === null || nanos < 0n) return null
  const seconds = nanos / 1_000_000_000n
  const remainder = nanos % 1_000_000_000n
  const whole = new Date(Number(seconds) * 1000).toISOString().slice(0, 19)
  if (remainder === 0n) return `${whole}Z`
  const trimmed = String(remainder).padStart(9, "0").replace(/0+$/, "")
  return `${whole}.${trimmed}Z`
}

/** Format a timestamp in the browser's local timezone with explicit UTC offset at that instant. */
export function formatTimestampWithOffset(
  value: string | null | undefined,
  locale?: string
): string {
  const date = parsePricingInstant(value)
  if (!date) return "—"
  const timestamp = new Intl.DateTimeFormat(locale, {
    year: "numeric",
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(date)
  return `${timestamp} ${formatUtcOffsetAt(date)}`
}

/** Format a half-open effective interval [start, end) with explicit UTC offsets. */
export function formatHalfOpenInterval(
  start: string | null | undefined,
  end: string | null | undefined,
  locale: string | undefined,
  bounds: { openStart: string; openEnd: string }
): string {
  const left = start
    ? `[${formatTimestampWithOffset(start, locale)}`
    : `(${bounds.openStart}`
  const right = end
    ? `${formatTimestampWithOffset(end, locale)})`
    : `${bounds.openEnd})`
  return `${left}, ${right}`
}

/** Check whether an instant falls inside a half-open interval [start, end). */
export function isInstantInHalfOpenInterval(
  instant: string | null | undefined,
  start: string | null | undefined,
  end: string | null | undefined
): boolean {
  if (!instant) return false
  const atNs = parseTimestampNs(instant)
  if (atNs === null) return false
  if (start) {
    const startNs = parseTimestampNs(start)
    if (startNs === null || atNs < startNs) return false
  }
  if (end) {
    const endNs = parseTimestampNs(end)
    if (endNs === null || atNs >= endNs) return false
  }
  return true
}

/** Convert an instant or Date into the value accepted by <input type="datetime-local">. */
export function toLocalDateTimeInputValue(
  value: Date | string | null | undefined
): string {
  const date =
    value instanceof Date
      ? Number.isFinite(value.getTime())
        ? value
        : null
      : parsePricingInstant(value)
  if (!date) return ""
  const base =
    `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}` +
    `T${pad2(date.getHours())}:${pad2(date.getMinutes())}`
  const seconds = date.getSeconds()
  return seconds > 0 ? `${base}:${pad2(seconds)}` : base
}

export interface LocalDateTimeResolution {
  iso: string
  utcIso: string
  offset: string
  date: Date
}

export interface PreservedPricingInstant {
  /** Exact ISO timestamp sent to the explain endpoint (never truncated or reparsed). */
  iso: string
  /** Browser-local UTC offset at this exact epoch instant (DST-accurate even during repeated hours). */
  offset: string
  /** Display value for <input type="datetime-local" step="1">. */
  input: string
}

/**
 * Capture an unambiguous Date or explicit timestamp string without truncating
 * seconds or reparsing ambiguous local wall-clock text across a DST rollback.
 */
export function preservePricingInstant(
  value: Date | string | null | undefined
): PreservedPricingInstant | null {
  if (!value) return null
  if (value instanceof Date) {
    if (!Number.isFinite(value.getTime())) return null
    return {
      iso: formatIsoWithLocalOffset(value),
      offset: formatUtcOffsetAt(value),
      input: toLocalDateTimeInputValue(value),
    }
  }
  const date = parsePricingInstant(value)
  if (!date) return null
  const trimmed = value.trim()
  return {
    iso: /^\d+$/.test(trimmed)
      ? (toExactUtcIso(trimmed) ?? formatIsoWithLocalOffset(date))
      : trimmed,
    offset: formatUtcOffsetAt(date),
    input: toLocalDateTimeInputValue(date),
  }
}

/** Resolve a browser-local datetime-local input to an explicit offset-bearing ISO timestamp. */
export function resolveLocalDateTimeInput(
  value: string
): LocalDateTimeResolution | null {
  const match = LOCAL_DATETIME_RE.exec(value.trim())
  if (!match) return null
  const [, yearRaw, monthRaw, dayRaw, hourRaw, minuteRaw, secondRaw, msRaw] =
    match
  const year = Number(yearRaw)
  const month = Number(monthRaw)
  const day = Number(dayRaw)
  const hour = Number(hourRaw)
  const minute = Number(minuteRaw)
  const second = Number(secondRaw ?? 0)
  const millisecond = Number((msRaw ?? "").padEnd(3, "0") || 0)
  const date = new Date(year, month - 1, day, hour, minute, second, millisecond)
  if (
    !Number.isFinite(date.getTime()) ||
    date.getFullYear() !== year ||
    date.getMonth() !== month - 1 ||
    date.getDate() !== day ||
    date.getHours() !== hour ||
    date.getMinutes() !== minute ||
    date.getSeconds() !== second ||
    date.getMilliseconds() !== millisecond
  ) {
    return null
  }
  return {
    iso: formatIsoWithLocalOffset(date),
    utcIso: date.toISOString(),
    offset: formatUtcOffsetAt(date),
    date,
  }
}
