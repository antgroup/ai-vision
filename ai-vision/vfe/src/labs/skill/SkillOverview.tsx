import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"
import { cn } from "@/lib/utils"

import {
  SKILL_FAILURE_GRID_CLASS,
  SKILL_FAILURE_TILE_CLASS,
  skillProvenanceCounts,
  summarizeSkillFailures,
} from "@/labs/skill/skillDisplay"

import type { SkillCatalogueFilter } from "./skillDisplay"
import type { SkillOverview as SkillOverviewData, SkillStat } from "./types"

export function SkillOverview({
  overview,
  skills = [],
  activeFilter,
  onSelectFilter,
  slowestSkillName,
  slowestP50SkillName,
}: {
  overview: SkillOverviewData
  skills?: ReadonlyArray<SkillStat>
  activeFilter?: SkillCatalogueFilter
  onSelectFilter?: (next: SkillCatalogueFilter) => void
  slowestSkillName?: string
  slowestP50SkillName?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const provenance = skillProvenanceCounts(overview)
  const { failedReads, invocationErrors, allErrors } = summarizeSkillFailures(
    overview,
    skills
  )
  const filters = [
    { filter: "readError", label: "readFailures", ...failedReads },
    {
      filter: "invocationError",
      label: "invocationErrors",
      ...invocationErrors,
    },
    { filter: "error", label: "allErrors", ...allErrors },
  ] as const
  const recordSummary = [
    hasCalls &&
      (provenance
        ? t("labs.skill.provenance.counts", provenance)
        : t("labs.skill.provenance.unknownTotals")),
    failedReads.count !== null &&
      failedReads.count > 0 &&
      t("labs.skill.provenance.failedReads", { count: failedReads.count }),
  ]
    .filter(Boolean)
    .join(" · ")

  return (
    <div className="flex min-w-0 flex-col gap-3">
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
            help: t("labs.skill.failures.errorRateHelp"),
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
      <div
        role="group"
        aria-label={t("labs.skill.failures.ariaLabel")}
        className={SKILL_FAILURE_GRID_CLASS}
      >
        {filters.map(({ filter, label, count, affectedSkills }) => {
          const active = activeFilter === filter
          return (
            <button
              key={filter}
              type="button"
              disabled={!onSelectFilter}
              aria-pressed={active}
              onClick={() => onSelectFilter?.(active ? "all" : filter)}
              className={cn(
                SKILL_FAILURE_TILE_CLASS,
                "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--color-labs)] enabled:cursor-pointer enabled:hover:border-[var(--color-labs)]",
                active
                  ? "border-[var(--color-border-labs)] bg-[var(--color-bg-labs)]"
                  : "border-[var(--color-border)] bg-[var(--color-bg-page)]"
              )}
            >
              <span className="text-sm font-medium text-[var(--color-text-primary)]">
                {t(`labs.skill.failures.${label}`)}
              </span>
              <span className="flex flex-wrap items-baseline gap-x-2">
                <span
                  className={cn(
                    "font-stats text-2xl leading-8 font-semibold",
                    count !== null && count > 0 && "text-[var(--color-error)]"
                  )}
                >
                  {count?.toLocaleString() ?? "—"}
                </span>
                <span>
                  {affectedSkills !== null
                    ? t("labs.skill.failures.affectedSkills", {
                        count: affectedSkills,
                      })
                    : t("labs.skill.failures.affectedUnknown")}
                </span>
              </span>
              <span className="text-[var(--color-text-description)]">
                {t(`labs.skill.failures.${label}Hint`)}
              </span>
            </button>
          )
        })}
      </div>
    </div>
  )
}
