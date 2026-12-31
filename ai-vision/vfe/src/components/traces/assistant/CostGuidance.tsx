import { ExternalLink, RefreshCw } from "lucide-react"
import { useTranslation } from "react-i18next"
import { useSpace } from "@/contexts/SpaceContext"
import { pricingFailureReasons } from "@/features/model-pricing/presentation"
import { isValidPricingWindow } from "@/features/model-pricing/timeRange"

type Props = {
  spaceId: string
  unknownReasons?: Record<string, number>
  missingPricing?: boolean
  range?: { from: number; to: number }
  onRefresh?: () => void
}

// The inventory is space-wide. Never forward trace filters, identities or
// backend reason details, or silently substitute a different time window.
function pricingWindow(range: Props["range"]) {
  if (!range) return
  const from = new Date(range.from).toJSON()
  const to = new Date(range.to).toJSON()
  if (from && to && isValidPricingWindow({ from, to })) return { from, to }
}

export function CostGuidance({
  spaceId,
  unknownReasons = {},
  missingPricing,
  range,
  onRefresh,
}: Props) {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  if (
    currentSpace?.id !== spaceId ||
    !currentSpace.permissions.includes("model_pricing.read")
  )
    return null

  const canManage = currentSpace.permissions.includes("model_pricing.manage")
  const reasons = pricingFailureReasons(unknownReasons)
  const has = (...codes: string[]) =>
    reasons.some(({ code }) => codes.includes(code))
  const needsPrice =
    missingPricing ||
    has("price_not_configured", "price_not_effective", "price_bucket_missing")
  const reviewRules = has(
    "invalid_price_configuration",
    "ambiguous_price_configuration"
  )
  const bounds = !reviewRules && pricingWindow(range)
  const search = new URLSearchParams({
    spaceId,
    ...(bounds || { tab: "rules" }),
  })
  const action =
    "inline-flex min-h-8 items-center gap-1 rounded-sm font-medium text-foreground underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-ring"

  return (
    <div
      data-testid="cost-guidance"
      className="space-y-1.5 text-xs leading-relaxed [overflow-wrap:anywhere] text-muted-foreground"
    >
      {has("model_unknown", "provider_unknown") && (
        <p>{t("modelPricing.workspace.missingIdentityHint")}</p>
      )}
      {has(
        "usage_missing",
        "pricing_time_missing",
        "overlapping_usage_buckets"
      ) && <p>{t("assistantPricing.telemetry")}</p>}
      {has("tariff_condition_missing") && (
        <p>{t("modelPricing.cost.popup.reasons.tariff_condition_missing")}</p>
      )}
      {has("invalid_metered_usage") && (
        <p>{t("modelPricing.cost.popup.reasons.invalid_metered_usage")}</p>
      )}
      {has("invalid_reported_cost") && (
        <p>{t("modelPricing.cost.popup.reasons.invalid_reported_cost")}</p>
      )}
      {has("unsupported_pricing") && (
        <p>{t("modelPricing.cost.popup.reasons.unsupported")}</p>
      )}
      {reviewRules && <p>{t("modelPricing.cost.popup.reasons.rules")}</p>}
      {needsPrice && <p>{t("modelPricing.cost.popup.reasons.price")}</p>}
      {(needsPrice || reviewRules) && (
        <>
          {!canManage && <p>{t("assistantPricing.askAdmin")}</p>}
          {canManage && !reviewRules && (
            <p>
              {t(
                bounds ? "assistantPricing.overview" : "assistantPricing.rules"
              )}
            </p>
          )}
          <p>
            {t(
              onRefresh ? "assistantPricing.return" : "assistantPricing.reload"
            )}
          </p>
        </>
      )}
      <div className="flex flex-wrap items-center gap-x-4">
        <a
          className={action}
          href={`/model-pricing?${search}`}
          target="_blank"
          rel="noopener noreferrer"
        >
          {t("nav.modelPricing")}
          <ExternalLink className="size-3.5" aria-hidden="true" />
          <span className="sr-only">{t("assistantPricing.newTab")}</span>
        </a>
        {onRefresh && (
          <button type="button" className={action} onClick={onRefresh}>
            <RefreshCw className="size-3.5" aria-hidden="true" />
            {t("assistantPricing.refresh")}
          </button>
        )}
      </div>
    </div>
  )
}
