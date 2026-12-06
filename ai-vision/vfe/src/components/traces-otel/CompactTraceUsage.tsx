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
  const [open, setOpen] = useState(false)
  const pinnedRef = useRef(false)
  const closingClickRef = useRef(false)
  const { amount, indicators } = compactTraceUsage(usage, t)

  return (
    <span className="inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs whitespace-normal tabular-nums">
      <span className="font-medium whitespace-nowrap">{amount}</span>
      {showDetails && (
        <Tooltip
          open={open}
          onOpenChange={(nextOpen) => {
            if (!nextOpen) pinnedRef.current = false
            setOpen(nextOpen)
          }}
        >
          <TooltipTrigger asChild>
            <button
              type="button"
              aria-label={t("nativeSpanUsage.breakdown")}
              className="inline-flex size-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              onPointerDown={() => {
                closingClickRef.current = open && pinnedRef.current
              }}
              onKeyDown={() => {
                closingClickRef.current = false
              }}
              onClick={(event) => {
                event.stopPropagation()
                // Radix closes tooltips on pointerdown by default. Pin details
                // open on first activation (including after hover) and toggle
                // off on repeat activation.
                event.preventDefault()
                if (closingClickRef.current) {
                  closingClickRef.current = false
                  return
                }
                if (open && pinnedRef.current) {
                  pinnedRef.current = false
                  setOpen(false)
                  return
                }
                pinnedRef.current = true
                setOpen(true)
              }}
            >
              <Info aria-hidden="true" className="size-3.5" />
            </button>
          </TooltipTrigger>
          <TooltipContent
            sideOffset={4}
            collisionPadding={12}
            className="max-w-[min(20rem,calc(100vw-1.5rem))] whitespace-normal"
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
