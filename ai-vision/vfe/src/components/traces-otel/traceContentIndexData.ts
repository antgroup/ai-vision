import {
  TRACE_CONTENT_TYPES,
  TRACE_FILE_TYPES,
  type TraceContentFilter,
} from "@/agents/traces/traceContentFilter"
import { parseTimestampNs } from "./format"
import type { TraceContentSource, TraceContentTopic } from "./traceContent"
import type { NativeTraceContentMatch, OTelSpan } from "./types"

const fileContentTopics = new Set<TraceContentTopic>(TRACE_FILE_TYPES)

export function isFileContentTopic(topic: TraceContentTopic): boolean {
  return fileContentTopics.has(topic)
}

export function outlineContentMatches(
  matches: readonly NativeTraceContentMatch[] | undefined,
  spans: ReadonlyMap<string, OTelSpan>,
  traceId: string,
  canReadMedia: boolean
): TraceContentSource[] {
  return (matches ?? []).filter((match) => {
    const span = spans.get(match.spanId)
    const start = span?.start_time_unix_nano
    return (
      span?.trace_id === traceId &&
      !!start &&
      parseTimestampNs(start)?.toString() === match.spanStartNs &&
      (match.sourceRevision === undefined ||
        match.sourceRevision === span.source_row_revision) &&
      (!isFileContentTopic(match.topic) || (canReadMedia && !!match.direction))
    )
  })
}

export function buildTraceContentIndex(
  allSources: readonly TraceContentSource[],
  filter: TraceContentFilter | undefined,
  outlineMatches: readonly TraceContentSource[] = []
) {
  const sources = new Map<TraceContentTopic, Map<string, TraceContentSource>>()
  const listMatches = new Set<TraceContentTopic>()
  const listBadges = new Map<string, Set<TraceContentTopic>>()
  const preferred = new Map<TraceContentTopic, string>()
  const matchesList = (source: TraceContentSource) =>
    filter &&
    (filter.types.length > 0
      ? filter.types.includes(source.topic)
      : isFileContentTopic(source.topic)) &&
    (!isFileContentTopic(source.topic) ||
      filter.direction === "any" ||
      filter.direction === source.direction)

  for (const source of allSources) {
    const listMatch = matchesList(source)
    let group = sources.get(source.topic)
    if (!group) {
      group = new Map()
      sources.set(source.topic, group)
    }
    // Count each source span once. Prefer the direction selected in the list.
    if (!group.has(source.spanId) || listMatch) group.set(source.spanId, source)
    if (listMatch) {
      listMatches.add(source.topic)
      let badges = listBadges.get(source.spanId)
      if (!badges) {
        badges = new Set()
        listBadges.set(source.spanId, badges)
      }
      badges.add(source.topic)
    }
  }
  const counts = new Map(
    [...sources].map(([topic, group]) => [topic, group.size])
  )
  for (const source of outlineMatches) {
    if (!matchesList(source)) continue
    preferred.set(source.topic, source.spanId)
    const group = sources.get(source.topic)
    if (!group) sources.set(source.topic, new Map([[source.spanId, source]]))
    else if (!group.has(source.spanId)) group.set(source.spanId, source)
    listMatches.add(source.topic)
    const badges = listBadges.get(source.spanId) ?? new Set()
    badges.add(source.topic)
    listBadges.set(source.spanId, badges)
  }
  const groups = new Map<TraceContentTopic, number>()
  for (const topic of TRACE_CONTENT_TYPES) {
    const group = sources.get(topic)
    if (!group?.size) continue
    groups.set(topic, counts.get(topic) ?? 0)
    if (listMatches.has(topic)) {
      const matchOrder = (spanId: string) =>
        preferred.get(topic) === spanId
          ? 2
          : Number(listBadges.get(spanId)?.has(topic) ?? false)
      sources.set(
        topic,
        new Map([...group].sort(([a], [b]) => matchOrder(b) - matchOrder(a)))
      )
    }
  }
  return { sources, groups, listMatches, listBadges }
}
