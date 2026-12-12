import { memo } from "react"
import { Ellipsis } from "lucide-react"
import {
  TRACE_CONTENT_TYPES,
  type TraceContentType,
} from "@/agents/traces/traceContentFilter"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import { cn } from "@/lib/utils"

import { traceContentIcons, type MarkerLabels } from "./traceContentIcons"

export function TraceContentIcon({
  type,
  className,
}: {
  type: TraceContentType
  className?: string
}) {
  const Icon = traceContentIcons[type]
  return (
    <Icon aria-hidden="true" className={cn("size-3.5 shrink-0", className)} />
  )
}

/** The existing node glyph can carry an identical content match without a second icon. */
export const MatchedTraceNodeIcon = memo(function MatchedTraceNodeIcon({
  type,
  labels,
}: {
  type: TraceContentType
  labels: MarkerLabels
}) {
  const Icon = traceContentIcons[type]
  const description = `${labels.content} · ${labels.topics[type]}`
  return (
    <span
      role="img"
      aria-label={description}
      title={description}
      className="relative block after:absolute after:-top-0.5 after:-right-0.5 after:size-1 after:rounded-full after:bg-foreground after:ring-1 after:ring-background"
    >
      <Icon aria-hidden="true" size={15} strokeWidth={1.8} />
    </span>
  )
})

export const TraceContentMarker = memo(function TraceContentMarker({
  types,
  labels,
  representedByNode,
  showDetails = false,
}: {
  types: readonly TraceContentType[] | ReadonlySet<TraceContentType>
  labels: MarkerLabels
  representedByNode?: TraceContentType
  showDetails?: boolean
}) {
  const selected = "has" in types ? types : new Set(types)
  const topics = TRACE_CONTENT_TYPES.filter(
    (type) => selected.has(type) && type !== representedByNode
  )
  const [first, second] = topics
  if (!first) return null

  const heading = showDetails ? labels.matched : labels.content
  const description = [
    heading,
    ...topics.map((type) => labels.topics[type]),
  ].join(" · ")
  const symbols = (
    <>
      <TraceContentIcon type={first} />
      {topics.length > 2 ? (
        <Ellipsis aria-hidden="true" className="size-3" />
      ) : (
        second && <TraceContentIcon type={second} />
      )}
    </>
  )
  const markerClass =
    "inline-flex h-4 shrink-0 items-center gap-0.5 text-muted-foreground"

  if (!showDetails) {
    return (
      <span
        role="img"
        aria-label={description}
        title={description}
        className={markerClass}
      >
        {symbols}
      </span>
    )
  }
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={description}
          title={description}
          onClick={(event) => event.stopPropagation()}
          className={cn(
            markerClass,
            "relative min-w-5 justify-center rounded-sm px-0.5 after:absolute after:-inset-x-0.5 after:-inset-y-1 hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          )}
        >
          {symbols}
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        aria-label={heading}
        onClick={(event) => event.stopPropagation()}
        className="w-fit max-w-[calc(100vw-2rem)] gap-2 p-3"
      >
        <p className="text-xs font-medium">{heading}</p>
        <ul className="grid gap-1.5 text-xs">
          {topics.map((type) => (
            <li key={type} className="flex items-center gap-2">
              <TraceContentIcon type={type} className="text-muted-foreground" />
              {labels.topics[type]}
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  )
})
