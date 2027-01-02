import { isTimeRangeLongerThanDays } from "../../lib/timeFilter.ts"
import {
  convertUsdAmount,
  displayCurrencies,
  formatDecimalAmount,
  type DisplayCurrency,
  type ExchangeRateStatus,
} from "./currency.ts"
import {
  formatIsoWithLocalOffset,
  resolveLocalDateTimeInput,
  toLocalDateTimeInputValue,
} from "./timeFormat.ts"

export type DeletePreviewPreset = "24h" | "7d" | "14d" | "30d"

export const DELETE_PREVIEW_PRESETS: readonly DeletePreviewPreset[] = [
  "24h",
  "7d",
  "14d",
  "30d",
]

export const DELETE_PREVIEW_MAX_DAYS = 31
export const DELETE_PREVIEW_DEFAULT_PRESET: DeletePreviewPreset = "30d"

const OFFSET_SUFFIX = /(?:Z|[+-]\d{2}:?\d{2})$/i
const SIGNED_DECIMAL_RE = /^([+-])?(\d+(?:\.\d+)?)$/
const PRESET_MS: Record<DeletePreviewPreset, number> = {
  "24h": 24 * 60 * 60 * 1000,
  "7d": 7 * 24 * 60 * 60 * 1000,
  "14d": 14 * 24 * 60 * 60 * 1000,
  "30d": 30 * 24 * 60 * 60 * 1000,
}

export interface DeletePreviewWindow {
  from: string
  to: string
}

export interface ResolvedInitialDeletePreviewWindow extends DeletePreviewWindow {
  wasClamped: boolean
  preset: DeletePreviewPreset | null
}

export type DeletePreviewRangeValidation =
  | {
      valid: true
      from: string
      to: string
      fromOffset: string
      toOffset: string
    }
  | {
      valid: false
      error: "invalid" | "order" | "tooLong"
    }

export interface SignedMonetaryDeltaDisplay {
  /** Signed formatted number without currency prefix (e.g. "-0.003", "+0.003", "0.00"), or null when unknown. */
  amount: string | null
  /** Full currency + signed amount (e.g. "USD -0.003"), or null when unknown. */
  formatted: string | null
  sign: "positive" | "negative" | "zero" | "unknown"
  currency: string
  converted: boolean
}

export function isValidBoundedDeletePreviewWindow(
  window: DeletePreviewWindow | null | undefined,
  maxDays = DELETE_PREVIEW_MAX_DAYS
): boolean {
  if (!window || !window.from || !window.to) return false
  const start = Date.parse(window.from)
  const end = Date.parse(window.to)
  return (
    OFFSET_SUFFIX.test(window.from) &&
    OFFSET_SUFFIX.test(window.to) &&
    Number.isFinite(start) &&
    Number.isFinite(end) &&
    start < end &&
    !isTimeRangeLongerThanDays(window.from, window.to, maxDays, "elapsed")
  )
}

export function buildDeletePreviewPresetWindow(
  preset: DeletePreviewPreset,
  now = new Date()
): DeletePreviewWindow {
  const end = new Date(now.getTime())
  const start = new Date(end.getTime() - PRESET_MS[preset])
  return {
    from: formatIsoWithLocalOffset(start),
    to: formatIsoWithLocalOffset(end),
  }
}

export function resolveInitialDeletePreviewWindow(
  activeWindow: DeletePreviewWindow | null | undefined,
  now = new Date(),
  maxDays = DELETE_PREVIEW_MAX_DAYS
): ResolvedInitialDeletePreviewWindow {
  if (
    activeWindow &&
    isValidBoundedDeletePreviewWindow(activeWindow, maxDays)
  ) {
    return {
      from: activeWindow.from,
      to: activeWindow.to,
      wasClamped: false,
      preset: null,
    }
  }
  const fallback = buildDeletePreviewPresetWindow(
    DELETE_PREVIEW_DEFAULT_PRESET,
    now
  )
  return {
    ...fallback,
    wasClamped: true,
    preset: DELETE_PREVIEW_DEFAULT_PRESET,
  }
}

export function windowToLocalDateTimeInputs(window: DeletePreviewWindow): {
  fromInput: string
  toInput: string
} {
  return {
    fromInput: toLocalDateTimeInputValue(window.from),
    toInput: toLocalDateTimeInputValue(window.to),
  }
}

export function validateDeletePreviewLocalRange(
  fromInput: string,
  toInput: string,
  maxDays = DELETE_PREVIEW_MAX_DAYS
): DeletePreviewRangeValidation {
  const fromResolved = resolveLocalDateTimeInput(fromInput)
  const toResolved = resolveLocalDateTimeInput(toInput)
  if (!fromResolved || !toResolved) {
    return { valid: false, error: "invalid" }
  }
  if (fromResolved.date.getTime() >= toResolved.date.getTime()) {
    return { valid: false, error: "order" }
  }
  if (
    isTimeRangeLongerThanDays(
      fromResolved.iso,
      toResolved.iso,
      maxDays,
      "elapsed"
    )
  ) {
    return { valid: false, error: "tooLong" }
  }
  return {
    valid: true,
    from: fromResolved.iso,
    to: toResolved.iso,
    fromOffset: fromResolved.offset,
    toOffset: toResolved.offset,
  }
}

function isDisplayCurrency(value: string): value is DisplayCurrency {
  return displayCurrencies.includes(value as DisplayCurrency)
}

/**
 * Format a signed decimal monetary delta without losing the sign during USD FX conversion.
 * Preserves null/invalid values as unknown rather than fabricating zero.
 */
export function formatSignedMonetaryDelta(
  delta: string | null | undefined,
  sourceCurrency: string,
  displayCurrency: DisplayCurrency,
  language: string,
  rates?: ExchangeRateStatus["rates"]
): SignedMonetaryDeltaDisplay {
  const fallbackCurrency = sourceCurrency || "USD"
  if (delta === null || delta === undefined) {
    return {
      amount: null,
      formatted: null,
      sign: "unknown",
      currency: fallbackCurrency,
      converted: false,
    }
  }
  const trimmed = delta.trim()
  const match = SIGNED_DECIMAL_RE.exec(trimmed)
  if (!match) {
    return {
      amount: null,
      formatted: null,
      sign: "unknown",
      currency: fallbackCurrency,
      converted: false,
    }
  }
  const [, rawSign, magnitude] = match
  if (magnitude.length > 256) {
    return {
      amount: null,
      formatted: null,
      sign: "unknown",
      currency: fallbackCurrency,
      converted: false,
    }
  }
  const isZero = !/[1-9]/.test(magnitude)
  const sign: SignedMonetaryDeltaDisplay["sign"] = isZero
    ? "zero"
    : rawSign === "-"
      ? "negative"
      : "positive"
  const canonicalMagnitude = isZero ? "0" : magnitude

  let effectiveAmount: string | null = canonicalMagnitude
  let effectiveCurrency = fallbackCurrency
  let converted = false

  if (fallbackCurrency === "USD") {
    const result = convertUsdAmount(canonicalMagnitude, displayCurrency, rates)
    effectiveAmount = result.amount
    effectiveCurrency = result.currency
    converted = result.converted
  }

  if (effectiveAmount === null) {
    return {
      amount: null,
      formatted: null,
      sign: "unknown",
      currency: fallbackCurrency,
      converted: false,
    }
  }

  const formattedMagnitude = isDisplayCurrency(effectiveCurrency)
    ? formatDecimalAmount(effectiveAmount, effectiveCurrency, language)
    : effectiveAmount
  const prefix = sign === "negative" ? "-" : sign === "positive" ? "+" : ""
  const signedAmount = `${prefix}${formattedMagnitude}`

  return {
    amount: signedAmount,
    formatted: `${effectiveCurrency} ${signedAmount}`,
    sign,
    currency: effectiveCurrency,
    converted,
  }
}

export function formatMonetarySubtotal(
  amount: string | null | undefined,
  sourceCurrency: string,
  displayCurrency: DisplayCurrency,
  language: string,
  rates?: ExchangeRateStatus["rates"]
): { formatted: string | null; currency: string; converted: boolean } {
  const fallbackCurrency = sourceCurrency || "USD"
  if (amount === null || amount === undefined) {
    return { formatted: null, currency: fallbackCurrency, converted: false }
  }
  if (fallbackCurrency === "USD") {
    const result = convertUsdAmount(amount, displayCurrency, rates)
    if (result.amount === null) {
      return { formatted: null, currency: result.currency, converted: false }
    }
    return {
      formatted: `${result.currency} ${formatDecimalAmount(result.amount, result.currency, language)}`,
      currency: result.currency,
      converted: result.converted,
    }
  }
  const display = isDisplayCurrency(fallbackCurrency)
    ? formatDecimalAmount(amount, fallbackCurrency, language)
    : amount
  return {
    formatted: `${fallbackCurrency} ${display}`,
    currency: fallbackCurrency,
    converted: false,
  }
}
