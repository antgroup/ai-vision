import { useRef, useState } from "react"
import { Info } from "lucide-react"
import { useTranslation } from "react-i18next"
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import {
  compactTraceUsage,
  traceUsageNotes,
  type TraceUsageSummary,
} from "./traceUsage"

export function CompactTraceUsage({
  usage,
  showDetails = true,
}: {
  usage: TraceUsageSummary
  showDetails?: boolean
}) {
  const { t } = useTranslation()
  const [mode, setMode] = useState<"closed" | "preview" | "pinned">("closed")
  const triggerRef = useRef<HTMLButtonElement>(null)
  const { amount, indicators } = compactTraceUsage(usage, t)

  return (
    <span className="inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs whitespace-normal tabular-nums">
      <span className="font-medium whitespace-nowrap">{amount}</span>
      {showDetails && (
        <Tooltip
          open={mode !== "closed"}
          onOpenChange={(nextOpen) => {
            setMode((current) => {
              if (current === "pinned") return current
              return nextOpen ? "preview" : "closed"
            })
          }}
        >
          <TooltipTrigger asChild>
            <button
              ref={triggerRef}
              type="button"
              aria-label={t("nativeSpanUsage.breakdown")}
              aria-pressed={mode === "pinned"}
              className="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              onBlur={(event) => {
                if (event.relatedTarget) setMode("closed")
              }}
              onClick={(event) => {
                event.stopPropagation()
                event.preventDefault()
                setMode((current) =>
                  current === "pinned" ? "closed" : "pinned"
                )
              }}
            >
              <Info aria-hidden="true" className="size-3.5" />
            </button>
          </TooltipTrigger>
          <TooltipContent
            sideOffset={4}
            collisionPadding={12}
            className="max-w-[min(20rem,calc(100vw-1.5rem))] whitespace-normal"
            onEscapeKeyDown={() => setMode("closed")}
            onPointerDownOutside={(event) => {
              // The trigger is outside the tooltip content. Its click handler
              // owns repeat activation.
              if (!triggerRef.current?.contains(event.target as Node)) {
                setMode("closed")
              }
            }}
            onClick={(event) => event.stopPropagation()}
          >
            <ExactTraceUsage usage={usage} />
          </TooltipContent>
        </Tooltip>
      )}
      {indicators.map((indicator) => (
        <span
          key={indicator}
          className="rounded-sm bg-amber-500/10 px-1.5 py-0.5 font-sans text-amber-800 dark:text-amber-300"
        >
          {indicator}
        </span>
      ))}
    </span>
  )
}

function ExactTraceUsage({ usage }: { usage: TraceUsageSummary }) {
  const { t, i18n } = useTranslation()
  const locale = i18n.resolvedLanguage
  const counts = [
    [t("nativeSpanUsage.total"), usage.totalTokens],
    [t("nativeSpanUsage.input"), usage.inputTokens],
    [t("nativeSpanUsage.output"), usage.outputTokens],
    [t("nativeSpanUsage.cacheRead"), usage.cacheReadTokens],
    [t("nativeSpanUsage.cacheCreation"), usage.cacheCreationTokens],
  ] as const
  return (
    <div className="space-y-1.5">
      <dl className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-0.5">
        {counts.map(([label, count]) => (
          <div key={label} className="contents">
            <dt>{label}</dt>
            <dd className="text-right tabular-nums">
              {count?.toLocaleString(locale) ?? t("traceLabels.unknown")}
            </dd>
          </div>
        ))}
      </dl>
      {usage.knownSubtotal !== null && (
        <p>
          {t("metrics.framework.knownSubtotal", {
            count: usage.knownSubtotal,
            tokens: usage.knownSubtotal.toLocaleString(locale),
          })}
        </p>
      )}
      {traceUsageNotes(usage, t).map((note) => (
        <p key={note}>{note}</p>
      ))}
    </div>
  )
}
