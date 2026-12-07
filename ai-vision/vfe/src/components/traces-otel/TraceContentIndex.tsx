import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import type { TraceContentTopic } from "./traceContent"

interface TraceContentIndexProps {
  groups: ReadonlyMap<TraceContentTopic, number>
  listMatches: ReadonlySet<TraceContentTopic>
  partial?: boolean
  selectedTopic?: TraceContentTopic
  sourceHidden: boolean
  onChoose: (topic: TraceContentTopic) => void
  onReveal: () => void
}

export function TraceContentIndex({
  groups,
  listMatches,
  partial = false,
  selectedTopic,
  sourceHidden,
  onChoose,
  onReveal,
}: TraceContentIndexProps) {
  const { t } = useTranslation()
  if (groups.size === 0 && !partial) return null

  const title = t("traceContent.indexTitle")
  return (
    <section
      aria-label={title}
      className="space-y-1.5 border-b px-3 py-2"
      data-testid="trace-content-index"
    >
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
        <h3 className="font-medium">{title}</h3>
        <span className="text-muted-foreground">
          {t(partial ? "traceContent.indexPartial" : "traceContent.indexHint")}
        </span>
      </div>
      <div className="flex flex-wrap gap-1">
        {[...groups].map(([topic, count]) => {
          const label = t(`traceContent.topics.${topic}`)
          const selected = topic === selectedTopic && !sourceHidden
          const listMatch = listMatches.has(topic)
          return (
            <Button
              key={topic}
              type="button"
              size="sm"
              variant="outline"
              className={cn(
                "h-7 gap-1 px-2 text-xs",
                (listMatch || selected) &&
                  "border-[var(--color-border-labs)] bg-[var(--color-bg-labs-tag)] text-[var(--color-labs)] hover:bg-[var(--color-bg-labs-tag)] hover:text-[var(--color-labs)] dark:bg-[var(--color-bg-labs-tag)] dark:hover:bg-[var(--color-bg-labs-tag)]",
                selected && "border-[var(--color-labs)]"
              )}
              data-list-content-match={listMatch || undefined}
              aria-pressed={selected}
              aria-label={
                count === 0
                  ? t("traceContent.indexTraceAction", { topic: label })
                  : t("traceContent.indexAction", { topic: label, count })
              }
              onClick={() => onChoose(topic)}
            >
              {label}
              {count > 0 && (
                <span className="text-[10px] tabular-nums">{count}</span>
              )}
            </Button>
          )
        })}
      </div>
      {sourceHidden && (
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-xs">
          <span role="status" className="text-muted-foreground">
            {t("traceContent.indexHidden")}
          </span>
          <button
            type="button"
            className="rounded px-1 font-medium underline focus-visible:outline-2 focus-visible:outline-ring"
            onClick={onReveal}
          >
            {t("nativeSpanFilters.revealSelected")}
          </button>
        </div>
      )}
    </section>
  )
}
