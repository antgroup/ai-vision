import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"

import {
  skillErrorBreakdown,
  skillProvenanceCounts,
} from "@/labs/skill/skillDisplay"

import type { SkillOverview as SkillOverviewData, SkillStat } from "./types"

export function SkillOverview({
  overview,
  skills = [],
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
  const failedReads = overview.failedReads ?? 0
  const recordSummary = [
    hasCalls &&
      (provenance
        ? t("labs.skill.provenance.counts", provenance)
        : t("labs.skill.provenance.unknownTotals")),
    failedReads > 0 &&
      t("labs.skill.provenance.failedReads", { count: failedReads }),
  ]
    .filter(Boolean)
    .join(" · ")
  const breakdown = skillErrorBreakdown(skills)
  const showBreakdown =
    breakdown.failedReads > 0 ||
    breakdown.invocationErrors > 0 ||
    breakdown.hasMissingReadData ||
    breakdown.hasMissingInvocationData

  return (
    <div className="flex flex-col gap-2">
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
            hint: mcpStatusCoverage(overview, t),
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
      {showBreakdown ? (
        <div
          aria-label={t("labs.skill.overview.errorBreakdown")}
          className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs leading-5 text-[var(--color-text-description)]"
        >
          <span>
            {t("labs.skill.overview.readFailuresSummary", {
              count: breakdown.failedReads,
              skills: breakdown.failedReadSkillCount,
            })}
            {breakdown.hasMissingReadData
              ? ` · ${t("labs.skill.overview.missingDataUnknown")}`
              : ""}
          </span>
          <span>
            {t("labs.skill.overview.invocationErrorsSummary", {
              count: breakdown.invocationErrors,
              skills: breakdown.invocationErrorSkillCount,
            })}
            {breakdown.hasMissingInvocationData
              ? ` · ${t("labs.skill.overview.missingDataUnknown")}`
              : ""}
          </span>
          <span>
            {t("labs.skill.overview.distinctAffectedSkills", {
              skills: breakdown.combinedErrorSkillCount,
            })}
          </span>
        </div>
      ) : null}
    </div>
  )
}
