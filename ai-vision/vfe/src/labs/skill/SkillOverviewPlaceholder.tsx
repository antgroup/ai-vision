import { useTranslation } from "react-i18next"

import { LabsCatalogueOverview } from "@/components/labs/shared/LabsCatalogueLayout"
import {
  SKILL_FAILURE_GRID_CLASS,
  SKILL_FAILURE_LABELS,
  SKILL_FAILURE_TILE_CLASS,
} from "@/labs/skill/skillDisplay"
import { cn } from "@/lib/utils"

/**
 * Reserves the loaded Skill overview height while stats are pending or failed.
 * Tiles keep the real label and hint copy so they wrap like the loaded tiles.
 */
export function SkillOverviewPlaceholder({ loading }: { loading: boolean }) {
  const { t } = useTranslation()
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <LabsCatalogueOverview columns={4} loading={loading}>
        {null}
      </LabsCatalogueOverview>
      <div
        aria-hidden="true"
        className={cn(SKILL_FAILURE_GRID_CLASS, !loading && "invisible")}
      >
        {SKILL_FAILURE_LABELS.map((label) => (
          <div
            key={label}
            className={cn(
              SKILL_FAILURE_TILE_CLASS,
              "border-[var(--color-border)] bg-[var(--color-bg-page)]"
            )}
          >
            <span className="text-sm font-medium text-[var(--color-text-primary)]">
              {t(`labs.skill.failures.${label}`)}
            </span>
            <span className="flex h-8 items-center gap-2">
              <span className="h-7 w-10 rounded bg-muted" />
              <span className="h-3 w-20 rounded bg-muted" />
            </span>
            <span className="text-[var(--color-text-description)]">
              {t(`labs.skill.failures.${label}Hint`)}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
