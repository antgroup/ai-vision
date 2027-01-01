import { useTranslation } from "react-i18next"

import {
  LabsStatStrip,
  type StatItem,
} from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"

import { skillProvenanceCounts } from "@/labs/skill/skillDisplay"

import type { SkillOverview as SkillOverviewData, SkillStat } from "./types"

export function SkillOverview({
  overview,
  statByName,
  slowestSkillName,
  slowestP50SkillName,
}: {
  overview: SkillOverviewData
  statByName: ReadonlyMap<string, SkillStat>
  slowestSkillName?: string
  slowestP50SkillName?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const provenance = skillProvenanceCounts(overview)
  const failureMetric = (
    label: string,
    field: "failedReads" | "errors"
  ): StatItem => {
    if (!statByName.size)
      return { label, value: overview[field]?.toLocaleString() ?? "—" }
    const counts = Array.from(statByName.values(), (stat) => stat[field])
    const complete =
      counts.length === overview.skillCount &&
      counts.every((count): count is number => Number.isFinite(count))
    const total =
      overview[field] ??
      (complete ? counts.reduce((sum, count) => sum + count, 0) : undefined)
    return {
      label,
      value: total?.toLocaleString() ?? "—",
      hint: complete
        ? t("labs.skill.overview.affected", {
            count: counts.filter((count) => count > 0).length,
          })
        : t("labs.skill.overview.affectedUnknown"),
      tone: total ? "error" : "default",
    }
  }

  return (
    <LabsStatStrip
      columns={6}
      items={[
        {
          label: t("labs.skill.provenance.records"),
          value: overview.calls?.toLocaleString() ?? "—",
          hint: !hasCalls
            ? undefined
            : provenance
              ? t("labs.skill.provenance.counts", provenance)
              : t("labs.skill.provenance.unknownTotals"),
          help: t("labs.skill.provenance.help"),
        },
        failureMetric(t("labs.skill.topic.filterread"), "failedReads"),
        failureMetric(t("labs.skill.topic.filterinvocation"), "errors"),
        {
          label: t("labs.skill.provenance.errorRate"),
          value: hasCalls ? formatPercent(overview.errorRate) : "—",
          hint: mcpStatusCoverage(overview, t),
          tone: hasCalls ? errorRateTone(overview.errorRate) : "default",
        },
        {
          label: t("labs.skill.overview.slowestP95"),
          value:
            hasCalls && typeof overview.p95Ms === "number"
              ? formatMs(overview.p95Ms)
              : "—",
          hint: hasCalls
            ? slowestSkillName || t("labs.skill.overview.slowestP95Hint")
            : undefined,
          help: [
            t("labs.skill.overview.p95Help"),
            t("labs.common.percentile.p95"),
            t("labs.skill.durationHelp"),
            t("labs.common.percentile.samples"),
          ].join("\n\n"),
        },
        {
          label: t("labs.skill.overview.slowestP50"),
          value:
            hasCalls && typeof overview.p50Ms === "number"
              ? formatMs(overview.p50Ms)
              : "—",
          hint: hasCalls
            ? slowestP50SkillName || t("labs.skill.overview.slowestP50Hint")
            : undefined,
          help: [
            t("labs.skill.overview.p50Help"),
            t("labs.common.percentile.p50"),
            t("labs.skill.durationHelp"),
            t("labs.common.percentile.samples"),
          ].join("\n\n"),
        },
      ]}
    />
  )
}
