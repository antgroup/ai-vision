import { useState } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown } from "lucide-react"
import { TraceContentIcon } from "@/components/traces/shared/TraceContentMarker"
import { Button } from "@/components/ui/button"
import { useIsMobile } from "@/hooks/use-mobile"
import { cn } from "@/lib/utils"
import { SpanFilterHelp } from "./SpanFilterHelp"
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
  const [expanded, setExpanded] = useState(false)
  const inlineLimit = useIsMobile() ? 2 : 3
  if (groups.size === 0 && !partial) return null

  const topics = [...groups].sort(
    ([a], [b]) => Number(listMatches.has(b)) - Number(listMatches.has(a))
  )
  const visibleTopics = expanded ? topics : topics.slice(0, inlineLimit)
  if (!expanded && selectedTopic) {
    const selected = topics.find(([topic]) => topic === selectedTopic)
    if (selected && !visibleTopics.includes(selected)) {
      visibleTopics[inlineLimit - 1] = selected
    }
  }
  const extraCount = groups.size - inlineLimit
  const title = t("traceContent.indexTitle")
  return (
    <section
      aria-label={title}
      className="flex max-w-full min-w-0 flex-wrap items-center gap-1"
      data-testid="trace-content-index"
    >
      <div className="inline-flex items-center gap-0.5">
        <span className="text-xs text-muted-foreground">
          {t("traceContentFilter.label")}
        </span>
        {groups.size > 0 && (
          <SpanFilterHelp
            name="content-shortcuts"
            label={t("traceContent.indexHelp")}
          >
            <p>{t("traceContent.indexHint")}</p>
          </SpanFilterHelp>
        )}
      </div>
      {visibleTopics.map(([topic, count]) => {
        const label = t(`traceContent.topics.${topic}`)
        const selected = topic === selectedTopic && !sourceHidden
        const listMatch = listMatches.has(topic)
        return (
          <Button
            key={topic}
            type="button"
            size="xs"
            variant={selected ? "default" : listMatch ? "secondary" : "ghost"}
            className={cn(
              "h-6 gap-1 rounded-md px-1.5 text-xs",
              !selected && "font-normal",
              listMatch && !selected && "border-input"
            )}
            data-list-content-match={listMatch || undefined}
            aria-pressed={selected}
            aria-description={
              listMatch ? t("traceContentFilter.matched") : undefined
            }
            aria-label={
              count > 0
                ? t("traceContent.indexAction", { topic: label, count })
                : t(
                    partial
                      ? "traceContent.indexSpanAction"
                      : "traceContent.indexTraceAction",
                    { topic: label }
                  )
            }
            onClick={() => onChoose(topic)}
          >
            <TraceContentIcon type={topic} className="size-3" />
            {label}
            {count > 0 && (
              <span
                className={cn(
                  "min-w-4 rounded px-1 text-center text-[10px] leading-4 tabular-nums",
                  selected
                    ? "bg-primary-foreground/15"
                    : "bg-muted text-muted-foreground"
                )}
              >
                {count}
              </span>
            )}
          </Button>
        )
      })}
      {extraCount > 0 && (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="h-6 gap-0.5 rounded-md px-1.5 text-xs font-normal text-muted-foreground"
          aria-expanded={expanded}
          aria-label={
            expanded
              ? t("common.collapse")
              : t("common.showAll", { count: extraCount })
          }
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? t("common.collapse") : `+${extraCount}`}
          <ChevronDown
            aria-hidden="true"
            className={cn("size-3", expanded && "rotate-180")}
          />
        </Button>
      )}
      {partial && (
        <p className="w-full text-xs text-muted-foreground">
          {t("traceContent.indexPartial")}
        </p>
      )}
      {sourceHidden && (
        <div className="flex w-full flex-wrap items-center justify-between gap-x-2 gap-y-1 text-xs">
          <span role="status" className="text-muted-foreground">
            {t("traceContent.indexHidden")}
          </span>
          <button
            type="button"
            className="rounded font-medium underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-ring"
            onClick={onReveal}
          >
            {t("nativeSpanFilters.revealSelected")}
          </button>
        </div>
      )}
    </section>
  )
}
