import { useTranslation } from "react-i18next"

import {
  LabsStatStrip,
  type StatItem,
} from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"

import { skillProvenanceCounts } from "@/labs/skill/skillDisplay"
import {
  knownCount,
  type SkillFailureSummary,
} from "@/labs/skill/skillFailures"

import type { SkillOverview as SkillOverviewData } from "./types"

export function SkillOverview({
  overview,
  failures,
  filter,
  onFilter,
  slowestSkillName,
  slowestP50SkillName,
}: {
  overview: SkillOverviewData
  failures: SkillFailureSummary
  filter: string
  onFilter: (filter: string) => void
  slowestSkillName?: string
  slowestP50SkillName?: string
}) {
  const { t } = useTranslation()
  const calls = knownCount(overview.calls)
  const hasCalls = calls !== null && calls > 0
  const provenance = skillProvenanceCounts(overview)
  const failureMetric = (kind: "read" | "invocation"): StatItem => {
    const { total, affected } = failures[kind]
    const label = t(`labs.skill.topic.filter${kind}`)
    const hint =
      affected === null
        ? t("labs.skill.overview.affectedUnknown")
        : t("labs.skill.overview.affected", { count: affected })
    return {
      label,
      value: total?.toLocaleString() ?? "—",
      tone: total ? "error" : "default",
      help: t(`labs.skill.overview.${kind}Help`),
      hint: affected ? (
        <button
          type="button"
          aria-label={`${label} · ${hint}`}
          aria-pressed={filter === kind}
          onClick={() => onFilter(filter === kind ? "all" : kind)}
          className="rounded-sm text-[var(--color-labs)] underline decoration-[var(--color-border-labs)] underline-offset-4 hover:decoration-current focus-visible:outline-2 focus-visible:outline-offset-2 aria-pressed:font-semibold aria-pressed:decoration-current"
        >
          {hint}
        </button>
      ) : (
        hint
      ),
    }
  }

  return (
    <LabsStatStrip
      columns={6}
      items={[
        {
          label: t("labs.skill.provenance.records"),
          value: calls?.toLocaleString() ?? "—",
          hint: hasCalls
            ? provenance
              ? t("labs.skill.provenance.counts", provenance)
              : t("labs.skill.provenance.unknownTotals")
            : undefined,
          help: t("labs.skill.provenance.help"),
        },
        failureMetric("read"),
        failureMetric("invocation"),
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
