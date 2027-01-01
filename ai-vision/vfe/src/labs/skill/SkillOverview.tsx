import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"

import {
  skillFailureBreakdown,
  skillProvenanceCounts,
} from "@/labs/skill/skillDisplay"

import type { SkillOverview as SkillOverviewData, SkillStat } from "./types"

export function SkillOverview({
  overview,
  skills,
  slowestSkillName,
  slowestP50SkillName,
}: {
  overview: SkillOverviewData
  skills?: SkillStat[]
  slowestSkillName?: string
  slowestP50SkillName?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const provenance = skillProvenanceCounts(overview)
  const breakdown = skillFailureBreakdown(skills ?? [], overview)
  const failedReadsHint =
    breakdown.failedReads !== null && breakdown.failedReads > 0
      ? [
          t("labs.skill.provenance.failedReads", {
            count: breakdown.failedReads,
          }),
          breakdown.failedReadSkills !== null &&
            t("labs.skill.provenance.affectedSkills", {
              count: breakdown.failedReadSkills,
            }),
        ]
          .filter(Boolean)
          .join(" · ")
      : null
  const recordSummary = [
    hasCalls &&
      (provenance
        ? t("labs.skill.provenance.counts", provenance)
        : t("labs.skill.provenance.unknownTotals")),
    failedReadsHint,
  ]
    .filter(Boolean)
    .join(" · ")
  const invocationErrorsHint =
    breakdown.invocationErrors !== null && breakdown.invocationErrors > 0
      ? [
          t("labs.skill.provenance.invocationErrors", {
            count: breakdown.invocationErrors,
          }),
          breakdown.invocationErrorSkills !== null &&
            t("labs.skill.provenance.affectedSkills", {
              count: breakdown.invocationErrorSkills,
            }),
        ]
          .filter(Boolean)
          .join(" · ")
      : null
  const errorRateHint = [invocationErrorsHint, mcpStatusCoverage(overview, t)]
    .filter(Boolean)
    .join(" · ")

  return (
    <LabsStatStrip
      columns={4}
      items={[
        {
          label: t("labs.skill.provenance.records"),
          value: overview.calls.toLocaleString(),
          hint: recordSummary || undefined,
          help: t("labs.skill.provenance.help"),
        },
        {
          label: t("labs.skill.provenance.errorRate"),
          value: hasCalls ? formatPercent(overview.errorRate) : "—",
          hint: errorRateHint || undefined,
          tone: hasCalls ? errorRateTone(overview.errorRate) : "default",
        },
        {
          label: t("labs.skill.overview.slowestP95"),
          value:
            hasCalls && overview.p95Ms !== null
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
            hasCalls && overview.p50Ms !== null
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
