import { useMemo } from "react"
import type { TFunction } from "i18next"
import {
  AudioLines,
  Blocks,
  Database,
  FileCode2,
  FileText,
  FileType,
  Film,
  ImageIcon,
  MessageSquare,
  Plug,
  Presentation,
  type LucideIcon,
} from "lucide-react"
import {
  TRACE_CONTENT_TYPES,
  type TraceContentType,
} from "@/agents/traces/traceContentFilter"

export const traceContentIcons: Record<TraceContentType, LucideIcon> = {
  image: ImageIcon,
  audio: AudioLines,
  video: Film,
  pdf: FileText,
  markdown: FileType,
  html: FileCode2,
  powerpoint: Presentation,
  conversation: MessageSquare,
  mcp: Plug,
  skill: Blocks,
  memory: Database,
}

export function matchingNodeContentType(
  icon: LucideIcon,
  types?: ReadonlySet<TraceContentType>
): TraceContentType | undefined {
  if (types) {
    for (const type of types) {
      if (traceContentIcons[type] === icon) return type
    }
  }
}

export function useTraceContentMarkerLabels(t: TFunction) {
  return useMemo(
    () => ({
      content: t("traceContentFilter.label"),
      matched: t("traceContentFilter.matched"),
      topics: Object.fromEntries(
        TRACE_CONTENT_TYPES.map((type) => [
          type,
          t(`traceContent.topics.${type}`),
        ])
      ) as Record<TraceContentType, string>,
    }),
    [t]
  )
}

export type MarkerLabels = ReturnType<typeof useTraceContentMarkerLabels>
