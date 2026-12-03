import {
  TRACE_CONTENT_TYPES,
  type TraceContentFilter,
} from "@/agents/traces/traceContentFilter"
import type { TraceContentSource, TraceContentTopic } from "./traceContent"

export function buildTraceContentIndex(
  allSources: readonly TraceContentSource[],
  filter: TraceContentFilter | undefined
) {
  const sources = new Map<TraceContentTopic, Map<string, TraceContentSource>>()
  const listMatches = new Set<TraceContentTopic>()
  const listBadges = new Map<string, Set<TraceContentTopic>>()
  for (const source of allSources) {
    const listMatch =
      filter &&
      (filter.types.length > 0
        ? filter.types.includes(source.topic)
        : !!source.direction) &&
      (!source.direction ||
        filter.direction === "any" ||
        filter.direction === source.direction)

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
  const groups = new Map<TraceContentTopic, number>()
  for (const topic of TRACE_CONTENT_TYPES) {
    const group = sources.get(topic)
    if (!group?.size) continue
    groups.set(topic, group.size)
    if (listMatches.has(topic)) {
      const matchesList = (id: string) =>
        Number(listBadges.get(id)?.has(topic) ?? false)
      sources.set(
        topic,
        new Map([...group].sort(([a], [b]) => matchesList(b) - matchesList(a)))
      )
    }
  }
  return { sources, groups, listMatches, listBadges }
}
