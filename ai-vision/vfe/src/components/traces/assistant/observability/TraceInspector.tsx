import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ArrowLeft, Clock3, MessagesSquare, RefreshCw } from "lucide-react"
import { useQuery } from "@tanstack/react-query"

import { Button } from "@/components/ui/button"
import { TraceBadge } from "@/components/traces-otel/shared/TraceBadge"
import { formatNanoTimestamp } from "@/components/traces-otel/format"
import { formatMs } from "@/components/labs/shared/labsFormat"
import { cn } from "@/lib/utils"
import {
  getTrace,
  resolveDisplayKind,
  type AssistantTrace,
  type AssistantSpan,
  type ModelVerdict,
} from "./api"

export function Outcome({ state }: Pick<AssistantTrace, "state">) {
  const { t } = useTranslation()
  const tone = {
    answered: "success",
    insufficient: "warning",
    failed: "error",
    stopped: "default",
  } as const
  return (
    <TraceBadge
      tone={tone[state]}
      className="h-auto max-w-full py-0.5 [&>span]:whitespace-normal"
    >
      {t("traceAssistant.journal." + state)}
    </TraceBadge>
  )
}

export function DisplayedOutcome({ trace }: { trace: AssistantTrace }) {
  const { t } = useTranslation()
  const kind = resolveDisplayKind(trace)
  if (
    kind === "answered" ||
    kind === "insufficient" ||
    kind === "failed" ||
    kind === "stopped" ||
    kind === "browser_unconfirmed" ||
    kind === "legacy_unrecorded"
  ) {
    return <Outcome state={trace.state} />
  }
  const tone = {
    verified_answer: "success",
    verified_withheld: "warning",
    verified_unavailable: "warning",
    pending_corroboration: "default",
    unverified_conflict: "warning",
  } as const
  return (
    <TraceBadge
      tone={tone[kind]}
      className="h-auto max-w-full py-0.5 [&>span]:whitespace-normal"
    >
      {t("assistantTraces.displayBadge." + kind)}
    </TraceBadge>
  )
}

export function VerdictBadge({ verdict }: { verdict: ModelVerdict }) {
  const { t } = useTranslation()
  const tone = {
    answered: "success",
    insufficient: "warning",
    failed: "error",
  } as const
  return (
    <TraceBadge
      tone={tone[verdict]}
      className="h-auto max-w-full py-0.5 [&>span]:whitespace-normal"
    >
      {t("assistantTraces.verdict." + verdict)}
    </TraceBadge>
  )
}

function Facts({ items }: { items: [string, string | number][] }) {
  return (
    <dl className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,8rem),1fr))] gap-3 text-xs">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt className="text-muted-foreground">{name}</dt>
          <dd className="mt-1 font-medium wrap-anywhere tabular-nums">
            {value}
          </dd>
        </div>
      ))}
    </dl>
  )
}

const spanNames = {
  "assistant.turn": "turn",
  "ava.analyze": "analyze",
  "answer.local": "local",
  "model.request": "request",
  "context.sample": "sample",
  "period.fetch": "fetch",
  "model.trial": "trial",
  "answer.validate": "validate",
} as const

function Timeline({ spans, elapsed_ms }: AssistantTrace) {
  const { t } = useTranslation()
  const [selectedId, select] = useState<string>()
  const current = spans.find((s) => s.span_id === selectedId) ?? spans[0]
  if (!current) return <p>{t("common.noData")}</p>
  // A stopped browser can leave server work in flight past the root's duration.
  const extent = Math.max(
    1,
    elapsed_ms,
    ...spans.map((s) => s.offset_ms + s.duration_ms)
  )
  const parent = (s: AssistantSpan) =>
    spans.find((p) => p.span_id === s.parent_span_id)
  const label = (s: AssistantSpan) =>
    t("assistantTraces.steps." + spanNames[s.name])
  const hasServer = spans.some((s) => s.origin === "server")
  return (
    <section data-testid="assistant-trace-timeline" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium">{t("assistantTraces.timeline")}</h3>
        <div className="flex flex-wrap gap-3 text-xs text-muted-foreground">
          {(["browser", "server"] as const)
            .filter((origin) => spans.some((s) => s.origin === origin))
            .map((origin) => (
              <span key={origin} className="flex items-center gap-1.5">
                <span
                  className={cn(
                    "size-2 rounded-full",
                    origin === "browser" ? "bg-chart-1" : "bg-chart-2"
                  )}
                />
                {t("assistantTraces." + origin)}
              </span>
            ))}
        </div>
      </div>
      <div className="divide-y rounded-lg border text-xs">
        {spans.map((span) => {
          const failed = span.state === "failed" || span.state === "timeout"
          return (
            <button
              type="button"
              key={span.span_id}
              data-testid="assistant-trace-span"
              data-span-name={span.name}
              aria-pressed={current.span_id === span.span_id}
              onClick={() => select(span.span_id)}
              className="grid w-full grid-cols-[minmax(0,2fr)_minmax(0,3fr)_auto] items-center gap-2 px-2 py-2.5 text-left hover:bg-muted/50 focus-visible:ring-2 focus-visible:ring-ring aria-pressed:bg-chart-1/10 sm:px-3"
            >
              <span
                className={cn(
                  "wrap-anywhere",
                  span.parent_span_id && "pl-2",
                  parent(span)?.parent_span_id && "pl-4"
                )}
              >
                {label(span)}
                {span.state !== "ok" && (
                  <span
                    className={cn(
                      "block",
                      failed ? "text-destructive" : "text-muted-foreground"
                    )}
                  >
                    {t("assistantTraces.spanState." + span.state)}
                  </span>
                )}
              </span>
              <span className="relative h-2 rounded-sm bg-muted" aria-hidden>
                <span
                  className={cn(
                    "absolute inset-y-0 min-w-px rounded-sm",
                    span.origin === "browser" ? "bg-chart-1" : "bg-chart-2"
                  )}
                  style={{
                    left: `min(calc(100% - 1px),${(span.offset_ms / extent) * 100}%)`,
                    width: `${(span.duration_ms / extent) * 100}%`,
                  }}
                />
              </span>
              <span className="min-w-14 text-right tabular-nums">
                {formatMs(span.duration_ms)}
              </span>
            </button>
          )
        })}
      </div>
      <div className="space-y-3 rounded-lg bg-muted/50 p-3">
        <div className="flex flex-wrap items-center justify-between gap-1 text-xs">
          <code className="font-medium">{current.name}</code>
          <code className="text-muted-foreground">{current.span_id}</code>
        </div>
        <Facts
          items={[
            [
              t("assistantTraces.origin"),
              t("assistantTraces." + current.origin),
            ],
            [t("assistantTraces.start"), "+" + formatMs(current.offset_ms)],
            [
              t("assistantTraces.result"),
              t("assistantTraces.spanState." + current.state),
            ],
          ]}
        />
        {parent(current) && (
          <p className="text-xs text-muted-foreground">
            {t("assistantTraces.parent")} <code>{parent(current)?.name}</code>
          </p>
        )}
      </div>
      {hasServer && (
        <p className="text-xs leading-relaxed text-muted-foreground">
          {t("assistantTraces.timing")}
        </p>
      )}
    </section>
  )
}

type InspectorProps = {
  spaceId: string
  traceId: string
  projectKey: string[]
  close: () => void
  session: (id: string) => void
}

export function TraceInspector({
  spaceId,
  traceId,
  projectKey,
  close,
  session,
}: InspectorProps) {
  const { t, i18n } = useTranslation()
  const query = useQuery({
    queryKey: [...projectKey, "trace", traceId],
    queryFn: ({ signal }) => getTrace(spaceId, traceId, signal),
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })
  const trace = query.isError ? undefined : query.data
  return (
    <article
      className="mx-auto max-w-2xl min-w-0 space-y-4 p-4 text-sm"
      data-testid="assistant-trace-detail"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Button
          size="xs"
          variant="ghost"
          onClick={close}
          className="mr-auto -ml-2"
        >
          <ArrowLeft />
          {t("assistantTraces.back")}
        </Button>
        {trace && (
          <Button
            size="xs"
            variant="outline"
            onClick={() => session(trace.session_id)}
            data-testid="assistant-trace-session"
          >
            <MessagesSquare />
            {t("assistantTraces.showSession")}
          </Button>
        )}
        <Button
          size="icon-xs"
          variant="ghost"
          aria-label={t("common.refresh")}
          title={t("common.refresh")}
          disabled={query.isFetching}
          onClick={() => void query.refetch()}
        >
          <RefreshCw
            className={query.isFetching ? "motion-safe:animate-spin" : ""}
          />
        </Button>
      </div>
      {query.isPending && <p role="status">{t("common.loading")}</p>}
      {query.isError ? (
        <div role="alert" className="space-y-2">
          <p>{t("assistantTraces.detailError")}</p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void query.refetch()}
          >
            {t("common.retry")}
          </Button>
        </div>
      ) : (
        trace &&
        (() => {
          const displayKind = resolveDisplayKind(trace)
          const showModelSignals =
            trace.mode === "model" ||
            Boolean(trace.server_state) ||
            Boolean(trace.server_summary)
          const showHeaderVerdict =
            Boolean(trace.server_state) &&
            (Boolean(trace.verified_answer) ||
              trace.server_state !== trace.state ||
              displayKind === "verified_withheld" ||
              displayKind === "verified_unavailable" ||
              displayKind === "unverified_conflict")
          const facts: [string, string | number][] = [
            [t("assistantTraces.rows"), trace.total_rows],
            [t("assistantTraces.sample"), trace.sample_rows ?? "—"],
            [
              t(
                trace.mode === "model" && trace.server_state
                  ? "assistantTraces.modelCitations"
                  : "assistantTraces.citations"
              ),
              trace.citation_count,
            ],
            [
              t("assistantTraces.attached"),
              t(trace.attached ? "assistantTraces.yes" : "assistantTraces.no"),
            ],
          ]
          if (showModelSignals) {
            const spans = trace.spans ?? []
            const endedBeforeModel =
              !trace.server_state &&
              (trace.state === "stopped" || trace.state === "failed") &&
              spans.some((span) => span.origin === "browser") &&
              !spans.some(
                (span) =>
                  span.name === "model.request" || span.origin === "server"
              )
            facts.push(
              [
                t("assistantTraces.displayedResult"),
                t("assistantTraces.displayDetail." + displayKind),
              ],
              [
                t("assistantTraces.modelVerdict"),
                trace.server_state
                  ? t("assistantTraces.verdictValue." + trace.server_state)
                  : t(
                      endedBeforeModel
                        ? "assistantTraces.verdictNotRequested"
                        : "assistantTraces.verdictPending"
                    ),
              ],
              [
                t("assistantTraces.serverSummary"),
                t(
                  "assistantTraces.summaryState." +
                    (trace.server_summary ?? "unrecorded")
                ),
              ]
            )
          }
          return (
            <>
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-base font-semibold">
                    {t("assistantTraces.topic." + trace.topic)}
                  </h2>
                  <DisplayedOutcome trace={trace} />
                  {showHeaderVerdict && trace.server_state && (
                    <span
                      data-testid="assistant-trace-model-verdict"
                      className="inline-flex items-center"
                    >
                      <VerdictBadge verdict={trace.server_state} />
                    </span>
                  )}
                  {displayKind === "browser_unconfirmed" && (
                    <span
                      data-testid="assistant-trace-unconfirmed"
                      className="text-xs text-muted-foreground"
                    >
                      {t("assistantTraces.displayCue.browser_unconfirmed")}
                    </span>
                  )}
                  <span className="flex items-center gap-1 text-xs tabular-nums">
                    <Clock3 className="size-3.5" />
                    {formatMs(trace.elapsed_ms)}
                  </span>
                </div>
                <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
                  <time dateTime={trace.created_at}>
                    {formatNanoTimestamp(
                      trace.created_at,
                      i18n.language,
                      "seconds-offset"
                    )}
                  </time>
                  <span>{t("assistantTraces.mode." + trace.mode)}</span>
                  <span>{t("traceAssistant.scope." + trace.scope)}</span>
                  {trace.source && (
                    <span>
                      {trace.source === "signoz" ? "SigNoz" : "Langfuse"}
                    </span>
                  )}
                  <span>{t("assistantTraces.turn", { turn: trace.turn })}</span>
                </div>
                <code className="block text-xs break-all text-muted-foreground">
                  {trace.trace_id}
                </code>
              </div>
              <Facts items={facts} />
              <Timeline {...trace} />
              <div className="flex flex-wrap justify-between gap-2 border-t pt-3 text-xs text-muted-foreground">
                <span>
                  {t("assistantTraces.session")}{" "}
                  <code className="break-all">{trace.session_id}</code>
                </span>
                <span>
                  {t("assistantTraces.version")} <code>{trace.version}</code>
                </span>
              </div>
            </>
          )
        })()
      )}
    </article>
  )
}
