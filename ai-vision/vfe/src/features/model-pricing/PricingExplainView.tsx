import { useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { useQuery } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { Clock, Loader2, Search, X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Dialog, DialogDescription, DialogTitle } from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { explainModelPricing, type ExplainModelPricingParams } from "./api"
import { PricingLabel } from "./PricingLabel"
import { RateSummary } from "./PricingRuleForm"
import { TariffSummary } from "./PricingRuleImport"
import { versionStatusBadgeClass } from "./ruleGrouping"
import {
  formatHalfOpenInterval,
  formatTimestampWithOffset,
  preservePricingInstant,
  resolveLocalDateTimeInput,
  type PreservedPricingInstant,
} from "./timeFormat"
import type {
  ModelPricingExplain,
  PricingExplainInterval,
  PricingExplainRuleEntry,
  PricingExplainSavedVersion,
  PricingExplainStatus,
  PricingRates,
} from "./types"

type BillingModeOption = "" | "pay_as_you_go" | "subscription"

function hasAnyRate(rates?: Partial<PricingRates> | null): boolean {
  if (!rates) return false
  return Object.values(rates).some(
    (value) => value !== null && value !== undefined
  )
}

function resolutionStatusBadgeClass(status: PricingExplainStatus): string {
  switch (status) {
    case "matched":
      return "border-emerald-500/30 bg-emerald-500/15 text-emerald-800 dark:text-emerald-300"
    case "subscription":
      return "border-blue-500/30 bg-blue-500/15 text-blue-800 dark:text-blue-300"
    case "ambiguous":
      return "border-amber-500/30 bg-amber-500/15 text-amber-900 dark:text-amber-300"
    case "unknown":
    default:
      return "border-border bg-muted text-muted-foreground"
  }
}

function PricingSourceRates({
  rates,
  tariff,
  unitTokens,
  isSubscription,
  invalid,
  invalidReason,
  expandedTariff = true,
}: {
  rates?: Partial<PricingRates> | null
  tariff?: PricingExplainRuleEntry["tariff"] | null
  unitTokens?: number | null
  isSubscription?: boolean
  invalid?: boolean
  invalidReason?: string | null
  expandedTariff?: boolean
}) {
  const { t } = useTranslation()
  if (invalid) {
    return (
      <span className="text-xs text-destructive">
        {invalidReason
          ? t(`modelPricing.reasons.${invalidReason}`, {
              defaultValue: invalidReason,
            })
          : t("modelPricing.reasons.invalid_price_configuration")}
      </span>
    )
  }
  if (tariff) {
    return <TariffSummary tariff={tariff} expanded={expandedTariff} />
  }
  if (isSubscription) {
    return (
      <span className="text-xs text-muted-foreground">
        {t("modelPricing.rule.subscriptionNoRates")}
      </span>
    )
  }
  if (hasAnyRate(rates)) {
    return <RateSummary rates={rates!} unitTokens={unitTokens} preserveUsd />
  }
  return <span className="text-xs text-muted-foreground">—</span>
}

function ExplainRuleMeta({
  pricingSource,
  valuationBasis,
  effectiveFrom,
  version,
  catalogProvider,
  catalogModel,
  catalogSnapshot,
  locale,
}: {
  pricingSource: string | null
  valuationBasis: string | null
  effectiveFrom: string | null
  version: string | null
  catalogProvider: string | null
  catalogModel: string | null
  catalogSnapshot: string | null
  locale: string
}) {
  const { t } = useTranslation()
  return (
    <dl className="grid grid-cols-1 gap-x-4 gap-y-1.5 text-xs sm:grid-cols-[auto_minmax(0,1fr)]">
      {pricingSource && (
        <>
          <dt className="text-muted-foreground">
            {t("modelPricing.rules.kind")}
          </dt>
          <dd className="min-w-0 font-medium break-words">
            {t(`modelPricing.explain.sources.${pricingSource}`, {
              defaultValue: t(`modelPricing.kinds.${pricingSource}`, {
                defaultValue: pricingSource,
              }),
            })}
          </dd>
        </>
      )}
      {valuationBasis && (
        <>
          <dt className="text-muted-foreground">
            {t("modelPricing.explain.valuationBasisLabel")}
          </dt>
          <dd className="min-w-0 break-words">
            {t(`modelPricing.explain.valuationBases.${valuationBasis}`, {
              defaultValue: valuationBasis,
            })}
          </dd>
        </>
      )}
      <dt className="text-muted-foreground">
        {t("modelPricing.rule.effective")}
      </dt>
      <dd className="min-w-0 font-mono break-all">
        {effectiveFrom
          ? formatTimestampWithOffset(effectiveFrom, locale)
          : valuationBasis === "current_catalog"
            ? t("modelPricing.explain.noEffectiveDateCatalog")
            : "—"}
      </dd>
      {version && (
        <>
          <dt className="text-muted-foreground">
            {t("modelPricing.explain.version")}
          </dt>
          <dd className="min-w-0 font-mono break-all">{version}</dd>
        </>
      )}
      {catalogModel && (
        <>
          <dt className="text-muted-foreground">
            {t("modelPricing.rule.selectedCatalog")}
          </dt>
          <dd className="min-w-0 font-mono break-all">
            {catalogProvider
              ? `${catalogProvider} / ${catalogModel}`
              : catalogModel}
            {catalogSnapshot ? ` (${catalogSnapshot})` : ""}
          </dd>
        </>
      )}
    </dl>
  )
}

function ExplainResultBody({ data }: { data: ModelPricingExplain }) {
  const { t, i18n } = useTranslation()
  const locale = i18n.resolvedLanguage || i18n.language
  const { resolution, savedVersions, intervals } = data
  const reasonText = resolution.reason
    ? t(`modelPricing.reasons.${resolution.reason}`, {
        defaultValue: resolution.reason.startsWith("unsupported_")
          ? t("modelPricing.reasons.unsupported_pricing")
          : resolution.reason,
      })
    : null
  const explanationText = t(
    `modelPricing.explain.codes.${resolution.explanationCode}`,
    {
      defaultValue: resolution.why.summary,
    }
  )
  const describeKind = (kind: string) =>
    t(`modelPricing.explain.sources.${kind}`, {
      defaultValue: t(`modelPricing.kinds.${kind}`, { defaultValue: kind }),
    })

  const describeOverride = (version: PricingExplainSavedVersion) => {
    if (!version.overrideReason) return null
    const reasonLabel = t(
      `modelPricing.explain.overrideReasons.${version.overrideReason}`,
      { defaultValue: version.overrideReason }
    )
    if (!version.overriddenBy) return reasonLabel
    const winner = describeKind(version.overriddenBy.kind)
    if (version.overriddenBy.effectiveFrom) {
      return t("modelPricing.explain.overriddenByDated", {
        winner,
        effectiveFrom: formatTimestampWithOffset(
          version.overriddenBy.effectiveFrom,
          locale
        ),
        reason: reasonLabel,
      })
    }
    return t("modelPricing.explain.overriddenByUndated", {
      winner,
      reason: reasonLabel,
    })
  }

  const describeTransition = (interval: PricingExplainInterval) => {
    const key = interval.transitionReason ?? interval.explanationCode
    return t(`modelPricing.explain.intervalTransitions.${key}`, {
      defaultValue: t(`modelPricing.explain.overrideReasons.${key}`, {
        defaultValue: t(`modelPricing.explain.codes.${key}`, {
          defaultValue: key,
        }),
      }),
    })
  }

  return (
    <div data-pricing-explain-result className="space-y-5">
      {/* Valuation context & selected instant */}
      <div className="space-y-2 rounded-lg border bg-muted/20 p-3.5 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Badge variant="outline" className="font-normal">
              {t("modelPricing.explain.currentConfigBadge")}
            </Badge>
            <span className="font-mono break-all text-foreground">
              {data.requestedProvider} / {data.requestedModel}
            </span>
          </div>
          <span
            data-pricing-explain-at
            className="font-mono text-muted-foreground tabular-nums"
          >
            {formatTimestampWithOffset(data.at, locale)}
          </span>
        </div>
        <p className="leading-relaxed text-muted-foreground">
          {t("modelPricing.explain.currentConfigNote")}
        </p>
        {data.billingMode && (
          <p className="text-muted-foreground">
            {t("modelPricing.explain.billingModeApplied", {
              mode: t(`modelPricing.explain.billingModes.${data.billingMode}`),
            })}
          </p>
        )}
      </div>

      {/* Section 1: Resolution at selected timestamp */}
      <section
        data-pricing-explain-resolution
        aria-label={t("modelPricing.explain.resolutionTitle")}
        className="space-y-3 rounded-lg border p-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="text-sm font-medium">
            {t("modelPricing.explain.resolutionTitle")}
          </h4>
          <Badge
            variant="outline"
            data-pricing-resolution-status={resolution.status}
            className={resolutionStatusBadgeClass(resolution.status)}
          >
            {t(`modelPricing.explain.statuses.${resolution.status}`)}
          </Badge>
        </div>

        <p className="text-sm leading-relaxed text-foreground">
          {explanationText}
        </p>

        {reasonText && (
          <p
            data-pricing-resolution-reason={resolution.reason ?? undefined}
            className="text-xs leading-relaxed text-muted-foreground"
          >
            {t("modelPricing.explain.reasonLabel")}: {reasonText}
            {resolution.reason &&
              resolution.reason.startsWith("unsupported_") && (
                <span className="ml-1 font-mono break-all">
                  ({resolution.reason})
                </span>
              )}
          </p>
        )}

        {resolution.why.bypassedUnsupportedCatalog && (
          <p className="text-xs leading-relaxed text-muted-foreground">
            {t("modelPricing.explain.bypassedUnsupportedCatalogNote")}
          </p>
        )}

        {(resolution.status === "matched" ||
          resolution.status === "subscription" ||
          resolution.matchedRule) && (
          <div className="space-y-3 border-t pt-3">
            <ExplainRuleMeta
              pricingSource={
                resolution.matchedRule?.kind ?? resolution.pricingSource
              }
              valuationBasis={resolution.valuationBasis}
              effectiveFrom={resolution.effectiveFrom}
              version={resolution.version}
              catalogProvider={resolution.catalogProvider}
              catalogModel={resolution.catalogModel}
              catalogSnapshot={resolution.catalogSnapshot}
              locale={locale}
            />
            {resolution.status !== "subscription" && (
              <div className="rounded-md bg-muted/30 p-3">
                <PricingSourceRates
                  rates={resolution.rates}
                  tariff={resolution.tariff}
                  unitTokens={
                    resolution.unitTokens ?? resolution.matchedRule?.unitTokens
                  }
                  invalid={resolution.matchedRule?.invalid}
                  invalidReason={resolution.matchedRule?.invalidReason}
                  expandedTariff
                />
              </div>
            )}
          </div>
        )}

        {resolution.status === "subscription" &&
          resolution.listPriceEquivalent && (
            <div
              data-pricing-explain-equivalent
              className="space-y-2 rounded-md border bg-muted/20 p-3 text-xs"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="font-medium text-foreground">
                  {t("modelPricing.explain.subscriptionEquivalentTitle")}
                </h5>
                {resolution.listPriceEquivalent.pricingSource && (
                  <Badge variant="outline" className="font-normal">
                    {t(
                      `modelPricing.cost.popup.sources.${resolution.listPriceEquivalent.pricingSource}`,
                      {
                        defaultValue:
                          resolution.listPriceEquivalent.pricingSource,
                      }
                    )}
                  </Badge>
                )}
              </div>
              {resolution.listPriceEquivalent.available ? (
                <>
                  <p className="text-muted-foreground">
                    {t("modelPricing.explain.subscriptionEquivalentNote")}
                  </p>
                  {hasAnyRate(resolution.listPriceEquivalent.rates) && (
                    <RateSummary
                      rates={resolution.listPriceEquivalent.rates}
                      unitTokens={resolution.listPriceEquivalent.unitTokens}
                      preserveUsd
                    />
                  )}
                  {resolution.listPriceEquivalent.omittedConditions && (
                    <p className="text-muted-foreground">
                      {t("modelPricing.explain.omittedConditionsNote", {
                        conditions:
                          resolution.listPriceEquivalent.omittedConditions,
                      })}
                    </p>
                  )}
                </>
              ) : (
                <p className="text-muted-foreground">
                  {resolution.listPriceEquivalent.reason
                    ? t(
                        `modelPricing.reasons.${resolution.listPriceEquivalent.reason}`,
                        {
                          defaultValue: resolution.listPriceEquivalent.reason,
                        }
                      )
                    : t("modelPricing.cost.listPriceEquivalentUnavailable")}
                </p>
              )}
            </div>
          )}

        {resolution.status === "ambiguous" &&
          resolution.competingRules.length > 0 && (
            <div
              data-pricing-explain-competing
              className="space-y-2 border-t pt-3 text-xs"
            >
              <h5 className="font-medium text-foreground">
                {t("modelPricing.explain.competingRulesTitle", {
                  count: resolution.competingRules.length,
                })}
              </h5>
              <ul className="space-y-2">
                {resolution.competingRules.map((rule) => (
                  <li
                    key={rule.id}
                    className="space-y-2 rounded-md border border-amber-500/30 bg-amber-500/5 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium">
                        {describeKind(rule.kind)}
                      </span>
                      <span className="font-mono text-muted-foreground">
                        {rule.effectiveFrom
                          ? formatTimestampWithOffset(
                              rule.effectiveFrom,
                              locale
                            )
                          : "—"}
                      </span>
                    </div>
                    <PricingSourceRates
                      rates={rule.rates}
                      tariff={rule.tariff}
                      unitTokens={rule.unitTokens}
                      isSubscription={rule.kind === "subscription"}
                      invalid={rule.invalid}
                      invalidReason={rule.invalidReason}
                    />
                  </li>
                ))}
              </ul>
            </div>
          )}
      </section>

      {/* Section 2: Resolved half-open intervals [start, end) */}
      <section
        data-pricing-explain-intervals
        aria-label={t("modelPricing.explain.intervalsTitle")}
        className="space-y-3"
      >
        <div className="space-y-1">
          <h4 className="text-sm font-medium">
            {t("modelPricing.explain.intervalsTitle")}
          </h4>
          <p className="text-xs text-muted-foreground">
            {t("modelPricing.explain.intervalsHint")}
          </p>
        </div>
        {intervals.length === 0 ? (
          <p className="rounded-lg border border-dashed p-3 text-xs text-muted-foreground">
            {t("modelPricing.explain.intervalsEmpty")}
          </p>
        ) : (
          <ol className="space-y-2">
            {intervals.map((interval, index) => (
              <li
                key={`${interval.start ?? "start"}-${interval.end ?? "end"}-${index}`}
                data-pricing-interval
                data-selected-interval={
                  interval.containsSelectedAt ? "true" : undefined
                }
                className={`space-y-2 rounded-lg border p-3 text-xs ${
                  interval.containsSelectedAt
                    ? "border-foreground/50 bg-muted/30"
                    : "border-border bg-background"
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="min-w-0 space-y-1">
                    <p className="font-mono text-xs break-all text-foreground tabular-nums">
                      {formatHalfOpenInterval(
                        interval.start,
                        interval.end,
                        locale,
                        {
                          openStart: t("modelPricing.explain.openStart"),
                          openEnd: t("modelPricing.explain.openEnd"),
                        }
                      )}
                    </p>
                    <p className="text-muted-foreground">
                      {describeTransition(interval)}
                    </p>
                  </div>
                  <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                    {interval.containsSelectedAt && (
                      <Badge variant="default" className="text-[11px]">
                        {t("modelPricing.explain.selectedTimeBadge")}
                      </Badge>
                    )}
                    <Badge
                      variant="outline"
                      className={resolutionStatusBadgeClass(interval.status)}
                    >
                      {t(`modelPricing.explain.statuses.${interval.status}`)}
                    </Badge>
                  </div>
                </div>
                {(interval.matchedRule?.kind ?? interval.pricingSource) && (
                  <p className="text-muted-foreground">
                    {t("modelPricing.rules.kind")}:{" "}
                    <span className="font-medium text-foreground">
                      {describeKind(
                        interval.matchedRule?.kind ?? interval.pricingSource!
                      )}
                    </span>
                    {interval.valuationBasis && (
                      <span>
                        {" · "}
                        {t(
                          `modelPricing.explain.valuationBases.${interval.valuationBasis}`,
                          { defaultValue: interval.valuationBasis }
                        )}
                      </span>
                    )}
                  </p>
                )}
                {interval.status === "matched" && (
                  <PricingSourceRates
                    rates={interval.rates}
                    tariff={interval.tariff}
                    unitTokens={
                      interval.unitTokens ?? interval.matchedRule?.unitTokens
                    }
                    invalid={interval.matchedRule?.invalid}
                    invalidReason={interval.matchedRule?.invalidReason}
                    expandedTariff
                  />
                )}
                {interval.status === "unknown" &&
                  interval.reason &&
                  !(
                    interval.reason === "price_not_effective" &&
                    (interval.transitionReason === "no_rule_effective_yet" ||
                      interval.explanationCode === "no_rule_effective_yet")
                  ) &&
                  !(
                    interval.reason === "price_not_configured" &&
                    (interval.transitionReason === "no_price_configured" ||
                      interval.explanationCode === "no_price_configured")
                  ) && (
                    <p className="text-muted-foreground">
                      {t(`modelPricing.reasons.${interval.reason}`, {
                        defaultValue: interval.reason.startsWith("unsupported_")
                          ? t("modelPricing.reasons.unsupported_pricing")
                          : interval.reason,
                      })}
                    </p>
                  )}
                {interval.status === "ambiguous" &&
                  interval.competingRules.length > 0 && (
                    <p className="text-muted-foreground">
                      {t("modelPricing.explain.competingRulesTitle", {
                        count: interval.competingRules.length,
                      })}
                    </p>
                  )}
              </li>
            ))}
          </ol>
        )}
      </section>

      {/* Section 3: Saved versions & fallback entries */}
      <section
        data-pricing-explain-versions
        aria-label={t("modelPricing.explain.savedVersionsTitle")}
        className="space-y-3"
      >
        <div className="space-y-1">
          <h4 className="text-sm font-medium">
            {t("modelPricing.explain.savedVersionsTitle")}
          </h4>
          <p className="text-xs text-muted-foreground">
            {t("modelPricing.explain.savedVersionsHint")}
          </p>
        </div>
        {savedVersions.length === 0 ? (
          <p className="rounded-lg border border-dashed p-3 text-xs text-muted-foreground">
            {t("modelPricing.explain.savedVersionsEmpty")}
          </p>
        ) : (
          <ul className="space-y-2">
            {savedVersions.map((version) => {
              const overrideText = describeOverride(version)
              return (
                <li
                  key={version.id}
                  data-pricing-saved-version
                  data-version-status={version.status}
                  className={`space-y-2 rounded-lg border p-3 text-xs ${
                    version.isSelected
                      ? "border-foreground/50 bg-muted/30"
                      : "border-border bg-background"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex min-w-0 flex-wrap items-center gap-2">
                      <Badge
                        variant="outline"
                        className={versionStatusBadgeClass(version.status)}
                      >
                        {t(
                          `modelPricing.explain.versionStatuses.${version.status}`
                        )}
                      </Badge>
                      <span className="font-medium break-words text-foreground">
                        {describeKind(version.kind)}
                      </span>
                      <span className="text-muted-foreground">
                        {t(`modelPricing.explain.origins.${version.origin}`, {
                          defaultValue: version.origin,
                        })}
                      </span>
                    </div>
                    <span className="font-mono text-muted-foreground tabular-nums">
                      {version.effectiveFrom
                        ? formatTimestampWithOffset(
                            version.effectiveFrom,
                            locale
                          )
                        : version.valuationBasis === "current_catalog"
                          ? t("modelPricing.explain.noEffectiveDateCatalog")
                          : "—"}
                    </span>
                  </div>
                  <PricingSourceRates
                    rates={version.rates}
                    tariff={version.tariff}
                    unitTokens={version.unitTokens}
                    isSubscription={version.kind === "subscription"}
                    invalid={version.invalid}
                    invalidReason={version.invalidReason}
                    expandedTariff
                  />
                  {version.catalogModel && (
                    <p className="break-all text-muted-foreground">
                      {t("modelPricing.rule.selectedCatalog")}:{" "}
                      <span className="font-mono">
                        {version.catalogProvider
                          ? `${version.catalogProvider} / ${version.catalogModel}`
                          : version.catalogModel}
                      </span>
                    </p>
                  )}
                  {overrideText && (
                    <p
                      data-pricing-override-reason
                      className="rounded-md bg-muted/40 px-2.5 py-1.5 text-muted-foreground"
                    >
                      {overrideText}
                    </p>
                  )}
                  {version.unsupportedReason && (
                    <p className="break-all text-muted-foreground">
                      {t("modelPricing.reasons.unsupported_pricing")}:{" "}
                      <span className="font-mono">
                        {version.unsupportedReason}
                      </span>
                    </p>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </section>
    </div>
  )
}

export interface PricingExplainPanelProps {
  spaceId: string
  initialProvider?: string
  initialModel?: string
  initialAt?: string | null
  initialBillingMode?: BillingModeOption
  responseModel?: string | null
  autoSubmit?: boolean
  lockIdentity?: boolean
  embedded?: boolean
  scrollIntoViewOnMount?: boolean
  headerNotice?: ReactNode
  onClose?: () => void
}

export function PricingExplainPanel({
  spaceId,
  initialProvider = "",
  initialModel = "",
  initialAt = null,
  initialBillingMode = "",
  responseModel = null,
  autoSubmit = false,
  lockIdentity = false,
  embedded = false,
  scrollIntoViewOnMount = false,
  headerNotice,
  onClose,
}: PricingExplainPanelProps) {
  const { t } = useTranslation()
  const panelRef = useRef<HTMLDivElement>(null)
  const [provider, setProvider] = useState(initialProvider)
  const [model, setModel] = useState(initialModel)
  const [preservedInstant, setPreservedInstant] =
    useState<PreservedPricingInstant | null>(() =>
      preservePricingInstant(initialAt ?? new Date())
    )
  const [atInput, setAtInput] = useState(() => preservedInstant?.input ?? "")
  const [billingMode, setBillingMode] =
    useState<BillingModeOption>(initialBillingMode)

  const [submitted, setSubmitted] = useState<ExplainModelPricingParams | null>(
    () => {
      if (!autoSubmit || !initialProvider.trim() || !initialModel.trim()) {
        return null
      }
      return {
        provider: initialProvider.trim(),
        model: initialModel.trim(),
        ...(preservedInstant ? { at: preservedInstant.iso } : {}),
        ...(initialBillingMode ? { billingMode: initialBillingMode } : {}),
        ...(responseModel && responseModel !== initialModel.trim()
          ? { responseModel }
          : {}),
      }
    }
  )

  useEffect(() => {
    if (scrollIntoViewOnMount) {
      panelRef.current?.scrollIntoView?.({
        behavior: "smooth",
        block: "nearest",
      })
    }
  }, [scrollIntoViewOnMount])

  const parsedInputAt = useMemo(
    () =>
      preservedInstant === null && atInput.trim()
        ? resolveLocalDateTimeInput(atInput)
        : null,
    [preservedInstant, atInput]
  )
  const activeAt = preservedInstant ?? parsedInputAt
  const invalidAt =
    preservedInstant === null &&
    atInput.trim().length > 0 &&
    parsedInputAt === null
  const canSubmit = Boolean(
    provider.trim() && model.trim() && !invalidAt && Boolean(activeAt)
  )

  const explainQuery = useQuery({
    queryKey: ["model-pricing-explain", spaceId, submitted],
    queryFn: ({ signal }) => explainModelPricing(spaceId, submitted!, signal),
    enabled: Boolean(spaceId && submitted),
    retry: false,
  })

  const runLookup = () => {
    if (!canSubmit || !activeAt) return
    const trimmedProvider = provider.trim()
    const trimmedModel = model.trim()
    const matchesInitialIdentity =
      trimmedProvider === initialProvider.trim() &&
      trimmedModel === initialModel.trim()
    const scopedResponseModel =
      matchesInitialIdentity && responseModel && responseModel !== trimmedModel
        ? responseModel
        : undefined
    setSubmitted({
      provider: trimmedProvider,
      model: trimmedModel,
      at: activeAt.iso,
      ...(billingMode ? { billingMode } : {}),
      ...(scopedResponseModel ? { responseModel: scopedResponseModel } : {}),
    })
  }

  return (
    <div
      ref={panelRef}
      data-testid="pricing-explain-panel"
      className={
        embedded
          ? "min-w-0 space-y-4"
          : "min-w-0 space-y-4 rounded-xl border bg-background p-4"
      }
    >
      {!embedded && (
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1 space-y-1">
            <h3 className="text-sm font-semibold">
              {t("modelPricing.explain.title")}
            </h3>
            <p className="text-xs leading-relaxed text-muted-foreground">
              {t("modelPricing.explain.description")}
            </p>
          </div>
          {onClose && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="shrink-0"
              aria-label={t("common.close")}
              onClick={onClose}
            >
              <X className="size-4" />
            </Button>
          )}
        </div>
      )}

      {headerNotice}

      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault()
          runLookup()
        }}
      >
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="min-w-0 space-y-1.5">
            <PricingLabel htmlFor="pricing-explain-provider">
              {t("modelPricing.provider")}
            </PricingLabel>
            <Input
              id="pricing-explain-provider"
              value={provider}
              readOnly={lockIdentity}
              onChange={(event) => setProvider(event.target.value)}
              placeholder={t("modelPricing.rule.providerPlaceholder")}
            />
          </div>
          <div className="min-w-0 space-y-1.5">
            <PricingLabel htmlFor="pricing-explain-model">
              {t("modelPricing.model")}
            </PricingLabel>
            <Input
              id="pricing-explain-model"
              value={model}
              readOnly={lockIdentity}
              onChange={(event) => setModel(event.target.value)}
              placeholder={t("modelPricing.rule.modelPlaceholder")}
            />
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,12rem)]">
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <PricingLabel htmlFor="pricing-explain-at">
                {t("modelPricing.explain.atLabel")}
              </PricingLabel>
              {activeAt && (
                <Badge
                  variant="secondary"
                  data-pricing-explain-offset
                  className="font-mono text-[11px] font-normal"
                >
                  {activeAt.offset}
                </Badge>
              )}
            </div>
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
              <Input
                id="pricing-explain-at"
                type="datetime-local"
                step="1"
                value={atInput}
                onChange={(event) => {
                  setPreservedInstant(null)
                  setAtInput(event.target.value)
                }}
                className="w-full min-w-0 sm:flex-1"
              />
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="self-start sm:self-auto"
                onClick={() => {
                  const next = preservePricingInstant(new Date())
                  setPreservedInstant(next)
                  setAtInput(next?.input ?? "")
                }}
              >
                <Clock className="size-3.5" />
                {t("modelPricing.explain.now")}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">
              {t("modelPricing.explain.atHint", {
                offset: activeAt?.offset ?? "UTC",
              })}
            </p>
            {invalidAt && (
              <p role="alert" className="text-xs text-destructive">
                {t("modelPricing.explain.invalidTime")}
              </p>
            )}
          </div>

          <div className="min-w-0 space-y-1.5">
            <PricingLabel htmlFor="pricing-explain-billing-mode">
              {t("modelPricing.explain.billingModeLabel")}
            </PricingLabel>
            <select
              id="pricing-explain-billing-mode"
              value={billingMode}
              onChange={(event) =>
                setBillingMode(event.target.value as BillingModeOption)
              }
              className="h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
            >
              <option value="">
                {t("modelPricing.explain.billingModes.default")}
              </option>
              <option value="pay_as_you_go">
                {t("modelPricing.explain.billingModes.pay_as_you_go")}
              </option>
              <option value="subscription">
                {t("modelPricing.explain.billingModes.subscription")}
              </option>
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2">
          <Button
            type="submit"
            size="sm"
            disabled={!canSubmit || explainQuery.isFetching}
          >
            {explainQuery.isFetching ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <Search className="size-3.5" />
            )}
            {t("modelPricing.explain.submit")}
          </Button>
        </div>
      </form>

      <div aria-live="polite">
        {explainQuery.isLoading ? (
          <p
            role="status"
            className="flex items-center gap-2 py-4 text-sm text-muted-foreground"
          >
            <Loader2 className="size-4 animate-spin" />
            {t("common.loading")}
          </p>
        ) : explainQuery.isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/20 bg-destructive/5 p-3 text-xs"
          >
            <p>{t("modelPricing.explain.error")}</p>
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => void explainQuery.refetch()}
            >
              {t("common.retry")}
            </Button>
          </div>
        ) : explainQuery.data ? (
          <ExplainResultBody data={explainQuery.data} />
        ) : null}
      </div>
    </div>
  )
}

export function PricingExplainDialog({
  open,
  onClose,
  onReturnFocus,
  title,
  description,
  ...panelProps
}: PricingExplainPanelProps & {
  open: boolean
  onClose: () => void
  onReturnFocus?: () => void
  title?: string
  description?: string
}) {
  const { t } = useTranslation()
  if (!open) return null
  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose()
      }}
    >
      <DialogContent
        size="detail"
        className="min-w-0 overflow-y-auto"
        onCloseAutoFocus={
          onReturnFocus
            ? (event) => {
                event.preventDefault()
                onReturnFocus()
              }
            : undefined
        }
      >
        <div className="pr-6">
          <DialogTitle>{title ?? t("modelPricing.explain.title")}</DialogTitle>
          <DialogDescription className="mt-1">
            {description ?? t("modelPricing.explain.dialogDescription")}
          </DialogDescription>
        </div>
        <PricingExplainPanel {...panelProps} embedded />
      </DialogContent>
    </Dialog>
  )
}
