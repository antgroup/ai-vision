import { useEffect, useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { CalendarRange, ChevronDown, ChevronRight, Loader2 } from "lucide-react"
import { formatDurationMs } from "@/components/traces-otel/format"
import type { EvidenceRow } from "./evidence"
import type { AssistantTrace, TraceReceipt } from "./execution"
import { ExecutionLink } from "./ExecutionLink"
import {
  comparePeriods,
  periodWindow,
  previousRange,
  type Comparison,
  type PeriodRequest,
} from "./period"

export type { PeriodRequest }

const metrics = ["latency", "p95", "errors", "tokens"] as const
type Metric = (typeof metrics)[number]

function Results({ result, page }: { result: Comparison; page: number }) {
  const { t, i18n } = useTranslation()
  const { current, previous } = result
  const number = new Intl.NumberFormat(i18n.language, {
    maximumFractionDigits: 2,
  })
  const signed = new Intl.NumberFormat(i18n.language, {
    signDisplay: "exceptZero",
  })
  const totalChange =
    current.lowerBound ||
    previous.lowerBound ||
    current.total === null ||
    previous.total === null
      ? "—"
      : signed.format(current.total - previous.total)

  function format(metric: Metric, value: number | null, delta = false) {
    if (value === null) return "—"
    const sign = value < 0 ? "−" : delta && value > 0 ? "+" : ""
    const magnitude = Math.abs(value)
    if (metric === "latency" || metric === "p95") {
      return sign + (magnitude === 0 ? "0ms" : formatDurationMs(magnitude))
    }
    const text =
      sign +
      (magnitude && magnitude < 0.01 ? "<0.01" : number.format(magnitude))
    if (metric === "tokens") return text
    return delta
      ? t("traceAssistant.period.points", { value: text })
      : text + "%"
  }

  return (
    <div data-testid="period-result" className="space-y-2">
      <table
        className="w-full table-fixed text-right [overflow-wrap:anywhere] tabular-nums"
        aria-label={t("traceAssistant.period.action")}
      >
        <thead className="text-muted-foreground">
          <tr>
            <th className="w-[27%]" />
            <th scope="col" className="py-1 font-medium">
              {t("traceAssistant.period.previous")}
            </th>
            <th scope="col" className="font-medium">
              {t("traceAssistant.period.current")}
            </th>
            <th scope="col" className="font-medium">
              {t("traceAssistant.period.delta")}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr className="border-t">
            <th scope="row" className="py-2 text-left font-normal">
              {t("traceAssistant.period.sample")}
            </th>
            {[previous, current].map((sample, i) => (
              <td key={i} className="pl-1">
                {sample.size} /{" "}
                {sample.total === null
                  ? "—"
                  : (sample.lowerBound ? "≥" : "") +
                    number.format(sample.total)}
                {!sample.size && (
                  <span className="block text-muted-foreground">
                    {t("common.noData")}
                  </span>
                )}
              </td>
            ))}
            <td>
              {signed.format(current.size - previous.size)} / {totalChange}
            </td>
          </tr>
          {metrics.map((metric) => {
            const a = previous[metric].value
            const b = current[metric].value
            const delta = a === null || b === null ? null : b - a
            return (
              <tr
                key={metric}
                className="border-t"
                data-testid={`period-${metric}`}
              >
                <th scope="row" className="py-2 text-left font-normal">
                  {t(`traceAssistant.period.${metric}`)}
                </th>
                {[previous[metric], current[metric]].map(
                  ({ value, count }, i) => (
                    <td key={i} className="py-1.5 pl-1">
                      {format(metric, value)}
                      {count > 0 && (
                        <span className="block text-muted-foreground">
                          ({count})
                        </span>
                      )}
                    </td>
                  )
                )}
                <td className="pl-1 font-medium">
                  {format(metric, delta, true)}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      <p className="text-muted-foreground">
        AVA · {t("traceAssistant.local")} ·{" "}
        {t("traceAssistant.period.scope", { page })}
      </p>
    </div>
  )
}

export function PeriodComparison({
  request,
  rows,
  startTrace,
}: {
  request: PeriodRequest
  rows: EvidenceRow[]
  startTrace?: (signal: AbortSignal) => AssistantTrace | undefined
}) {
  const { t, i18n } = useTranslation()
  const [result, setResult] = useState<
    "loading" | "failed" | Comparison | null
  >(null)
  const active = useRef<AbortController | null>(null)
  const [receipt, setReceipt] = useState<TraceReceipt>()
  const card = useRef<HTMLDivElement>(null)
  useEffect(() => () => active.current?.abort(), [])
  useEffect(() => {
    if (result) card.current?.scrollIntoView({ block: "nearest" })
  }, [result])
  const previous = previousRange(request)
  if (!previous) return null
  const date =
    result &&
    new Intl.DateTimeFormat(i18n.language, {
      year: "numeric",
      month: "numeric",
      day: "numeric",
      hourCycle: "h23",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      timeZoneName: "shortOffset",
    })
  const Arrow = result ? ChevronDown : ChevronRight

  async function compare() {
    if (!previous || active.current) return
    const controller = new AbortController()
    active.current = controller
    setResult("loading")
    setReceipt(undefined)
    const trace = startTrace?.(controller.signal)
    try {
      const data = await comparePeriods(
        request,
        rows,
        previous,
        controller.signal,
        () => trace?.next("ava.analyze")
      )
      if (!controller.signal.aborted) {
        setReceipt(
          trace?.finish(
            data.current.size && data.previous.size
              ? "answered"
              : "insufficient"
          )
        )
        setResult(data)
      }
    } catch {
      if (!controller.signal.aborted) {
        setReceipt(trace?.finish("failed"))
        setResult("failed")
      }
    } finally {
      if (active.current === controller) active.current = null
    }
  }

  return (
    <div
      ref={card}
      data-period-open={result ? "" : undefined}
      className="rounded-lg border"
    >
      <button
        type="button"
        data-testid="ask-period"
        aria-expanded={!!result}
        className="flex min-h-11 w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm hover:bg-chart-1/5 focus-visible:outline-2 focus-visible:outline-ring"
        onClick={() => {
          if (!result) return void compare()
          active.current?.abort()
          active.current = null
          setResult(null)
        }}
      >
        <CalendarRange
          aria-hidden="true"
          className="size-4 shrink-0 text-chart-1"
        />
        {t("traceAssistant.period.action")}
        <Arrow
          aria-hidden="true"
          className="ml-auto size-3.5 shrink-0 text-muted-foreground"
        />
      </button>
      {result && date && (
        <div
          className="space-y-2 px-3 pb-3 text-xs leading-relaxed"
          aria-live="polite"
        >
          <div className="space-y-1 text-muted-foreground">
            {(["previous", "current"] as const).map((key) => {
              const { from, to } =
                key === "current" ? periodWindow(request) : previous
              return (
                <p key={key} title={`${from} – ${to}`}>
                  <span className="mr-2 font-medium text-foreground">
                    {t(`traceAssistant.period.${key}`)}
                  </span>
                  {date.formatRange(new Date(from), new Date(to))}
                </p>
              )
            })}
          </div>
          {result === "loading" ? (
            <p className="flex items-center gap-2 text-muted-foreground">
              <Loader2
                aria-hidden="true"
                className="size-4 motion-safe:animate-spin"
              />
              {t("traceAssistant.thinking")}
            </p>
          ) : result === "failed" ? (
            <p role="alert">
              {t("traceAssistant.period.failed")}{" "}
              <button
                className="underline"
                type="button"
                onClick={() => void compare()}
              >
                {t("common.retry")}
              </button>
            </p>
          ) : (
            <Results result={result} page={request.meta.page} />
          )}
          {receipt && <ExecutionLink receipt={receipt} />}
        </div>
      )}
    </div>
  )
}
