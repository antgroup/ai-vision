import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"

import {
  skillFailureTotals,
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
  skills: SkillStat[]
  slowestSkillName?: string
  slowestP50SkillName?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const provenance = skillProvenanceCounts(overview)
  const failureSummary = (field: "failedReads" | "errors") => {
    const totals = skillFailureTotals(skills, field)
    if (!totals) return t(`labs.skill.failures.${field}Unknown`)
    return (
      totals.failures > 0 &&
      t("labs.skill.failures.affected", {
        failures: t(
          field === "errors"
            ? "labs.skill.failures.errors"
            : "labs.skill.provenance.failedReads",
          { count: totals.failures }
        ),
        count: totals.skills,
      })
    )
  }
  const recordSummary = [
    hasCalls &&
      (provenance
        ? t("labs.skill.provenance.counts", provenance)
        : t("labs.skill.provenance.unknownTotals")),
    failureSummary("failedReads"),
  ]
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
          // The summary carries the error count, so coverage omits it.
          hint:
            [
              failureSummary("errors"),
              mcpStatusCoverage({ ...overview, errors: undefined }, t),
            ]
              .filter(Boolean)
              .join(" · ") || undefined,
          help: t("labs.skill.failures.help"),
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
