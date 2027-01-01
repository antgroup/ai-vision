import { useState } from "react"
import { useTranslation } from "react-i18next"

import { buildSpanTree } from "@/components/traces/shared/traceExport"
import { SpanTimeline } from "@/components/traces-otel/SpanTimeline"
import { SpanTree } from "@/components/traces-otel/SpanTree"
import {
  formatDurationMs,
  formatNanoTimestamp,
  nanoDurationMs,
} from "@/components/traces-otel/format"
import type { OTelSpan } from "@/components/traces-otel/types"
import { Button } from "@/components/ui/button"
import type { AnalysisRun } from "./api"

// Give the shared visualizations stable types regardless of the display language.
const stepKinds: Record<string, string> = {
  "insight.run": "workflow",
  "insight.reuse": "retriever",
  "insight.assess": "chain",
  "insight.discover": "chain",
  "insight.classify": "chain",
  "insight.pair": "task",
  "insight.plan": "chain",
  "insight.inspect": "retriever",
  "insight.review": "chain",
  "insight.model": "llm",
}

function StepDetails({
  span,
  timeZone,
}: {
  span: OTelSpan
  timeZone?: string
}) {
  const { t, i18n } = useTranslation()
  const attrs = span.attributes ?? {}
  const duration = nanoDurationMs(
    span.start_time_unix_nano,
    span.end_time_unix_nano
  )
  const fields = [
    [
      t("traceLabels.timestamp"),
      formatNanoTimestamp(span.start_time_unix_nano, i18n.language),
    ],
    [
      t(
        attrs["insight.state"] === "interrupted"
          ? "insights.runs.untilInterrupted"
          : "insights.duration"
      ),
      duration === null ? undefined : formatDurationMs(duration),
    ],
  ]
  const numberField = (label: string, key: string) => {
    const value = attrs[key]
    if (typeof value === "number")
      fields.push([t(label), value.toLocaleString(i18n.language)])
  }
  if (span.name === "insight.run") {
    const mode = attrs["insight.mode"]
    const direction = attrs["insight.direction"]
    if (mode === "continuous" || mode === "batch")
      fields.push([t("insights.runs.mode"), t("insights." + mode)])
    if (
      direction === "positive" ||
      direction === "negative" ||
      direction === "usage"
    )
      fields.push([
        t("insights.runs.direction"),
        t("insights.directions." + direction),
      ])
  }
  if (span.name === "insight.sample") {
    const from = attrs["insight.from_ms"]
    const to = attrs["insight.to_ms"]
    if (typeof from === "number" && typeof to === "number")
      fields.push([
        t("insights.window"),
        [from, to - 1]
          .map((ms) => new Date(ms).toLocaleString(i18n.language, { timeZone }))
          .join(" – ") + (timeZone ? " · " + timeZone : ""),
      ])
    numberField("insights.matched", "insight.matched")
    numberField("insights.sampled", "insight.sampled")
  }
  numberField("insights.runs.samples", "insight.sample_count")
  numberField("insights.analyzed", "insight.analyzed")
  numberField("insights.runs.reusedCount", "insight.reused_count")
  numberField("insights.runs.targetCount", "insight.target_count")
  if (span.name === "insight.stratify") {
    numberField("insights.runs.batchCount", "insight.batch_count")
    numberField("insights.runs.contrastCount", "insight.contrast_count")
  }
  if (span.name === "insight.aggregate") {
    numberField("insights.other", "insight.unmatched_count")
    numberField("insights.outcomes.unknown", "insight.unknown_count")
  }
  numberField("insights.runs.topics", "insight.topic_count")
  numberField("insights.runs.round", "insight.round")
  numberField("insights.runs.spanCount", "insight.span_count")
  numberField("insights.runs.pairCount", "insight.pair_count")
  if (span.name === "insight.model") {
    numberField("insights.runs.http", "http.response.status_code")
    numberField("insights.runs.limit", "insight.max_output_tokens")
    const connection = attrs["insight.model_connection_id"]
    if (typeof connection === "string")
      fields.push([t("insights.runs.connection"), connection])
  }
  const state = attrs["insight.state"]
  const error = attrs["insight.error"]
  return (
    <>
      {typeof state === "string" && (
        <span className="text-sm font-medium">
          {t("insights.runs.state." + state)}
        </span>
      )}
      {typeof error === "string" && error && (
        <p className="text-xs text-destructive">
          {t("insights.failures." + error, {
            defaultValue: t("insights.failures.analysis_failed"),
          })}
        </p>
      )}
      <dl className="grid gap-3 text-sm sm:grid-cols-2">
        {fields.map(
          ([key, value]) =>
            value !== undefined && (
              <div key={key}>
                <dt className="text-xs text-muted-foreground">{key}</dt>
                <dd className="mt-0.5 wrap-anywhere tabular-nums">{value}</dd>
              </div>
            )
        )}
      </dl>
    </>
  )
}

export default function RunTrace({
  run,
  timeZone,
}: {
  run: AnalysisRun
  timeZone?: string
}) {
  const { t } = useTranslation()
  const [timeline, setTimeline] = useState(false)
  const [selected, select] = useState<string>()
  const original = run.trace.spans
  const current =
    original.find((span) => span.span_id === selected) ??
    [...original].reverse().find((span) => span.status?.code === "ERROR") ??
    original.find((span) => span.name === "insight.model") ??
    original[0]
  if (!current) return <p>{t("insights.runs.empty")}</p>
  // Use the native visualizations without a data provider, raw inspector or
  // share actions. Only the explicit fields above are shown to the reader.
  const hasTargets = original.some((span) => span.name === "insight.focus")
  const stepName = (span: OTelSpan) => {
    const step =
      hasTargets && span.name === "insight.stratify"
        ? "targetBatches"
        : span.name.replace(/^insight\./, "")
    const name = t("insights.runs.steps." + step, {
      defaultValue: t("insights.runs.step"),
    })
    const peers = original.filter((step) => step.name === span.name)
    return peers.length > 1
      ? name + " · " + (peers.indexOf(span) + 1) + "/" + peers.length
      : name
  }
  const spans = original.map((span) => ({
    trace_id: span.trace_id,
    span_id: span.span_id,
    parent_span_id: span.parent_span_id,
    attributes: { "gen_ai.span.kind": stepKinds[span.name] ?? "task" },
    name: stepName(span),
    status: span.status,
    start_time_unix_nano: span.start_time_unix_nano,
    end_time_unix_nano: span.end_time_unix_nano,
    duration_nano: span.duration_nano,
  }))
  const props = {
    tree: buildSpanTree(spans),
    spans,
    selectedSpanId: current.span_id,
    onSelectSpan: select,
  }
  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-4">
        <span className="text-xs wrap-anywhere text-muted-foreground">
          Trace ID · {run.trace_id}
        </span>
        <div className="flex gap-1">
          {(["chain", "timeline"] as const).map((mode) => {
            const active = (mode === "timeline") === timeline
            return (
              <Button
                key={mode}
                size="sm"
                aria-pressed={active}
                variant={active ? "secondary" : "ghost"}
                onClick={() => setTimeline(mode === "timeline")}
              >
                {t("traceLabels." + mode)}
              </Button>
            )
          })}
        </div>
      </div>
      <div
        className={
          original.length > 8
            ? "h-[clamp(16rem,calc(100dvh-32rem),42rem)] overflow-x-auto"
            : "h-64 overflow-x-auto"
        }
      >
        {timeline ? (
          <div className="h-full min-w-[34rem]">
            <SpanTimeline {...props} />
          </div>
        ) : (
          <SpanTree {...props} showTimingBars />
        )}
      </div>
      <section className="space-y-3 rounded-lg border bg-muted/30 p-4">
        <select
          aria-label={t("insights.runs.step")}
          className="mr-3 mb-3 max-w-full rounded-md border bg-background px-2 py-1.5 text-sm font-medium"
          value={current.span_id}
          onChange={(event) => select(event.target.value)}
        >
          {spans.map((span) => (
            <option key={span.span_id} value={span.span_id}>
              {span.name}
            </option>
          ))}
        </select>
        <StepDetails span={current} timeZone={timeZone} />
      </section>
    </>
  )
}
