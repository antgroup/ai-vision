import { useTranslation } from "react-i18next"

import { LabsStatStrip } from "@/components/labs/shared/LabsStatStrip"
import { formatMs, formatPercent } from "@/components/labs/shared/labsFormat"
import { errorRateTone, mcpStatusCoverage } from "@/labs/mcp/mcpDisplay"

import { skillProvenanceCounts } from "@/labs/skill/skillDisplay"

import type { SkillFailures } from "./skillFailures"
import type { SkillOverview as SkillOverviewData } from "./types"

export function SkillOverview({
  overview,
  failures,
  slowestSkillName,
  slowestP50SkillName,
}: {
  overview: SkillOverviewData
  failures: SkillFailures
  slowestSkillName?: string
  slowestP50SkillName?: string
}) {
  const { t } = useTranslation()
  const hasCalls = overview.calls > 0
  const provenance = skillProvenanceCounts(overview)
  const failureHint = (kind: keyof SkillFailures) => {
    const { names, total, complete } = failures[kind]
    if (total === 0 && complete) return undefined
    return t(`labs.skill.topic.${kind}Summary`, {
      events: total?.toLocaleString() ?? "—",
      skills: complete ? names.size : names.size ? `≥${names.size}` : "—",
    })
  }
  const readSummary = failureHint("reads")
  const source = !hasCalls
    ? undefined
    : provenance
      ? t("labs.skill.provenance.counts", provenance)
      : t("labs.skill.provenance.unknownTotals")
  const errorSummary = [
    failureHint("calls"),
    mcpStatusCoverage({ ...overview, errors: undefined }, t),
  ]
    .filter(Boolean)
    .join(" · ")

  return (
    <LabsStatStrip
      columns={4}
      items={[
        {
          label: t("labs.skill.provenance.records"),
          value: overview.calls?.toLocaleString() ?? "—",
          hint: readSummary ?? source,
          help: [readSummary && source, t("labs.skill.provenance.help")]
            .filter(Boolean)
            .join("\n\n"),
        },
        {
          label: t("labs.skill.provenance.errorRate"),
          value: hasCalls ? formatPercent(overview.errorRate) : "—",
          hint: errorSummary || undefined,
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
