import { useEffect, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import {
  AlertTriangle,
  Info,
  Loader2,
  RefreshCw,
  ShieldAlert,
} from "lucide-react"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogDescription, DialogTitle } from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { Input } from "@/components/ui/input"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
import { ApiBusinessError } from "@/lib/api"
import { classifyCapacityError } from "@/lib/queryCapacityError"
import {
  deletePricingRule,
  getPricingRuleDeletePreview,
  isPricingAgentNotFound,
  isPricingPreviewStale,
  isPricingRuleNotFound,
} from "./api"
import { CostSummary } from "./CostSummary"
import {
  buildDeletePreviewPresetWindow,
  DELETE_PREVIEW_MAX_DAYS,
  DELETE_PREVIEW_PRESETS,
  formatMonetarySubtotal,
  formatSignedMonetaryDelta,
  resolveInitialDeletePreviewWindow,
  validateDeletePreviewLocalRange,
  windowToLocalDateTimeInputs,
  type DeletePreviewPreset,
  type DeletePreviewWindow,
} from "./deletePreview"
import { usePricingCurrency } from "./PricingCurrency"
import { PricingLabel } from "./PricingLabel"
import { RateSummary } from "./PricingRuleForm"
import { TariffSummary } from "./PricingRuleImport"
import { pricingFailureReasons } from "./presentation"
import {
  invalidateModelPricingQueries,
  PRICING_DELETE_PREVIEW_QUERY,
} from "./pricingQueryInvalidation"
import { formatTimestampWithOffset } from "./timeFormat"
import type {
  PricingRule,
  PricingRuleDeletePreview,
  PricingRuleDeletePreviewPaired,
  PricingRuleDeletePreviewUnsupportedSource,
} from "./types"

function errorStatusCode(error: unknown): number | undefined {
  if (error instanceof ApiBusinessError) return error.statusCode
  if (
    error instanceof Error &&
    "statusCode" in error &&
    typeof (error as { statusCode?: unknown }).statusCode === "number"
  ) {
    return (error as { statusCode: number }).statusCode
  }
  return undefined
}

function errorBusinessCode(error: unknown): number | undefined {
  if (error instanceof ApiBusinessError) {
    const numeric = Number(error.code)
    return Number.isFinite(numeric) ? numeric : undefined
  }
  return undefined
}

function ownershipReasonText(
  reason: string | null | undefined,
  t: (key: string, options?: Record<string, unknown>) => string
): string {
  if (reason === "window_boundary_ownership_unverified") {
    return t("modelPricing.cost.unverifiedBoundaryOwnership")
  }
  if (reason === "outline_pricing_evidence_clipped") {
    return t("modelPricing.traceExplain.nonAdditiveClipped")
  }
  return t("modelPricing.cost.overlap")
}

function fallbackTargetSourceLabel(
  source: string,
  t: (key: string, options?: Record<string, unknown>) => string
): string {
  if (source === "reported") {
    return t("modelPricing.cost.popup.sources.reported")
  }
  return t(`modelPricing.explain.sources.${source}`, {
    defaultValue: t(`modelPricing.kinds.${source}`, {
      defaultValue: t(`modelPricing.cost.popup.sources.${source}`, {
        defaultValue: source,
      }),
    }),
  })
}

function UnsupportedSourcesList({
  sources,
}: {
  sources: PricingRuleDeletePreviewUnsupportedSource[]
}) {
  const { t, i18n } = useTranslation()
  const locale = i18n.resolvedLanguage || i18n.language
  if (sources.length === 0) return null
  return (
    <div className="space-y-1">
      <p className="font-medium">
        {t("modelPricing.deletePreview.unsupportedSourcesTitle")}
      </p>
      <ul className="list-disc space-y-1 pl-4">
        {sources.map((entry, idx) => {
          const names = entry.agents.map((agent) => agent.name).filter(Boolean)
          return (
            <li
              key={`${entry.sourceSystem}-${idx}`}
              className="[overflow-wrap:anywhere] break-words"
            >
              {names.length > 0
                ? t("modelPricing.deletePreview.unsupportedSourceItem", {
                    source: entry.sourceSystem,
                    count: entry.agentCount.toLocaleString(locale),
                    agents: names.join(", "),
                  })
                : entry.spaceBinding
                  ? t(
                      "modelPricing.deletePreview.unsupportedSourceSpaceBinding",
                      { source: entry.sourceSystem }
                    )
                  : t("modelPricing.deletePreview.unsupportedSourceCountOnly", {
                      source: entry.sourceSystem,
                      count: entry.agentCount.toLocaleString(locale),
                    })}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function PairedDeltaSummary({
  paired,
  locale,
}: {
  paired: PricingRuleDeletePreviewPaired
  locale: string
}) {
  const { t } = useTranslation()
  const pricingCurrency = usePricingCurrency()
  const deltaDisplay = formatSignedMonetaryDelta(
    paired.delta,
    paired.currency,
    pricingCurrency.currency,
    locale,
    pricingCurrency.exchangeRates?.rates
  )
  const beforeSubtotal = formatMonetarySubtotal(
    paired.beforeSubtotal,
    paired.currency,
    pricingCurrency.currency,
    locale,
    pricingCurrency.exchangeRates?.rates
  )
  const afterSubtotal = formatMonetarySubtotal(
    paired.afterSubtotal,
    paired.currency,
    pricingCurrency.currency,
    locale,
    pricingCurrency.exchangeRates?.rates
  )
  const hasUnpaired =
    paired.unpairedBeforeOnlyCalls > 0 ||
    paired.unpairedAfterOnlyCalls > 0 ||
    paired.unpairedBothCalls > 0

  return (
    <div
      data-delete-preview-paired
      className="space-y-2.5 rounded-xl border bg-muted/20 p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-sm font-medium">
          {t("modelPricing.deletePreview.pairedTitle")}
        </h3>
        <span className="text-xs text-muted-foreground tabular-nums">
          {t("modelPricing.deletePreview.pairedCoverage", {
            paired: paired.pairedCalls.toLocaleString(locale),
            total: paired.billableCalls.toLocaleString(locale),
          })}
        </span>
      </div>

      {deltaDisplay.formatted !== null ? (
        <div className="space-y-1">
          <p
            data-delete-preview-paired-delta
            className="text-2xl font-semibold tracking-tight break-all tabular-nums"
          >
            {deltaDisplay.formatted}
          </p>
          {beforeSubtotal.formatted && afterSubtotal.formatted && (
            <p className="text-xs text-muted-foreground tabular-nums">
              {t("modelPricing.deletePreview.pairedBeforeAfter", {
                before: beforeSubtotal.formatted,
                after: afterSubtotal.formatted,
              })}
            </p>
          )}
        </div>
      ) : (
        <div className="space-y-1">
          <p
            data-delete-preview-paired-delta
            className="text-xl font-semibold tracking-tight text-muted-foreground"
          >
            {t("traceLabels.unknown")}
          </p>
          <p className="text-xs text-muted-foreground">
            {!paired.additive
              ? ownershipReasonText(paired.ownershipReason, t)
              : paired.pairedCalls === 0
                ? t("modelPricing.deletePreview.pairedZeroCallsReason")
                : t("modelPricing.deletePreview.pairedUnavailableReason")}
          </p>
        </div>
      )}

      <p className="text-xs text-muted-foreground">
        {t("modelPricing.deletePreview.pairedScopeNote")}
      </p>

      {hasUnpaired && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 border-t pt-2 text-xs text-muted-foreground tabular-nums">
          {paired.unpairedBeforeOnlyCalls > 0 && (
            <span className="text-amber-800 dark:text-amber-300">
              {t("modelPricing.deletePreview.unpairedBeforeOnly", {
                count: paired.unpairedBeforeOnlyCalls.toLocaleString(locale),
              })}
            </span>
          )}
          {paired.unpairedAfterOnlyCalls > 0 && (
            <span>
              {t("modelPricing.deletePreview.unpairedAfterOnly", {
                count: paired.unpairedAfterOnlyCalls.toLocaleString(locale),
              })}
            </span>
          )}
          {paired.unpairedBothCalls > 0 && (
            <span>
              {t("modelPricing.deletePreview.unpairedBoth", {
                count: paired.unpairedBothCalls.toLocaleString(locale),
              })}
            </span>
          )}
        </div>
      )}
    </div>
  )
}

export function PricingRuleDeleteDialog({
  spaceId,
  rule,
  initialWindow,
  onClose,
  onDeleted,
  onReturnFocus,
}: {
  spaceId: string
  rule: PricingRule
  initialWindow: DeletePreviewWindow
  onClose: () => void
  onDeleted: () => Promise<void>
  onReturnFocus?: () => void
}) {
  const { t, i18n } = useTranslation()
  const locale = i18n.resolvedLanguage || i18n.language
  const client = useQueryClient()
  const pricingCurrency = usePricingCurrency()

  const [initialResolved] = useState(() =>
    resolveInitialDeletePreviewWindow(initialWindow)
  )
  const [activeWindow, setActiveWindow] = useState<DeletePreviewWindow>(() => ({
    from: initialResolved.from,
    to: initialResolved.to,
  }))
  const [activePreset, setActivePreset] = useState<DeletePreviewPreset | null>(
    () => initialResolved.preset
  )
  const [wasClamped, setWasClamped] = useState(() => initialResolved.wasClamped)
  const [inputs, setInputs] = useState(() =>
    windowToLocalDateTimeInputs({
      from: initialResolved.from,
      to: initialResolved.to,
    })
  )
  const [rangeError, setRangeError] = useState<
    "invalid" | "order" | "tooLong" | null
  >(null)
  const [selectedAgentUuid, setSelectedAgentUuid] = useState<string>("")
  const [selectedAgentFallbackLabel, setSelectedAgentFallbackLabel] =
    useState<string>("")
  const [refreshNonce, setRefreshNonce] = useState(0)
  const [stalePreviewKey, setStalePreviewKey] = useState<string | null>(null)
  const [rejectedTokens, setRejectedTokens] = useState<ReadonlySet<string>>(
    () => new Set()
  )
  const [deleteNotFound, setDeleteNotFound] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)

  const currentQuerySignature = JSON.stringify([
    activeWindow.from,
    activeWindow.to,
    selectedAgentUuid || null,
    refreshNonce,
  ])

  const previewQuery = useQuery<PricingRuleDeletePreview>({
    queryKey: [
      PRICING_DELETE_PREVIEW_QUERY,
      spaceId,
      rule.uuid,
      activeWindow.from,
      activeWindow.to,
      selectedAgentUuid || null,
      refreshNonce,
    ],
    queryFn: ({ signal }) =>
      getPricingRuleDeletePreview(
        spaceId,
        rule.uuid,
        {
          from: activeWindow.from,
          to: activeWindow.to,
          ...(selectedAgentUuid ? { agent_uuid: selectedAgentUuid } : {}),
        },
        signal
      ),
    retry: false,
    staleTime: 0,
    gcTime: 0,
    refetchOnWindowFocus: false,
  })

  const previewNotFound =
    previewQuery.isError && isPricingRuleNotFound(previewQuery.error)
  const ruleNotFound = deleteNotFound || previewNotFound

  useEffect(() => {
    if (previewNotFound) {
      void invalidateModelPricingQueries(client, spaceId)
    }
  }, [client, previewNotFound, spaceId])

  const deleteMutation = useMutation({
    mutationFn: ({
      previewToken,
    }: {
      previewToken: string
      signature: string
    }) => deletePricingRule(spaceId, rule.uuid, previewToken),
    onSuccess: async () => {
      await onDeleted()
    },
    onError: (error, variables) => {
      if (isPricingPreviewStale(error)) {
        setDeleteError(null)
        setStalePreviewKey(variables.signature)
        setRejectedTokens((current) => {
          const next = new Set(current)
          next.add(variables.previewToken)
          return next
        })
        void client.invalidateQueries({ queryKey: ["model-pricing", spaceId] })
        return
      }
      if (isPricingRuleNotFound(error)) {
        setDeleteError(null)
        setDeleteNotFound(true)
        void invalidateModelPricingQueries(client, spaceId)
        return
      }
      setDeleteError(t("modelPricing.rules.deleteError"))
    },
  })

  const preview = previewQuery.data
  const displayRule = preview?.rule ?? rule
  const maxDays = preview?.window.maxDays ?? DELETE_PREVIEW_MAX_DAYS
  const currentToken = preview?.previewToken?.trim() ?? ""
  const isRejectedToken = Boolean(
    currentToken && rejectedTokens.has(currentToken)
  )
  const isStale = stalePreviewKey === currentQuerySignature || isRejectedToken
  const previewAgentNotFound =
    previewQuery.isError && isPricingAgentNotFound(previewQuery.error)

  const capacityError = previewQuery.isError
    ? classifyCapacityError(previewQuery.error)
    : null
  const isCapacityExceeded = capacityError !== null && !capacityError.retryable
  const retryAfter =
    capacityError?.category === "busy"
      ? parseTraceErrorRetryAfter(previewQuery.error)
      : null
  const retryAfterHint = retryAfter
    ? t("traceLabels.retryAfterSeconds", {
        seconds: Math.max(0, Math.ceil(retryAfter.delayMs / 1_000)),
      })
    : null

  const previewErrorMessage = (() => {
    if (!previewQuery.isError) return null
    if (previewAgentNotFound) {
      return t("modelPricing.deletePreview.errors.agentNotFound")
    }
    if (capacityError?.category === "busy") {
      return t("modelPricing.deletePreview.errors.busy")
    }
    const status = errorStatusCode(previewQuery.error)
    const businessCode = errorBusinessCode(previewQuery.error)
    if (status === 504) return t("modelPricing.deletePreview.errors.timeout")
    if (status === 502 || status === 503) {
      return t("modelPricing.deletePreview.errors.upstream")
    }
    if (status === 422 || businessCode === 3035) {
      return t("modelPricing.deletePreview.errors.invalidRange")
    }
    return t("modelPricing.deletePreview.errors.generic")
  })()

  const applyPreset = (preset: DeletePreviewPreset) => {
    const next = buildDeletePreviewPresetWindow(preset)
    setActiveWindow(next)
    setActivePreset(preset)
    setWasClamped(false)
    setInputs(windowToLocalDateTimeInputs(next))
    setRangeError(null)
    setDeleteError(null)
    setStalePreviewKey(null)
    setRefreshNonce((current) => current + 1)
  }

  const applyCustomRange = () => {
    const validation = validateDeletePreviewLocalRange(
      inputs.fromInput,
      inputs.toInput,
      maxDays
    )
    if (!validation.valid) {
      setRangeError(validation.error)
      return
    }
    setRangeError(null)
    setWasClamped(false)
    setActivePreset(null)
    setDeleteError(null)
    setStalePreviewKey(null)
    setActiveWindow({ from: validation.from, to: validation.to })
    setRefreshNonce((current) => current + 1)
  }

  const handleSelectAgent = (uuid: string, explicitLabel?: string) => {
    setSelectedAgentUuid(uuid)
    setDeleteError(null)
    setStalePreviewKey(null)
    if (!uuid) {
      setSelectedAgentFallbackLabel("")
      return
    }
    if (explicitLabel) {
      setSelectedAgentFallbackLabel(explicitLabel)
      return
    }
    const found = preview?.availableAgents.find((agent) => agent.uuid === uuid)
    setSelectedAgentFallbackLabel(found?.name ?? uuid)
  }

  const handleRefreshPreview = () => {
    setDeleteError(null)
    setStalePreviewKey(null)
    setRefreshNonce((current) => current + 1)
  }

  const canDelete =
    Boolean(currentToken) &&
    !isRejectedToken &&
    !previewQuery.isFetching &&
    !previewQuery.isError &&
    !isStale &&
    !ruleNotFound &&
    !rangeError &&
    !deleteMutation.isPending

  const availableAgents = preview?.availableAgents ?? []
  const availableAgentIds = new Set(availableAgents.map((agent) => agent.uuid))
  const hasSelectedInAvailable =
    !selectedAgentUuid ||
    availableAgents.some((agent) => agent.uuid === selectedAgentUuid)

  const partialWarningVisible = Boolean(
    preview &&
    preview.coverage.telemetryEvaluated &&
    (!preview.coverage.complete ||
      preview.coverage.partialReasons.length > 0 ||
      preview.coverage.unsupportedSources.length > 0)
  )

  const showOverallComparison = Boolean(
    preview &&
    preview.coverage.telemetryEvaluated &&
    preview.impact &&
    preview.overall &&
    preview.overall.before.billableCalls > preview.impact.before.billableCalls
  )

  const overallPairedDelta =
    showOverallComparison && preview?.overall
      ? formatSignedMonetaryDelta(
          preview.overall.paired.delta,
          preview.overall.paired.currency,
          pricingCurrency.currency,
          locale,
          pricingCurrency.exchangeRates?.rates
        )
      : null

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !deleteMutation.isPending) onClose()
      }}
    >
      <DialogContent
        size="detail"
        data-delete-preview-dialog
        showCloseButton={!deleteMutation.isPending}
        onCloseAutoFocus={
          onReturnFocus
            ? (event) => {
                event.preventDefault()
                onReturnFocus()
              }
            : undefined
        }
      >
        <div className="space-y-1 pr-6">
          <DialogTitle>{t("modelPricing.deletePreview.title")}</DialogTitle>
          <DialogDescription>
            {t("modelPricing.deletePreview.description")}
          </DialogDescription>
        </div>

        {/* Rule Identity */}
        <section
          data-delete-preview-rule
          className="min-w-0 space-y-2.5 rounded-xl border bg-muted/20 p-3.5"
        >
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-muted-foreground">
              {t("modelPricing.deletePreview.ruleSectionTitle")}
            </span>
            <Badge variant="secondary">
              {t(`modelPricing.kinds.${displayRule.kind}`)}
            </Badge>
          </div>
          <p className="font-mono text-sm font-semibold break-all">
            {displayRule.provider} / {displayRule.model}
          </p>
          <dl className="grid grid-cols-1 gap-x-4 gap-y-1.5 text-xs sm:grid-cols-[auto_minmax(0,1fr)]">
            <dt className="text-muted-foreground">
              {t("modelPricing.rule.effective")}
            </dt>
            <dd className="min-w-0 font-mono break-all tabular-nums">
              {formatTimestampWithOffset(displayRule.effectiveFrom, locale)}
            </dd>
            {displayRule.catalogModel && (
              <>
                <dt className="text-muted-foreground">
                  {t("modelPricing.rule.selectedCatalog")}
                </dt>
                <dd className="min-w-0 font-mono break-all">
                  {displayRule.catalogProvider
                    ? `${displayRule.catalogProvider} / ${displayRule.catalogModel}`
                    : displayRule.catalogModel}
                  {displayRule.catalogSnapshot
                    ? ` (${displayRule.catalogSnapshot})`
                    : ""}
                </dd>
              </>
            )}
            <dt className="text-muted-foreground">
              {t("modelPricing.workspace.unitPrice")}
            </dt>
            <dd className="min-w-0">
              {displayRule.tariff ? (
                <TariffSummary tariff={displayRule.tariff} />
              ) : displayRule.kind === "subscription" ? (
                <span className="text-muted-foreground">
                  {t("modelPricing.rule.subscriptionNoRates")}
                </span>
              ) : Object.values(displayRule.rates ?? {}).some(
                  (value) => value !== null && value !== undefined
                ) ? (
                <RateSummary rates={displayRule.rates} preserveUsd />
              ) : (
                <span className="text-muted-foreground">—</span>
              )}
            </dd>
          </dl>
        </section>

        {/* Window & Agent Inspection Controls */}
        <section
          data-delete-preview-controls
          className="min-w-0 space-y-3 rounded-xl border p-3.5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium">
                {t("modelPricing.deletePreview.windowLabel")}
              </span>
              <span className="text-xs text-muted-foreground">
                {t("modelPricing.deletePreview.maxDaysHint", { days: maxDays })}
              </span>
            </div>
            <div
              className="flex flex-wrap gap-1.5"
              role="group"
              aria-label={t("modelPricing.deletePreview.windowLabel")}
            >
              {DELETE_PREVIEW_PRESETS.map((preset) => (
                <Button
                  key={preset}
                  type="button"
                  size="xs"
                  variant={activePreset === preset ? "secondary" : "outline"}
                  aria-pressed={activePreset === preset}
                  disabled={deleteMutation.isPending || ruleNotFound}
                  onClick={() => applyPreset(preset)}
                >
                  {t(`modelPricing.deletePreview.presets.${preset}`)}
                </Button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] sm:items-end">
            <div className="min-w-0 space-y-1">
              <PricingLabel htmlFor="delete-preview-from">
                {t("modelPricing.deletePreview.fromLabel")}
              </PricingLabel>
              <Input
                id="delete-preview-from"
                type="datetime-local"
                step="1"
                disabled={deleteMutation.isPending || ruleNotFound}
                value={inputs.fromInput}
                onChange={(event) => {
                  setInputs((current) => ({
                    ...current,
                    fromInput: event.target.value,
                  }))
                  setRangeError(null)
                }}
              />
            </div>
            <div className="min-w-0 space-y-1">
              <PricingLabel htmlFor="delete-preview-to">
                {t("modelPricing.deletePreview.toLabel")}
              </PricingLabel>
              <Input
                id="delete-preview-to"
                type="datetime-local"
                step="1"
                disabled={deleteMutation.isPending || ruleNotFound}
                value={inputs.toInput}
                onChange={(event) => {
                  setInputs((current) => ({
                    ...current,
                    toInput: event.target.value,
                  }))
                  setRangeError(null)
                }}
              />
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="w-full sm:w-auto"
              disabled={deleteMutation.isPending || ruleNotFound}
              onClick={applyCustomRange}
            >
              {t("modelPricing.deletePreview.applyRange")}
            </Button>
          </div>

          {rangeError && (
            <p
              role="alert"
              data-delete-preview-range-error
              className="text-xs text-destructive"
            >
              {t(`modelPricing.deletePreview.rangeErrors.${rangeError}`, {
                days: maxDays,
              })}
            </p>
          )}

          {wasClamped && (
            <p
              role="status"
              data-delete-preview-clamped
              className="flex items-start gap-2 rounded-lg border bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
            >
              <Info className="mt-0.5 size-3.5 shrink-0" />
              <span>
                {t("modelPricing.deletePreview.clampedNotice", {
                  days: maxDays,
                })}
              </span>
            </p>
          )}

          <div className="min-w-0 space-y-1.5 border-t pt-3">
            <PricingLabel htmlFor="delete-preview-agent">
              {t("modelPricing.deletePreview.agentLabel")}
            </PricingLabel>
            <select
              id="delete-preview-agent"
              value={selectedAgentUuid}
              disabled={deleteMutation.isPending || ruleNotFound}
              onChange={(event) => handleSelectAgent(event.target.value)}
              className="h-9 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
            >
              <option value="">
                {t("modelPricing.deletePreview.allAgents")}
              </option>
              {!hasSelectedInAvailable && selectedAgentUuid && (
                <option value={selectedAgentUuid}>
                  {selectedAgentFallbackLabel || selectedAgentUuid}
                </option>
              )}
              {availableAgents.map((agent) => {
                const label = agent.agentProduct
                  ? `${agent.name} (${agent.agentProduct})`
                  : agent.name
                return (
                  <option key={agent.uuid} value={agent.uuid}>
                    {agent.supported
                      ? label
                      : t("modelPricing.deletePreview.agentUnsupportedOption", {
                          name: label,
                          source:
                            agent.sourceSystem ?? t("traceLabels.unknown"),
                        })}
                  </option>
                )
              })}
            </select>

            {(selectedAgentUuid || preview?.scope.agentUuid) && (
              <div
                data-delete-preview-agent-scope
                role="status"
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-xs text-blue-950 dark:text-blue-200"
              >
                <span className="min-w-0 flex-1">
                  {t("modelPricing.deletePreview.agentScopeNotice")}
                </span>
                {selectedAgentUuid && (
                  <Button
                    type="button"
                    size="xs"
                    variant="outline"
                    disabled={deleteMutation.isPending}
                    onClick={() => handleSelectAgent("")}
                  >
                    {t("modelPricing.deletePreview.backToAllAgents")}
                  </Button>
                )}
              </div>
            )}
          </div>
        </section>

        {/* Rule Already Deleted (404) */}
        {ruleNotFound && (
          <Alert data-delete-preview-not-found variant="destructive">
            <AlertTriangle />
            <AlertTitle>
              {t("modelPricing.deletePreview.notFoundTitle")}
            </AlertTitle>
            <AlertDescription>
              {t("modelPricing.deletePreview.notFoundDescription")}
            </AlertDescription>
          </Alert>
        )}

        {/* Loading State */}
        {!ruleNotFound && previewQuery.isPending && (
          <div
            role="status"
            data-delete-preview-loading
            className="flex min-h-28 items-center justify-center gap-2 rounded-xl border bg-muted/15 p-6 text-sm text-muted-foreground"
          >
            <Loader2 className="size-4 animate-spin" />
            <span>{t("modelPricing.deletePreview.loading")}</span>
          </div>
        )}

        {/* Capacity Exceeded (413 / code 3036) */}
        {!ruleNotFound && previewQuery.isError && isCapacityExceeded && (
          <Alert data-delete-preview-capacity-error variant="destructive">
            <AlertTriangle />
            <AlertTitle>
              {t("modelPricing.deletePreview.capacityTitle")}
            </AlertTitle>
            <AlertDescription className="space-y-3">
              <p>{t("modelPricing.deletePreview.capacityDescription")}</p>
              <div className="flex flex-wrap gap-2">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => applyPreset("7d")}
                >
                  {t("modelPricing.deletePreview.narrowTo7d")}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => applyPreset("24h")}
                >
                  {t("modelPricing.deletePreview.narrowTo24h")}
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}

        {/* Retryable / Other Preview Errors (429 / 504 / 502 / 422 / network) */}
        {!ruleNotFound && previewQuery.isError && !isCapacityExceeded && (
          <Alert data-delete-preview-error variant="destructive">
            <AlertTriangle />
            <AlertTitle>{previewErrorMessage}</AlertTitle>
            <AlertDescription className="space-y-3">
              {retryAfterHint && <p>{retryAfterHint}</p>}
              <div className="flex flex-wrap gap-2">
                {previewAgentNotFound && selectedAgentUuid && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => handleSelectAgent("")}
                  >
                    {t("modelPricing.deletePreview.backToAllAgents")}
                  </Button>
                )}
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={handleRefreshPreview}
                >
                  <RefreshCw className="size-3.5" />
                  {t("common.retry")}
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}

        {/* Preview Results */}
        {!ruleNotFound && preview && !previewQuery.isError && (
          <div className="min-w-0 space-y-4">
            {/* Telemetry Not Evaluated */}
            {!preview.coverage.telemetryEvaluated && (
              <Alert
                data-delete-preview-not-evaluated
                className="border-amber-500/40 bg-amber-500/10 text-amber-950 dark:text-amber-200"
              >
                <AlertTriangle />
                <AlertTitle>
                  {t("modelPricing.deletePreview.notEvaluatedTitle")}
                </AlertTitle>
                <AlertDescription className="space-y-2 text-xs text-amber-950/90 dark:text-amber-200/90">
                  <p>
                    {t("modelPricing.deletePreview.notEvaluatedDescription")}
                  </p>
                  {preview.coverage.partialReasons.length > 0 && (
                    <ul className="list-disc space-y-1 pl-4">
                      {preview.coverage.partialReasons.map((reason) => (
                        <li key={reason}>
                          {t(
                            `modelPricing.deletePreview.partialReasons.${reason}`,
                            { defaultValue: reason }
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                  <UnsupportedSourcesList
                    sources={preview.coverage.unsupportedSources}
                  />
                </AlertDescription>
              </Alert>
            )}

            {/* Partial Coverage / External Sources */}
            {partialWarningVisible && (
              <Alert
                data-delete-preview-partial-warning
                className="border-amber-500/40 bg-amber-500/10 text-amber-950 dark:text-amber-200"
              >
                <AlertTriangle />
                <AlertTitle>
                  {t("modelPricing.deletePreview.partialTitle")}
                </AlertTitle>
                <AlertDescription className="space-y-2 text-xs text-amber-950/90 dark:text-amber-200/90">
                  <p>{t("modelPricing.deletePreview.partialDescription")}</p>
                  {preview.coverage.partialReasons.length > 0 && (
                    <ul className="list-disc space-y-1 pl-4">
                      {preview.coverage.partialReasons.map((reason) => (
                        <li key={reason}>
                          {t(
                            `modelPricing.deletePreview.partialReasons.${reason}`,
                            { defaultValue: reason }
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                  <UnsupportedSourcesList
                    sources={preview.coverage.unsupportedSources}
                  />
                </AlertDescription>
              </Alert>
            )}

            {/* Evaluated Impact & Comparison */}
            {preview.coverage.telemetryEvaluated && preview.impact && (
              <>
                <section
                  data-delete-preview-impact
                  className="min-w-0 space-y-3"
                >
                  <h3 className="text-sm font-medium">
                    {t("modelPricing.deletePreview.impactSectionTitle")}
                  </h3>

                  <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                    <div className="min-w-0 rounded-lg border bg-card p-3">
                      <p className="text-xs text-muted-foreground">
                        {t("modelPricing.deletePreview.stats.affected")}
                      </p>
                      <p
                        data-delete-preview-affected-count
                        className="mt-1 text-lg font-semibold tabular-nums"
                      >
                        {preview.impact.affectedCalls.toLocaleString(locale)}
                      </p>
                      <p className="text-xs text-muted-foreground tabular-nums">
                        {t("modelPricing.deletePreview.stats.ofBillable", {
                          total:
                            preview.impact.billableCalls.toLocaleString(locale),
                        })}
                      </p>
                    </div>

                    <div className="min-w-0 rounded-lg border bg-card p-3">
                      <p className="text-xs text-muted-foreground">
                        {t("modelPricing.deletePreview.stats.fallback")}
                      </p>
                      <p
                        data-delete-preview-fallback-count
                        className="mt-1 text-lg font-semibold tabular-nums"
                      >
                        {preview.impact.fallbackCalls.toLocaleString(locale)}
                      </p>
                    </div>

                    <div
                      className={`min-w-0 rounded-lg border p-3 ${
                        preview.impact.newlyUnpricedCalls > 0
                          ? "border-amber-500/40 bg-amber-500/10"
                          : "bg-card"
                      }`}
                    >
                      <p className="text-xs text-muted-foreground">
                        {t("modelPricing.deletePreview.stats.newlyUnpriced")}
                      </p>
                      <p
                        data-delete-preview-unpriced-count
                        className={`mt-1 text-lg font-semibold tabular-nums ${
                          preview.impact.newlyUnpricedCalls > 0
                            ? "text-amber-900 dark:text-amber-200"
                            : ""
                        }`}
                      >
                        {preview.impact.newlyUnpricedCalls.toLocaleString(
                          locale
                        )}
                      </p>
                    </div>

                    <div className="min-w-0 rounded-lg border bg-card p-3">
                      <p className="text-xs text-muted-foreground">
                        {t(
                          preview.impact.newlyPricedCalls > 0
                            ? "modelPricing.deletePreview.stats.newlyPriced"
                            : "modelPricing.deletePreview.stats.unaffected"
                        )}
                      </p>
                      <p className="mt-1 text-lg font-semibold tabular-nums">
                        {(preview.impact.newlyPricedCalls > 0
                          ? preview.impact.newlyPricedCalls
                          : preview.impact.unaffectedCalls
                        ).toLocaleString(locale)}
                      </p>
                    </div>
                  </div>

                  {preview.impact.otherChangedCalls > 0 && (
                    <p className="text-xs text-muted-foreground tabular-nums">
                      {t("modelPricing.deletePreview.stats.otherChanged", {
                        count:
                          preview.impact.otherChangedCalls.toLocaleString(
                            locale
                          ),
                      })}
                    </p>
                  )}

                  {preview.impact.affectedCalls === 0 && (
                    <p className="text-xs text-muted-foreground">
                      {t("modelPricing.deletePreview.noAffectedCalls")}
                    </p>
                  )}

                  {(preview.impact.firstAffectedAt ||
                    preview.impact.lastAffectedAt) && (
                    <dl
                      data-delete-preview-affected-times
                      aria-label={t(
                        "modelPricing.deletePreview.affectedTimeRange"
                      )}
                      className="grid grid-cols-1 gap-x-4 gap-y-1.5 rounded-lg border bg-muted/15 p-3 text-xs sm:grid-cols-2"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <dt className="text-muted-foreground">
                          {t("modelPricing.deletePreview.firstAffected")}
                        </dt>
                        <dd className="font-mono break-all tabular-nums">
                          {formatTimestampWithOffset(
                            preview.impact.firstAffectedAt,
                            locale
                          )}
                        </dd>
                      </div>
                      <div className="min-w-0 space-y-0.5">
                        <dt className="text-muted-foreground">
                          {t("modelPricing.deletePreview.lastAffected")}
                        </dt>
                        <dd className="font-mono break-all tabular-nums">
                          {formatTimestampWithOffset(
                            preview.impact.lastAffectedAt,
                            locale
                          )}
                        </dd>
                      </div>
                    </dl>
                  )}

                  {preview.impact.fallbackTargets.length > 0 && (
                    <div
                      data-delete-preview-fallbacks
                      className="space-y-1.5 rounded-lg border p-3 text-xs"
                    >
                      <p className="font-medium">
                        {t("modelPricing.deletePreview.fallbackTargetsTitle")}
                      </p>
                      <ul className="space-y-1">
                        {preview.impact.fallbackTargets.map((target, idx) => (
                          <li
                            key={`${target.pricingSource}-${target.version ?? "none"}-${idx}`}
                            className="flex flex-wrap items-baseline justify-between gap-2"
                          >
                            <span className="min-w-0 break-words">
                              <span className="font-medium">
                                {fallbackTargetSourceLabel(
                                  target.pricingSource,
                                  t
                                )}
                              </span>
                              {target.effectiveFrom ? (
                                <>
                                  {" · "}
                                  <span className="font-mono text-muted-foreground tabular-nums">
                                    {t(
                                      "modelPricing.deletePreview.fallbackTargetEffective",
                                      {
                                        effectiveFrom:
                                          formatTimestampWithOffset(
                                            target.effectiveFrom,
                                            locale
                                          ),
                                      }
                                    )}
                                  </span>
                                </>
                              ) : target.pricingSource === "catalog" ? (
                                <>
                                  {" · "}
                                  <span className="font-mono text-muted-foreground tabular-nums">
                                    {t(
                                      "modelPricing.deletePreview.fallbackTargetUndated"
                                    )}
                                  </span>
                                </>
                              ) : null}
                            </span>
                            <span className="shrink-0 text-muted-foreground tabular-nums">
                              {t("modelPricing.inventory.callCount", {
                                count: target.calls,
                                formattedCount:
                                  target.calls.toLocaleString(locale),
                              })}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {preview.impact.newlyUnpricedCalls > 0 &&
                    Object.keys(preview.impact.newlyUnpricedReasons).length >
                      0 && (
                      <div
                        data-delete-preview-unpriced-reasons
                        className="space-y-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-950 dark:text-amber-200"
                      >
                        <p className="font-medium">
                          {t(
                            "modelPricing.deletePreview.newlyUnpricedReasonsTitle"
                          )}
                        </p>
                        <ul className="space-y-1">
                          {pricingFailureReasons(
                            preview.impact.newlyUnpricedReasons
                          ).map(({ code, count }) => (
                            <li key={code} className="tabular-nums">
                              {t("modelPricing.cost.reasonCount", {
                                reason: t(`modelPricing.reasons.${code}`, {
                                  defaultValue: code,
                                }),
                                count: count.toLocaleString(locale),
                              })}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                </section>

                {/* Paired Cost Delta */}
                <PairedDeltaSummary
                  paired={preview.impact.paired}
                  locale={locale}
                />

                {/* Before vs After Coverage */}
                <section
                  data-delete-preview-before-after
                  className="min-w-0 space-y-2.5"
                >
                  <h3 className="text-sm font-medium">
                    {t("modelPricing.deletePreview.beforeAfterTitle")}
                  </h3>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <div
                      data-delete-preview-before
                      className="min-w-0 space-y-2 rounded-xl border bg-card p-3.5"
                    >
                      <p className="text-xs font-medium text-muted-foreground">
                        {t("modelPricing.deletePreview.beforeTitle")}
                      </p>
                      <CostSummary
                        coverage={preview.impact.before}
                        compact
                        showCurrencyNote={false}
                      />
                      <p className="text-xs text-muted-foreground tabular-nums">
                        {t("modelPricing.cost.coverage", {
                          known:
                            preview.impact.before.knownCostCalls.toLocaleString(
                              locale
                            ),
                          total:
                            preview.impact.before.billableCalls.toLocaleString(
                              locale
                            ),
                        })}
                      </p>
                    </div>
                    <div
                      data-delete-preview-after
                      className="min-w-0 space-y-2 rounded-xl border bg-card p-3.5"
                    >
                      <p className="text-xs font-medium text-muted-foreground">
                        {t("modelPricing.deletePreview.afterTitle")}
                      </p>
                      <CostSummary
                        coverage={preview.impact.after}
                        compact
                        showCurrencyNote={false}
                      />
                      <p className="text-xs text-muted-foreground tabular-nums">
                        {t("modelPricing.cost.coverage", {
                          known:
                            preview.impact.after.knownCostCalls.toLocaleString(
                              locale
                            ),
                          total:
                            preview.impact.after.billableCalls.toLocaleString(
                              locale
                            ),
                        })}
                      </p>
                    </div>
                  </div>

                  {showOverallComparison && preview.overall && (
                    <details
                      data-delete-preview-overall
                      className="rounded-xl border bg-muted/15 p-3 text-xs"
                    >
                      <summary className="cursor-pointer rounded-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">
                        {t("modelPricing.deletePreview.overallSummaryToggle", {
                          calls:
                            preview.overall.before.billableCalls.toLocaleString(
                              locale
                            ),
                        })}
                      </summary>
                      <div className="mt-3 space-y-3">
                        <p className="text-muted-foreground tabular-nums">
                          {t("modelPricing.deletePreview.overallPairedDelta", {
                            delta:
                              overallPairedDelta?.formatted ??
                              t("traceLabels.unknown"),
                          })}
                        </p>
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                          <div className="min-w-0 space-y-1.5 rounded-lg border bg-card p-3">
                            <p className="font-medium text-muted-foreground">
                              {t("modelPricing.deletePreview.beforeTitle")}
                            </p>
                            <CostSummary
                              coverage={preview.overall.before}
                              compact
                              showCurrencyNote={false}
                            />
                          </div>
                          <div className="min-w-0 space-y-1.5 rounded-lg border bg-card p-3">
                            <p className="font-medium text-muted-foreground">
                              {t("modelPricing.deletePreview.afterTitle")}
                            </p>
                            <CostSummary
                              coverage={preview.overall.after}
                              compact
                              showCurrencyNote={false}
                            />
                          </div>
                        </div>
                      </div>
                    </details>
                  )}
                </section>

                {/* Per-Agent Breakdown (Space-wide view) */}
                {!selectedAgentUuid && preview.agents.length > 0 && (
                  <section
                    data-delete-preview-agents
                    className="min-w-0 space-y-2.5"
                  >
                    <h3 className="text-sm font-medium">
                      {t("modelPricing.deletePreview.agentsSectionTitle")}
                    </h3>

                    <div className="space-y-2 sm:hidden">
                      {preview.agents.map((agent) => {
                        const agentDelta = agent.additive
                          ? formatSignedMonetaryDelta(
                              agent.pairedDelta,
                              preview.impact?.paired.currency ?? "USD",
                              pricingCurrency.currency,
                              locale,
                              pricingCurrency.exchangeRates?.rates
                            )
                          : null
                        return (
                          <div
                            key={agent.agentUuid || "unattributed"}
                            data-delete-preview-agent-row={
                              agent.agentUuid || "unattributed"
                            }
                            className="space-y-2 rounded-lg border bg-card p-3 text-xs"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="min-w-0">
                                <p className="font-medium break-all">
                                  {agent.name ||
                                    t(
                                      "modelPricing.deletePreview.unattributedAgent"
                                    )}
                                </p>
                                {agent.agentProduct && (
                                  <p className="break-all text-muted-foreground">
                                    {agent.agentProduct}
                                  </p>
                                )}
                              </div>
                              {agent.agentUuid &&
                                availableAgentIds.has(agent.agentUuid) && (
                                  <Button
                                    type="button"
                                    size="xs"
                                    variant="outline"
                                    disabled={deleteMutation.isPending}
                                    onClick={() =>
                                      handleSelectAgent(
                                        agent.agentUuid,
                                        agent.name
                                      )
                                    }
                                  >
                                    {t(
                                      "modelPricing.deletePreview.inspectAgent"
                                    )}
                                  </Button>
                                )}
                            </div>
                            <div className="flex flex-wrap gap-x-4 gap-y-1 text-muted-foreground tabular-nums">
                              <span>
                                {t(
                                  "modelPricing.deletePreview.agentAffectedColumn"
                                )}
                                : {agent.affectedCalls.toLocaleString(locale)} /{" "}
                                {agent.billableCalls.toLocaleString(locale)}
                              </span>
                              <span>
                                {t(
                                  "modelPricing.deletePreview.agentFallbackColumn"
                                )}
                                : {agent.fallbackCalls.toLocaleString(locale)}
                              </span>
                              <span>
                                {t(
                                  "modelPricing.deletePreview.agentUnpricedColumn"
                                )}
                                :{" "}
                                {agent.newlyUnpricedCalls.toLocaleString(
                                  locale
                                )}
                              </span>
                              <span>
                                {t(
                                  "modelPricing.deletePreview.agentDeltaColumn"
                                )}
                                :{" "}
                                {agentDelta?.formatted ??
                                  t("traceLabels.unknown")}
                              </span>
                            </div>
                          </div>
                        )
                      })}
                    </div>

                    <div className="hidden overflow-x-auto rounded-lg border sm:block">
                      <Table>
                        <TableHeader className="bg-muted/30">
                          <TableRow>
                            <TableHead>
                              {t("modelPricing.deletePreview.agentColumn")}
                            </TableHead>
                            <TableHead className="text-right">
                              {t(
                                "modelPricing.deletePreview.agentAffectedColumn"
                              )}
                            </TableHead>
                            <TableHead className="text-right">
                              {t(
                                "modelPricing.deletePreview.agentFallbackColumn"
                              )}
                            </TableHead>
                            <TableHead className="text-right">
                              {t(
                                "modelPricing.deletePreview.agentUnpricedColumn"
                              )}
                            </TableHead>
                            <TableHead className="text-right">
                              {t("modelPricing.deletePreview.agentDeltaColumn")}
                            </TableHead>
                            <TableHead className="text-right">
                              <span className="sr-only">
                                {t("modelPricing.actions")}
                              </span>
                            </TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {preview.agents.map((agent) => {
                            const agentDelta = agent.additive
                              ? formatSignedMonetaryDelta(
                                  agent.pairedDelta,
                                  preview.impact?.paired.currency ?? "USD",
                                  pricingCurrency.currency,
                                  locale,
                                  pricingCurrency.exchangeRates?.rates
                                )
                              : null
                            return (
                              <TableRow
                                key={agent.agentUuid || "unattributed"}
                                data-delete-preview-agent-row={
                                  agent.agentUuid || "unattributed"
                                }
                              >
                                <TableCell className="max-w-52 whitespace-normal">
                                  <p className="font-medium break-all">
                                    {agent.name ||
                                      t(
                                        "modelPricing.deletePreview.unattributedAgent"
                                      )}
                                  </p>
                                  {agent.agentProduct && (
                                    <p className="text-xs break-all text-muted-foreground">
                                      {agent.agentProduct}
                                    </p>
                                  )}
                                </TableCell>
                                <TableCell className="text-right text-xs tabular-nums">
                                  {agent.affectedCalls.toLocaleString(locale)} /{" "}
                                  {agent.billableCalls.toLocaleString(locale)}
                                </TableCell>
                                <TableCell className="text-right text-xs tabular-nums">
                                  {agent.fallbackCalls.toLocaleString(locale)}
                                </TableCell>
                                <TableCell className="text-right text-xs tabular-nums">
                                  {agent.newlyUnpricedCalls.toLocaleString(
                                    locale
                                  )}
                                </TableCell>
                                <TableCell className="text-right font-mono text-xs tabular-nums">
                                  {agentDelta?.formatted ??
                                    t("traceLabels.unknown")}
                                </TableCell>
                                <TableCell className="text-right">
                                  {agent.agentUuid &&
                                    availableAgentIds.has(agent.agentUuid) && (
                                      <Button
                                        type="button"
                                        size="xs"
                                        variant="outline"
                                        disabled={deleteMutation.isPending}
                                        onClick={() =>
                                          handleSelectAgent(
                                            agent.agentUuid,
                                            agent.name
                                          )
                                        }
                                      >
                                        {t(
                                          "modelPricing.deletePreview.inspectAgent"
                                        )}
                                      </Button>
                                    )}
                                </TableCell>
                              </TableRow>
                            )
                          })}
                        </TableBody>
                      </Table>
                    </div>
                  </section>
                )}
              </>
            )}
          </div>
        )}

        {/* Stale Preview Banner (409 PRICING_PREVIEW_STALE) */}
        {isStale && !ruleNotFound && (
          <Alert data-delete-preview-stale variant="destructive">
            <ShieldAlert />
            <AlertTitle>
              {t("modelPricing.deletePreview.staleTitle")}
            </AlertTitle>
            <AlertDescription className="space-y-3">
              <p>{t("modelPricing.deletePreview.staleDescription")}</p>
              <div>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={deleteMutation.isPending}
                  onClick={handleRefreshPreview}
                >
                  <RefreshCw className="size-3.5" />
                  {t("modelPricing.deletePreview.refreshPreview")}
                </Button>
              </div>
            </AlertDescription>
          </Alert>
        )}

        {/* Generic Delete Error */}
        {deleteError && !isStale && !ruleNotFound && (
          <p
            role="alert"
            data-delete-preview-delete-error
            className="text-sm text-destructive"
          >
            {deleteError}
          </p>
        )}

        {/* Footer Actions */}
        <div className="flex flex-wrap items-center justify-end gap-2 border-t pt-4">
          <Button
            type="button"
            variant="outline"
            data-testid="pricing-delete-cancel"
            disabled={deleteMutation.isPending}
            onClick={onClose}
          >
            {t(ruleNotFound ? "common.close" : "common.cancel")}
          </Button>
          <Button
            type="button"
            variant="destructive"
            data-testid="pricing-delete-confirm"
            disabled={!canDelete}
            onClick={() => {
              const token = preview?.previewToken?.trim()
              if (!token || !canDelete) return
              setDeleteError(null)
              deleteMutation.mutate({
                previewToken: token,
                signature: currentQuerySignature,
              })
            }}
          >
            {deleteMutation.isPending && (
              <Loader2 className="size-4 animate-spin" />
            )}
            {t(
              deleteMutation.isPending
                ? "modelPricing.deletePreview.deleting"
                : "modelPricing.rules.delete"
            )}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
