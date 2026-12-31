import { z } from "zod"
import { requestedRefs, type Analysis, type modelRows } from "./analysis.ts"

const count = z.number().int().nonnegative()
const summary = z.discriminatedUnion("scope", [
  z.object({ scope: z.literal("call"), ref: count, tokens: count.nullable() }),
  z.object({ scope: z.literal("unavailable"), ref: count }),
  z.object({
    scope: z.literal("sample"),
    sampled_rows: count,
    total_rows: count,
  }),
  z.object({
    scope: z.literal("loaded"),
    total_rows: count,
    measured_rows: count,
    model_calls: count,
    reported_model_calls: count,
    missing_model_calls: count,
    unknown_call_types: count,
    reported_model_tokens: count.nullable(),
    subtotal_status: z.enum([
      "available",
      "unreported",
      "missing_parent",
      "overlap",
      "unknown",
    ]),
  }),
])

type Translate = (key: string, values?: Record<string, unknown>) => string

export type UsageDisplayResult =
  | "verified_answer"
  | "verified_withheld"
  | "verified_unavailable"

export type VerifiedValueParts = {
  before: string
  value: string
  after: string
}

const VALUE_MARKER = "\uE000AVA_VALUE\uE001"

function translateWithValue(
  t: Translate,
  key: string,
  values: Record<string, unknown>,
  formattedValue: string
): { text: string; valueParts?: VerifiedValueParts } {
  const text = t(key, { ...values, value: formattedValue })
  if (!formattedValue || formattedValue.includes("\n")) return { text }
  const marked = t(key, { ...values, value: VALUE_MARKER })
  const start = marked.indexOf(VALUE_MARKER)
  if (
    start === -1 ||
    marked.includes("\n") ||
    marked.indexOf(VALUE_MARKER, start + VALUE_MARKER.length) !== -1
  ) {
    return { text }
  }
  const before = marked.slice(0, start)
  const after = marked.slice(start + VALUE_MARKER.length)
  if (before + formattedValue + after !== text) return { text }
  return { text, valueParts: { before, value: formattedValue, after } }
}

// Bind the response to the submitted population. Only the server decides
// whether the reporting calls can be summed without double counting.
export function usageAnswer(
  value: unknown,
  question: string,
  sample: ReturnType<typeof modelRows>,
  stats: Analysis,
  t: Translate
):
  | {
      text: string
      refs: number[]
      displayResult: UsageDisplayResult
      valueParts?: VerifiedValueParts
    }
  | undefined {
  const parsed = summary.safeParse(value)
  if (!parsed.success) return
  const data = parsed.data
  const requested = requestedRefs(question, "spans")
  const tokens = (count: number) => t("traceLabels.tokenCountValue", { count })
  if (data.scope === "call" || data.scope === "unavailable") {
    const { ref } = data
    if (requested.size !== 1 || !requested.has(ref)) return
    const row = sample.find((r) => r.ref === ref)
    if (data.scope === "unavailable") {
      if (row) return
      return {
        text: t("traceAssistant.tokenSummary.absent", { ref }),
        refs: [],
        displayResult: "verified_unavailable",
      }
    }
    if (!row || data.tokens !== row.tokens) return
    if (data.tokens === null) {
      return {
        text: t("traceAssistant.tokenSummary.noReport", { ref }),
        refs: [ref],
        displayResult: "verified_unavailable",
      }
    }
    const lead = translateWithValue(
      t,
      "traceAssistant.tokenSummary.call",
      { ref },
      tokens(data.tokens)
    )
    return {
      text: lead.text,
      refs: [ref],
      displayResult: "verified_answer",
      ...(lead.valueParts && { valueParts: lead.valueParts }),
    }
  }
  if (requested.size || data.total_rows !== stats.total) return
  if (data.scope === "sample") {
    if (data.sampled_rows !== sample.length || sample.length >= stats.total)
      return
    return {
      text: t("traceAssistant.tokenSummary.sample", {
        shown: sample.length,
        total: stats.total,
      }),
      refs: [],
      displayResult: "verified_unavailable",
    }
  }

  const model = stats.byType.model
  const { reported_model_tokens: subtotal, subtotal_status: status } = data
  if (
    sample.length !== stats.total ||
    data.measured_rows !== stats.summary.tokens_count ||
    data.unknown_call_types !== stats.unknownCallTypes ||
    data.model_calls !== model.total ||
    data.reported_model_calls !== model.summary.tokens_count ||
    data.reported_model_calls + data.missing_model_calls !== model.total ||
    (status === "available") !== (subtotal !== null) ||
    (status === "unreported") !== (data.reported_model_calls === 0)
  )
    return
  const lead =
    subtotal === null
      ? { text: t("traceAssistant.tokenSummary." + status) }
      : translateWithValue(
          t,
          "traceAssistant.tokenSummary.subtotal",
          {},
          tokens(subtotal)
        )
  const lines = [
    lead.text,
    t("traceAssistant.tokenSummary.models", {
      reported: data.reported_model_calls,
      total: data.model_calls,
    }),
  ]
  if (data.missing_model_calls)
    lines.push(
      t("traceAssistant.tokenSummary.missing", {
        total: data.missing_model_calls,
      })
    )
  lines.push(
    t("traceAssistant.tokenSummary.records", {
      measured: data.measured_rows,
      total: data.total_rows,
    })
  )
  if (data.unknown_call_types)
    lines.push(
      t("traceAssistant.tokenSummary.unclassified", {
        total: data.unknown_call_types,
      })
    )
  lines.push(t("traceAssistant.tokenSummary.actual"))

  // Saved answers and follow-ups carry citations in the answer text.
  const refs = model.tokens
  if (refs.length) {
    const key =
      refs.length < data.reported_model_calls
        ? "traceAssistant.tokenSummary.partialSources"
        : "traceAssistant.tokenSummary.sources"
    lines.push(
      t(key, {
        refs: refs.map((ref) => `[${ref}]`).join(" "),
        shown: refs.length,
        total: data.reported_model_calls,
      })
    )
  }
  const displayResult: UsageDisplayResult =
    status === "available"
      ? "verified_answer"
      : status === "overlap" || status === "missing_parent"
        ? "verified_withheld"
        : "verified_unavailable"
  return {
    text: lines.join("\n"),
    refs,
    displayResult,
    ...(lead.valueParts && { valueParts: lead.valueParts }),
  }
}
