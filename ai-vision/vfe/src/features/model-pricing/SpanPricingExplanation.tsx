import { useRef, useState } from "react"
import { useTranslation } from "react-i18next"
import { Search } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import type { OTelSpan } from "@/components/traces-otel/types"
import { usePricingCurrency } from "./PricingCurrency"
import { PricingExplainDialog } from "./PricingExplainView"
import { classifySpanCost, extractSpanBillingIdentity } from "./spanBilling"
import { formatTimestampWithOffset } from "./timeFormat"

export function SpanPricingExplanation({
  spaceId,
  span,
}: {
  spaceId: string
  span: OTelSpan
}) {
  const { t, i18n } = useTranslation()
  const locale = i18n.resolvedLanguage || i18n.language
  const pricingCurrency = usePricingCurrency()
  const [explainOpen, setExplainOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)

  const classified = classifySpanCost(span)
  if (!classified) return null

  const identity = extractSpanBillingIdentity(span)
  const formatAmount = (
    amount: string | null | undefined,
    currency: string
  ) => {
    if (amount === null || amount === undefined) return null
    if (currency === "USD") {
      const formatted = pricingCurrency.format(amount)
      if (formatted.amount === null) return `USD ${amount}`
      return formatted.converted
        ? `≈ ${formatted.currency} ${formatted.amount}`
        : `${formatted.currency} ${formatted.amount}`
    }
    return `${currency} ${amount}`
  }

  const totalDisplay = formatAmount(classified.total, classified.currency)
  const subtotalDisplay = formatAmount(
    classified.knownSubtotal,
    classified.currency
  )
  const equivalent = classified.listPriceEquivalent
  const equivalentCurrency = equivalent?.currency || "USD"
  const equivalentTotal = formatAmount(equivalent?.total, equivalentCurrency)
  const equivalentSubtotal = formatAmount(
    equivalent?.knownSubtotal,
    equivalentCurrency
  )
  const unattributedReported = classified.reportedCost
  const unattributedTotal = formatAmount(
    unattributedReported?.total,
    unattributedReported?.currency || "USD"
  )

  const chargeBadgeKey =
    classified.kind === "non_additive"
      ? "nonAdditive"
      : classified.kind === "reported"
        ? classified.isExplicitZeroReported
          ? "reportedZero"
          : "reported"
        : classified.kind === "subscription"
          ? "subscription"
          : classified.kind === "partial"
            ? "partial"
            : classified.kind === "estimated"
              ? classified.valuationBasis === "current_catalog"
                ? "estimatedCatalog"
                : "estimatedRule"
              : "unknown"

  const reasonLabel = classified.reason
    ? t(`modelPricing.reasons.${classified.reason}`, {
        defaultValue: classified.reason.startsWith("unsupported_")
          ? t("modelPricing.reasons.unsupported_pricing")
          : classified.reason,
      })
    : null

  const initialProvider = identity.provider ?? identity.rawProvider ?? ""
  const initialModel = identity.model ?? identity.rawModel ?? ""
  const canAutoLookup = Boolean(initialProvider.trim() && initialModel.trim())

  const traceHeaderNotice = (
    <div
      data-testid="span-explain-config-notice"
      className="space-y-1 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs leading-relaxed"
    >
      <p className="font-medium text-foreground">
        {t("modelPricing.traceExplain.separateLookupTitle")}
      </p>
      <p className="text-muted-foreground">
        {classified.kind === "reported"
          ? t("modelPricing.traceExplain.reportedPrecedenceNotice", {
              amount:
                totalDisplay ?? `${classified.currency} ${classified.total}`,
            })
          : t("modelPricing.traceExplain.separateLookupNotice")}
      </p>
    </div>
  )

  const matchedRuleProvenance = (
    <>
      {classified.valuationBasis === "current_catalog" ? (
        <p className="leading-relaxed text-muted-foreground">
          {t("modelPricing.traceExplain.currentCatalogBasisNote")}
        </p>
      ) : (
        classified.pricingEffectiveFrom && (
          <p className="text-muted-foreground">
            {t("modelPricing.traceExplain.matchedRuleEffective", {
              source: t(
                `modelPricing.explain.sources.${classified.pricingSource ?? "manual"}`,
                {
                  defaultValue:
                    classified.pricingSource ?? t("modelPricing.kinds.manual"),
                }
              ),
              effectiveFrom: formatTimestampWithOffset(
                classified.pricingEffectiveFrom,
                locale
              ),
            })}
          </p>
        )
      )}
      {classified.pricingVersion && (
        <p className="font-mono break-all text-muted-foreground">
          {t("modelPricing.explain.version")}: {classified.pricingVersion}
        </p>
      )}
      {classified.catalogModel && (
        <p className="font-mono break-all text-muted-foreground">
          {t("modelPricing.rule.selectedCatalog")}:{" "}
          {classified.catalogProvider
            ? `${classified.catalogProvider} / ${classified.catalogModel}`
            : classified.catalogModel}
          {classified.catalogSnapshot ? ` (${classified.catalogSnapshot})` : ""}
        </p>
      )}
    </>
  )

  return (
    <section
      data-testid="span-pricing-explanation"
      aria-label={t("modelPricing.traceExplain.title")}
      className="min-w-0 space-y-2.5 rounded-lg border border-border/80 bg-muted/20 p-3 text-xs"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium text-foreground">
          {t("modelPricing.traceExplain.title")}
        </span>
        <Badge
          variant="outline"
          data-span-cost-kind={classified.kind}
          className="font-normal"
        >
          {t(`modelPricing.traceExplain.badges.${chargeBadgeKey}`)}
        </Badge>
      </div>

      <dl className="grid grid-cols-1 gap-x-3 gap-y-1.5 sm:grid-cols-[auto_minmax(0,1fr)]">
        <dt className="text-muted-foreground">{t("modelPricing.provider")}</dt>
        <dd className="min-w-0 font-mono break-all">
          {identity.provider ?? t("modelPricing.inventory.missingProvider")}
        </dd>
        <dt className="text-muted-foreground">{t("modelPricing.model")}</dt>
        <dd className="min-w-0 font-mono break-all">
          {identity.model ?? t("modelPricing.inventory.missingModel")}
        </dd>
        <dt className="text-muted-foreground">
          {t("modelPricing.traceExplain.callTime")}
        </dt>
        <dd className="min-w-0 font-mono break-all tabular-nums">
          {identity.observedAt
            ? formatTimestampWithOffset(identity.observedAt, locale)
            : t("traceLabels.unknown")}
        </dd>
      </dl>

      {/* Recorded / server-calculated charge section */}
      <div
        data-testid="span-recorded-charge"
        className="space-y-1.5 border-t border-border/70 pt-2.5"
      >
        <p className="font-medium text-foreground">
          {t("modelPricing.traceExplain.recordedSectionTitle")}
        </p>

        {classified.kind === "non_additive" && (
          <p className="leading-relaxed text-muted-foreground">
            {classified.ownershipReason === "outline_pricing_evidence_clipped"
              ? t("modelPricing.traceExplain.nonAdditiveClipped")
              : classified.ownershipReason ===
                  "window_boundary_ownership_unverified"
                ? t("modelPricing.cost.unverifiedBoundaryOwnership")
                : t("modelPricing.cost.overlap")}
          </p>
        )}

        {classified.kind === "reported" && (
          <div className="space-y-1">
            <p className="font-medium text-foreground tabular-nums">
              {t("modelPricing.traceExplain.reportedAmount", {
                amount:
                  totalDisplay ?? `${classified.currency} ${classified.total}`,
              })}
            </p>
            <p className="leading-relaxed text-muted-foreground">
              {classified.isExplicitZeroReported
                ? t("modelPricing.traceExplain.reportedZeroNote")
                : t("modelPricing.traceExplain.reportedNote")}
            </p>
          </div>
        )}

        {classified.kind === "subscription" && (
          <div className="space-y-1.5">
            <p className="leading-relaxed text-muted-foreground">
              {t("modelPricing.cost.subscriptionActualUnknown")}
            </p>
            {classified.pricingEffectiveFrom && (
              <p className="text-muted-foreground">
                {t("modelPricing.traceExplain.matchedRuleEffective", {
                  source: t("modelPricing.kinds.subscription"),
                  effectiveFrom: formatTimestampWithOffset(
                    classified.pricingEffectiveFrom,
                    locale
                  ),
                })}
              </p>
            )}
            {unattributedTotal && (
              <p className="text-muted-foreground">
                {t("modelPricing.traceExplain.unattributedReportedCost", {
                  amount: unattributedTotal,
                })}
              </p>
            )}
            <div
              data-testid="span-subscription-equivalent"
              className="space-y-1 rounded-md border border-border/70 bg-background/70 p-2"
            >
              <p className="font-medium text-foreground">
                {t("modelPricing.cost.equivalentLabel")}
              </p>
              {equivalentTotal ? (
                <p className="font-mono text-foreground tabular-nums">
                  {equivalentTotal}
                  {equivalent?.pricingSource && (
                    <span className="ml-1.5 font-sans text-muted-foreground">
                      (
                      {t(
                        `modelPricing.cost.popup.sources.${equivalent.pricingSource}`,
                        { defaultValue: equivalent.pricingSource }
                      )}
                      )
                    </span>
                  )}
                </p>
              ) : equivalentSubtotal ? (
                <p className="text-muted-foreground tabular-nums">
                  {t("modelPricing.traceExplain.partialEquivalentValue", {
                    amount: equivalentSubtotal,
                  })}
                </p>
              ) : (
                <p className="text-muted-foreground">
                  {equivalent?.reason
                    ? t(`modelPricing.reasons.${equivalent.reason}`, {
                        defaultValue: equivalent.reason,
                      })
                    : t("modelPricing.cost.listPriceEquivalentUnavailable")}
                </p>
              )}
            </div>
          </div>
        )}

        {classified.kind === "partial" && (
          <div className="space-y-1">
            <p className="font-medium text-foreground tabular-nums">
              {t("modelPricing.traceExplain.partialSubtotalAmount", {
                amount:
                  subtotalDisplay ??
                  `${classified.currency} ${classified.knownSubtotal}`,
              })}
            </p>
            <p className="leading-relaxed text-muted-foreground">
              {t("modelPricing.cost.popup.partialConclusion")}
            </p>
            {reasonLabel && (
              <p className="text-muted-foreground">
                {t("modelPricing.explain.reasonLabel")}: {reasonLabel}
              </p>
            )}
            {matchedRuleProvenance}
          </div>
        )}

        {classified.kind === "estimated" && (
          <div className="space-y-1">
            <p className="font-medium text-foreground tabular-nums">
              {t("modelPricing.traceExplain.estimatedAmount", {
                amount:
                  totalDisplay ?? `${classified.currency} ${classified.total}`,
              })}
            </p>
            {matchedRuleProvenance}
          </div>
        )}

        {classified.kind === "unknown" && (
          <div className="space-y-1">
            <p className="leading-relaxed text-muted-foreground">
              {reasonLabel
                ? `${t("modelPricing.explain.reasonLabel")}: ${reasonLabel}`
                : t("modelPricing.cost.popup.unknownConclusion")}
            </p>
            {matchedRuleProvenance}
          </div>
        )}
      </div>

      {/* Separate current-Space-configuration lookup action */}
      <div
        data-testid="span-current-config-lookup"
        className="flex flex-wrap items-center justify-between gap-2 border-t border-border/70 pt-2.5"
      >
        <p className="min-w-0 flex-1 leading-relaxed text-muted-foreground">
          {t("modelPricing.traceExplain.lookupHelper")}
        </p>
        <Button
          ref={triggerRef}
          type="button"
          variant="outline"
          size="sm"
          data-testid="span-explain-pricing-button"
          onClick={() => setExplainOpen(true)}
        >
          <Search className="size-3.5" />
          {t("modelPricing.traceExplain.openLookup")}
        </Button>
      </div>

      <PricingExplainDialog
        key={JSON.stringify([
          spaceId,
          span.span_id,
          initialProvider,
          initialModel,
          identity.observedAt,
          identity.billingMode,
        ])}
        open={explainOpen}
        onClose={() => setExplainOpen(false)}
        onReturnFocus={() => triggerRef.current?.focus()}
        spaceId={spaceId}
        initialProvider={initialProvider}
        initialModel={initialModel}
        initialAt={identity.observedAt}
        initialBillingMode={identity.billingMode ?? ""}
        responseModel={identity.responseModel}
        autoSubmit={canAutoLookup}
        headerNotice={traceHeaderNotice}
        title={t("modelPricing.traceExplain.dialogTitle")}
        description={t("modelPricing.traceExplain.dialogDescription")}
      />
    </section>
  )
}
