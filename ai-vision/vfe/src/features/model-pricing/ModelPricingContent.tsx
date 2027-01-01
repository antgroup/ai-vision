import { useEffect, useMemo, useRef, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useTranslation } from "react-i18next"
import { useSearchParams } from "react-router-dom"
import {
  Check,
  ChevronRight,
  History,
  Loader2,
  Plus,
  Search,
  Settings2,
  Trash2,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { FeatureBetaBadge } from "@/components/FeatureBetaBadge"
import { Dialog, DialogDescription, DialogTitle } from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { useTimeFilter } from "@/contexts/TimeFilterContext"
import {
  capacityErrorMessageKey,
  classifyCapacityError,
} from "@/lib/queryCapacityError"
import { parseTraceErrorRetryAfter } from "@/agents/traces/traceRetryAfter"
import { getPresetTimeWindow } from "@/lib/timeFilter"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  deletePricingRule,
  getModelPricing,
  getPricingInventory,
  inventoryRetry,
  syncPricingCatalog,
} from "./api"
import { CostSummary } from "./CostSummary"
import { CompactCurrencySelector } from "./PricingCurrency"
import { PricingRuleForm, RateSummary, type RuleDraft } from "./PricingRuleForm"
import {
  PricingModelResolver,
  type ModelIdentity,
} from "./PricingModelResolver"
import { PricingRuleImport, TariffSummary } from "./PricingRuleImport"
import { PricingSettingsDialog } from "./PricingSettingsDialog"
import { PricingExplainPanel } from "./PricingExplainView"
import { pricingModelState, pricingNeedsAttention } from "./presentation"
import { groupPricingRules, versionStatusBadgeClass } from "./ruleGrouping"
import { formatHalfOpenInterval, formatTimestampWithOffset } from "./timeFormat"
import { isValidPricingWindow } from "./timeRange"
import {
  invalidateModelPricingQueries,
  PRICING_INVENTORY_QUERY,
} from "./pricingQueryInvalidation"
import type {
  CostCoverage,
  PricingInventory,
  PricingRule,
  PricingSyncSource,
} from "./types"

type ModelRow = PricingInventory["models"][number]

function needsAttention(row: ModelRow) {
  return pricingNeedsAttention(row.costCoverage)
}

export default function ModelPricingContent({ spaceId }: { spaceId: string }) {
  const { t, i18n } = useTranslation()
  const client = useQueryClient()
  const returnFocus = useRef<HTMLElement | null>(null)
  const openingRule = useRef(false)
  const [searchParams, setSearchParams] = useSearchParams()
  const tab = searchParams.get("tab") === "rules" ? "rules" : "overview"
  const setTab = (next: "overview" | "rules") => {
    setSearchParams(
      (current) => {
        const params = new URLSearchParams(current)
        if (next === "rules") params.set("tab", next)
        else params.delete("tab")
        return params
      },
      { replace: true }
    )
  }
  const { timeRange, isCustom, fromTimestamp, toTimestamp, queryRefreshTick } =
    useTimeFilter()
  const [settings, setSettings] = useState(false)
  const [draft, setDraft] = useState<RuleDraft | null>(null)
  const [resolver, setResolver] = useState<
    (ModelIdentity & { coverage?: CostCoverage }) | null
  >(null)
  const [importing, setImporting] = useState(false)
  const [deleting, setDeleting] = useState<PricingRule | null>(null)
  const [explainTarget, setExplainTarget] = useState<{
    groupKey: string | null
    provider: string
    model: string
    autoSubmit: boolean
    requestKey: number
  } | null>(null)
  const [filter, setFilter] = useState<"all" | "attention">("all")
  const criteria = useMemo(
    () => ({
      window: isCustom
        ? { from: fromTimestamp, to: toTimestamp }
        : getPresetTimeWindow(timeRange),
      refreshTick: queryRefreshTick,
    }),
    [timeRange, isCustom, fromTimestamp, toTimestamp, queryRefreshTick]
  )
  const { window } = criteria
  const windowValid = isValidPricingWindow(window)
  const inventoryEnabled = tab === "overview" && windowValid
  const [syncSource, setSyncSource] = useState<PricingSyncSource>("auto")
  const summary = useQuery({
    queryKey: ["model-pricing", spaceId],
    queryFn: () => getModelPricing(spaceId),
  })
  const inventory = useQuery({
    queryKey: [PRICING_INVENTORY_QUERY, spaceId, window],
    queryFn: ({ signal }) => getPricingInventory(spaceId, window, signal),
    enabled: inventoryEnabled,
    ...inventoryRetry,
  })
  const refetchInventory = inventory.refetch
  const inventoryCapacityError = classifyCapacityError(inventory.error)
  const inventoryErrorLabel = inventoryCapacityError
    ? t(capacityErrorMessageKey(inventoryCapacityError, "pricing"))
    : t("modelPricing.inventory.error")
  const inventoryRetryAfter =
    inventoryCapacityError?.category === "busy"
      ? parseTraceErrorRetryAfter(inventory.error)
      : null
  const inventoryRetryHint = inventoryRetryAfter
    ? t("traceLabels.retryAfterSeconds", {
        seconds: Math.max(0, Math.ceil(inventoryRetryAfter.delayMs / 1_000)),
      })
    : undefined
  const inventoryRetryable = inventoryCapacityError?.retryable !== false
  const previousCriteria = useRef(criteria)
  useEffect(() => {
    const previous = previousCriteria.current
    previousCriteria.current = criteria
    // A moving preset changes the query key. Refetch fixed or unchanged
    // bounds in place so the last complete result survives a refresh failure.
    if (
      inventoryEnabled &&
      previous.refreshTick !== criteria.refreshTick &&
      previous.window.from === window.from &&
      previous.window.to === window.to
    ) {
      void refetchInventory()
    }
  }, [criteria, inventoryEnabled, refetchInventory, window])
  const canManage = summary.data?.canManage === true
  const refresh = () => invalidateModelPricingQueries(client, spaceId)
  const sync = useMutation({
    mutationFn: (source: PricingSyncSource) =>
      syncPricingCatalog(spaceId, source),
    onSettled: (_data, error) =>
      invalidateModelPricingQueries(
        client,
        spaceId,
        error ? "space" : "global"
      ),
  })
  const remove = useMutation({
    mutationFn: (uuid: string) => deletePricingRule(spaceId, uuid),
    onSuccess: async () => {
      setDeleting(null)
      await refresh()
    },
  })
  const locale = i18n.resolvedLanguage || i18n.language
  const summaryData = summary.data
  const ruleGroups = useMemo(
    () =>
      groupPricingRules(summaryData?.rules ?? [], {
        ruleHistory: summaryData?.ruleHistory,
        now: summaryData?.historyAt
          ? new Date(summaryData.historyAt)
          : undefined,
      }),
    [summaryData]
  )
  const openExplain = (
    provider = "",
    model = "",
    autoSubmit = false,
    groupKey: string | null = null
  ) => {
    setExplainTarget((current) => ({
      groupKey,
      provider,
      model,
      autoSubmit,
      requestKey: (current?.requestKey ?? 0) + 1,
    }))
  }
  const models = [...(inventory.data?.models ?? [])].sort(
    (a, b) =>
      Number(needsAttention(b)) - Number(needsAttention(a)) || b.calls - a.calls
  )
  const pending = models.filter(needsAttention)
  const visibleModels = filter === "attention" ? pending : models
  const openDraft = (next: RuleDraft) => {
    openingRule.current = true
    setResolver(null)
    setDraft(next)
  }
  const rememberFocus = () => {
    returnFocus.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null
  }
  const restoreFocus = () => {
    if (returnFocus.current?.isConnected) returnFocus.current.focus()
    else document.getElementById(`pricing-tab-${tab}`)?.focus()
  }
  const browse = () => {
    openingRule.current = false
    rememberFocus()
    setResolver({ provider: "", model: "" })
  }
  const openModel = (row: ModelRow) => {
    rememberFocus()
    openingRule.current = false
    setResolver({
      provider: row.provider,
      model: row.model,
      coverage: row.costCoverage,
    })
  }

  return (
    <div className="mx-auto w-full max-w-[90rem] min-w-0 space-y-6 px-4 py-6 sm:px-8 sm:py-8">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-2xl font-semibold tracking-tight">
            {t("modelPricing.title")}
          </h1>
          <FeatureBetaBadge />
        </div>
        <Button variant="outline" size="sm" onClick={() => setSettings(true)}>
          <Settings2 className="size-4" />
          {t("modelPricing.workspace.settingsTitle")}
        </Button>
      </header>
      <div
        role="tablist"
        aria-label={t("modelPricing.title")}
        className="flex gap-6 border-b"
      >
        {(["overview", "rules"] as const).map((value) => (
          <button
            key={value}
            type="button"
            role="tab"
            id={`pricing-tab-${value}`}
            aria-controls={`pricing-panel-${value}`}
            aria-selected={tab === value}
            tabIndex={tab === value ? 0 : -1}
            onKeyDown={(event) => {
              if (
                !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)
              )
                return
              event.preventDefault()
              const next =
                event.key === "Home"
                  ? "overview"
                  : event.key === "End"
                    ? "rules"
                    : tab === "overview"
                      ? "rules"
                      : "overview"
              setTab(next)
              document.getElementById(`pricing-tab-${next}`)?.focus()
            }}
            onClick={() => setTab(value)}
            className={`relative -mb-px rounded-t-sm border-b-2 px-0.5 pb-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring ${tab === value ? "border-foreground font-medium text-foreground" : "border-transparent text-muted-foreground hover:text-foreground"}`}
          >
            {t(`modelPricing.workspace.${value}`)}
            {value === "rules" &&
              summary.data &&
              summary.data.rules.length > 0 && (
                <span className="ml-2 text-xs text-muted-foreground tabular-nums">
                  {summary.data.rules.length}
                </span>
              )}
          </button>
        ))}
      </div>
      {summary.isError && (
        <ErrorState
          label={t("modelPricing.loadError")}
          retry={() => void summary.refetch()}
        />
      )}
      {summary.data && !canManage && (
        <p className="text-xs text-muted-foreground">
          {t("modelPricing.readOnly")}
        </p>
      )}
      {canManage &&
        (tab === "rules" ||
          pending.some(
            (row) => pricingModelState(row.costCoverage) === "missingPrice"
          )) && (
          <details className="text-xs leading-relaxed text-muted-foreground">
            <summary className="w-fit cursor-pointer rounded-sm font-medium text-foreground focus-visible:outline-2 focus-visible:outline-ring">
              {t("assistantPricing.guide")}
            </summary>
            <ol className="mt-2 max-w-3xl list-decimal space-y-1 pl-5">
              <li>
                {t(
                  tab === "rules"
                    ? "assistantPricing.rules"
                    : "assistantPricing.overview"
                )}
              </li>
              <li>{t("assistantPricing.rates")}</li>
              <li>{t("assistantPricing.effective")}</li>
            </ol>
          </details>
        )}
      {tab === "overview" ? (
        <section
          role="tabpanel"
          id="pricing-panel-overview"
          aria-labelledby="pricing-tab-overview"
          className="space-y-5"
        >
          {!windowValid ? (
            <p role="alert" className="text-sm text-muted-foreground">
              {t("modelPricing.workspace.timeError")}
            </p>
          ) : inventory.isLoading ? (
            <p
              role="status"
              className="flex min-h-40 items-center gap-2 text-sm text-muted-foreground"
            >
              <Loader2 className="size-4 animate-spin" />
              {t("common.loading")}
            </p>
          ) : inventory.isError && !inventory.data ? (
            <ErrorState
              label={inventoryErrorLabel}
              hint={inventoryRetryHint}
              retry={
                inventoryRetryable ? () => void refetchInventory() : undefined
              }
            />
          ) : (
            inventory.data && (
              <>
                {inventory.isError && (
                  <ErrorState
                    label={
                      inventoryCapacityError
                        ? inventoryErrorLabel
                        : t("modelPricing.workspace.inventoryStale")
                    }
                    hint={inventoryRetryHint}
                    retry={
                      inventoryRetryable
                        ? () => void refetchInventory()
                        : undefined
                    }
                  />
                )}
                {models.length > 0 ? (
                  <>
                    <div
                      data-pricing-summary-layout
                      className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-3 border-b pb-5 sm:gap-x-6"
                    >
                      <div data-pricing-overview className="min-w-0">
                        <CostSummary
                          coverage={inventory.data.costCoverage}
                          prominent
                          showCurrencyNote={false}
                        />
                      </div>
                      <CompactCurrencySelector />
                    </div>
                    <div id="pricing-models" className="@container space-y-4">
                      <div className="flex flex-wrap items-center justify-between gap-3">
                        <h2 className="font-semibold">
                          {t("modelPricing.workspace.modelsTitle")}
                        </h2>
                        <div
                          className="inline-flex rounded-lg bg-muted/60 p-1"
                          role="group"
                          aria-label={t("modelPricing.workspace.modelFilter")}
                        >
                          {(["all", "attention"] as const).map((value) => (
                            <button
                              type="button"
                              key={value}
                              aria-pressed={filter === value}
                              onClick={() => setFilter(value)}
                              className={`rounded-md px-3 py-1.5 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring ${filter === value ? "bg-background font-medium shadow-xs" : "text-muted-foreground hover:text-foreground"}`}
                            >
                              {t(
                                value === "all"
                                  ? "modelPricing.workspace.allModels"
                                  : "modelPricing.workspace.needsAttention"
                              )}
                              <span className="ml-1.5 text-muted-foreground tabular-nums">
                                {value === "all"
                                  ? models.length
                                  : pending.length}
                              </span>
                            </button>
                          ))}
                        </div>
                      </div>
                      {visibleModels.length === 0 ? (
                        <EmptyState
                          title={t("modelPricing.workspace.noPending")}
                          action={t("modelPricing.workspace.showAll")}
                          onAction={() => setFilter("all")}
                        />
                      ) : (
                        <>
                          <div className="divide-y @min-[44rem]:hidden">
                            {visibleModels.map((row) => {
                              const state = pricingModelState(row.costCoverage)
                              return (
                                <div
                                  key={JSON.stringify([
                                    row.provider,
                                    row.model,
                                  ])}
                                  data-pricing-model
                                  className="space-y-2.5 py-3"
                                >
                                  <div className="flex items-start justify-between gap-3">
                                    <div className="min-w-0 space-y-1">
                                      <p className="text-sm font-medium break-all">
                                        {row.model ||
                                          t(
                                            "modelPricing.inventory.missingModel"
                                          )}
                                      </p>
                                      <p className="text-xs break-all text-muted-foreground">
                                        {row.provider ||
                                          t(
                                            "modelPricing.inventory.missingProvider"
                                          )}
                                      </p>
                                    </div>
                                    <span className="shrink-0 text-xs text-muted-foreground">
                                      {t("modelPricing.inventory.callCount", {
                                        count: row.calls,
                                        formattedCount:
                                          row.calls.toLocaleString(
                                            i18n.language
                                          ),
                                      })}
                                    </span>
                                  </div>
                                  <div className="flex items-end justify-between gap-3">
                                    <div className="min-w-0 space-y-1">
                                      <CostSummary
                                        coverage={row.costCoverage}
                                        compact
                                        showCurrencyNote={false}
                                      />
                                      <p className="text-xs text-muted-foreground">
                                        {t(
                                          `modelPricing.workspace.states.${state}`
                                        )}
                                      </p>
                                    </div>
                                    <Button
                                      className="shrink-0"
                                      variant="outline"
                                      size="sm"
                                      data-pricing-model-action
                                      onClick={() => openModel(row)}
                                    >
                                      {t(
                                        state === "missingPrice"
                                          ? "modelPricing.inventory.find"
                                          : "modelPricing.workspace.inspect"
                                      )}
                                      <ChevronRight className="size-3.5" />
                                    </Button>
                                  </div>
                                </div>
                              )
                            })}
                          </div>
                          <div className="hidden @min-[44rem]:block">
                            <Table className="table-fixed">
                              <TableHeader className="bg-muted/40 [&_th]:h-10 [&_th]:text-xs [&_th]:text-muted-foreground">
                                <TableRow className="hover:bg-transparent">
                                  <TableHead scope="col">
                                    {t("modelPricing.model")}
                                  </TableHead>
                                  <TableHead scope="col">
                                    {t("modelPricing.inventory.calls")}
                                  </TableHead>
                                  <TableHead scope="col">
                                    {t("modelPricing.workspace.valuation")}
                                  </TableHead>
                                  <TableHead scope="col">
                                    {t("modelPricing.workspace.status")}
                                  </TableHead>
                                  <TableHead
                                    scope="col"
                                    className="w-40 pr-10 text-right"
                                  >
                                    {t("modelPricing.actions")}
                                  </TableHead>
                                </TableRow>
                              </TableHeader>
                              <TableBody>
                                {visibleModels.map((row) => {
                                  const state = pricingModelState(
                                    row.costCoverage
                                  )
                                  return (
                                    <TableRow
                                      key={JSON.stringify([
                                        row.provider,
                                        row.model,
                                      ])}
                                      data-pricing-model
                                    >
                                      <TableCell className="whitespace-normal">
                                        <p className="font-medium break-all">
                                          {row.model ||
                                            t(
                                              "modelPricing.inventory.missingModel"
                                            )}
                                        </p>
                                        <p className="mt-1 text-xs break-all text-muted-foreground">
                                          {row.provider ||
                                            t(
                                              "modelPricing.inventory.missingProvider"
                                            )}
                                        </p>
                                      </TableCell>
                                      <TableCell className="tabular-nums">
                                        {row.calls.toLocaleString(
                                          i18n.language
                                        )}
                                      </TableCell>
                                      <TableCell className="whitespace-normal tabular-nums">
                                        <CostSummary
                                          coverage={row.costCoverage}
                                          compact
                                          showCurrencyNote={false}
                                        />
                                      </TableCell>
                                      <TableCell>
                                        <span
                                          className={`inline-flex items-center gap-1.5 text-xs whitespace-normal ${needsAttention(row) ? "text-foreground" : "text-muted-foreground"}`}
                                        >
                                          {state === "complete" && (
                                            <Check className="size-3.5" />
                                          )}
                                          {t(
                                            `modelPricing.workspace.states.${state}`
                                          )}
                                        </span>
                                      </TableCell>
                                      <TableCell className="text-right">
                                        <Button
                                          size="sm"
                                          variant="ghost"
                                          className="px-2"
                                          data-pricing-model-action
                                          onClick={() => openModel(row)}
                                        >
                                          {t(
                                            state === "missingPrice"
                                              ? "modelPricing.inventory.find"
                                              : "modelPricing.workspace.inspect"
                                          )}
                                          <ChevronRight className="size-3.5" />
                                        </Button>
                                      </TableCell>
                                    </TableRow>
                                  )
                                })}
                              </TableBody>
                            </Table>
                          </div>
                        </>
                      )}
                      <Button
                        variant="ghost"
                        size="sm"
                        className="text-muted-foreground"
                        onClick={browse}
                      >
                        <Search className="size-3.5" />
                        {t("modelPricing.workspace.browse")}
                      </Button>
                    </div>
                  </>
                ) : (
                  <EmptyState
                    title={t("modelPricing.workspace.emptyTitle")}
                    action={t("modelPricing.workspace.browse")}
                    onAction={browse}
                  />
                )}
              </>
            )
          )}
        </section>
      ) : (
        <section
          role="tabpanel"
          id="pricing-panel-rules"
          aria-labelledby="pricing-tab-rules"
          className="space-y-5"
        >
          <div className="flex flex-wrap items-start justify-between gap-3">
            <p className="max-w-prose text-sm text-muted-foreground">
              {t("modelPricing.rules.description")}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="outline"
                data-testid="pricing-open-explain"
                onClick={() => {
                  const first = ruleGroups[0]
                  openExplain(first?.provider ?? "", first?.model ?? "", false)
                }}
              >
                <History className="size-3.5" />
                {t("modelPricing.explain.openButton")}
              </Button>
              <Button size="sm" variant="outline" onClick={browse}>
                <Search className="size-3.5" />
                {t("modelPricing.workspace.browse")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={!canManage}
                onClick={() => {
                  rememberFocus()
                  setImporting(true)
                }}
              >
                {t("modelPricing.import.title")}
              </Button>
              <Button
                size="sm"
                disabled={!canManage}
                onClick={() => {
                  rememberFocus()
                  setDraft({ provider: "", model: "", kind: "manual" })
                }}
              >
                <Plus className="size-4" />
                {t("modelPricing.rule.create")}
              </Button>
            </div>
          </div>
          {explainTarget && explainTarget.groupKey === null && (
            <PricingExplainPanel
              key={explainTarget.requestKey}
              spaceId={spaceId}
              initialProvider={explainTarget.provider}
              initialModel={explainTarget.model}
              autoSubmit={explainTarget.autoSubmit}
              scrollIntoViewOnMount
              onClose={() => setExplainTarget(null)}
            />
          )}
          {importing && (
            <PricingRuleImport
              spaceId={spaceId}
              onClose={() => setImporting(false)}
              onSaved={refresh}
              onReturnFocus={restoreFocus}
            />
          )}
          {summary.isLoading ? (
            <p role="status" className="py-8 text-sm text-muted-foreground">
              {t("common.loading")}
            </p>
          ) : summary.data?.rules.length === 0 ? (
            <EmptyState
              title={t("modelPricing.rules.empty")}
              description={t("modelPricing.workspace.rulesEmptyHint")}
            />
          ) : (
            summary.data && (
              <div className="space-y-4">
                {ruleGroups.map((group) => {
                  const isGroupExplainOpen =
                    explainTarget?.groupKey === group.key
                  return (
                    <section
                      key={group.key}
                      data-pricing-rule-group
                      data-provider={group.provider}
                      data-model={group.model}
                      className="min-w-0 overflow-hidden rounded-xl border bg-background"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/20 px-4 py-3">
                        <div className="flex min-w-0 flex-wrap items-center gap-2">
                          <h3 className="min-w-0 font-mono text-sm font-medium break-all">
                            {group.provider} / {group.model}
                          </h3>
                          <Badge variant="secondary" className="font-normal">
                            {t("modelPricing.rules.versionCount", {
                              count: group.rules.length,
                            })}
                          </Badge>
                        </div>
                        <Button
                          type="button"
                          size="sm"
                          variant={isGroupExplainOpen ? "secondary" : "outline"}
                          data-pricing-group-explain
                          onClick={() =>
                            isGroupExplainOpen
                              ? setExplainTarget(null)
                              : openExplain(
                                  group.provider,
                                  group.model,
                                  true,
                                  group.key
                                )
                          }
                        >
                          <History className="size-3.5" />
                          {t("modelPricing.explain.inspectHistory")}
                        </Button>
                      </div>
                      {group.externalWinner && (
                        <div
                          data-pricing-external-winner={
                            group.externalWinner.kind
                          }
                          className="space-y-1.5 border-b bg-muted/15 px-4 py-3 text-xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <Badge
                                variant="outline"
                                className={versionStatusBadgeClass(
                                  group.externalWinner.origin === "catalog"
                                    ? "fallback"
                                    : "current"
                                )}
                              >
                                {t(
                                  `modelPricing.explain.versionStatuses.${
                                    group.externalWinner.origin === "catalog"
                                      ? "fallback"
                                      : "current"
                                  }`
                                )}
                              </Badge>
                              <span className="font-medium text-foreground">
                                {t(
                                  "modelPricing.rules.currentEffectiveExternal",
                                  {
                                    source: t(
                                      `modelPricing.explain.sources.${group.externalWinner.kind}`,
                                      {
                                        defaultValue: group.externalWinner.kind,
                                      }
                                    ),
                                  }
                                )}
                              </span>
                            </div>
                            <span className="font-mono text-muted-foreground tabular-nums">
                              {group.externalWinner.effectiveFrom
                                ? formatTimestampWithOffset(
                                    group.externalWinner.effectiveFrom,
                                    locale
                                  )
                                : t(
                                    "modelPricing.explain.noEffectiveDateCatalog"
                                  )}
                            </span>
                          </div>
                          {group.externalWinner.tariff ? (
                            <TariffSummary
                              tariff={group.externalWinner.tariff}
                            />
                          ) : (
                            <RateSummary
                              rates={group.externalWinner.rates}
                              unitTokens={group.externalWinner.unitTokens}
                              preserveUsd
                            />
                          )}
                        </div>
                      )}
                      {group.hasInvalidPriceConfiguration && (
                        <div
                          data-pricing-group-invalid
                          role="status"
                          className="border-b bg-destructive/5 px-4 py-2.5 text-xs text-destructive"
                        >
                          {t(
                            "modelPricing.reasons.invalid_price_configuration"
                          )}
                        </div>
                      )}
                      <div className="overflow-x-auto">
                        <Table>
                          <TableHeader>
                            <TableRow>
                              <TableHead>{t("modelPricing.model")}</TableHead>
                              <TableHead>
                                {t("modelPricing.rules.kind")}
                              </TableHead>
                              <TableHead>
                                {t("modelPricing.workspace.unitPrice")}
                              </TableHead>
                              <TableHead>
                                {t("modelPricing.rules.effectiveInterval")}
                              </TableHead>
                              <TableHead className="text-right">
                                <span className="sr-only">
                                  {t("modelPricing.actions")}
                                </span>
                              </TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {group.versions.map(
                              ({
                                rule,
                                status,
                                effectiveIntervals,
                                overriddenBy,
                                overrideReason,
                                unitTokens,
                              }) => {
                                const overrideLabel = overrideReason
                                  ? overriddenBy
                                    ? overriddenBy.effectiveFrom
                                      ? t(
                                          "modelPricing.explain.overriddenByDated",
                                          {
                                            winner: t(
                                              `modelPricing.explain.sources.${overriddenBy.kind}`,
                                              {
                                                defaultValue: overriddenBy.kind,
                                              }
                                            ),
                                            effectiveFrom:
                                              formatTimestampWithOffset(
                                                overriddenBy.effectiveFrom,
                                                locale
                                              ),
                                            reason: t(
                                              `modelPricing.explain.overrideReasons.${overrideReason}`,
                                              { defaultValue: overrideReason }
                                            ),
                                          }
                                        )
                                      : t(
                                          "modelPricing.explain.overriddenByUndated",
                                          {
                                            winner: t(
                                              `modelPricing.explain.sources.${overriddenBy.kind}`,
                                              {
                                                defaultValue: overriddenBy.kind,
                                              }
                                            ),
                                            reason: t(
                                              `modelPricing.explain.overrideReasons.${overrideReason}`,
                                              { defaultValue: overrideReason }
                                            ),
                                          }
                                        )
                                    : t(
                                        `modelPricing.explain.overrideReasons.${overrideReason}`,
                                        { defaultValue: overrideReason }
                                      )
                                  : null
                                return (
                                  <TableRow
                                    key={rule.uuid}
                                    data-rule-version-status={status}
                                  >
                                    <TableCell className="max-w-80 min-w-40 py-3 whitespace-normal">
                                      <div className="flex flex-wrap items-center gap-2">
                                        <p className="font-medium break-all">
                                          {rule.model}
                                        </p>
                                        <Badge
                                          variant="outline"
                                          className={versionStatusBadgeClass(
                                            status
                                          )}
                                        >
                                          {t(
                                            `modelPricing.explain.versionStatuses.${status}`
                                          )}
                                        </Badge>
                                      </div>
                                      <p className="mt-1 text-xs break-all text-muted-foreground">
                                        {rule.provider}
                                      </p>
                                      {rule.catalogModel && (
                                        <p className="mt-2 text-xs break-all text-muted-foreground">
                                          {t(
                                            "modelPricing.rule.selectedCatalog"
                                          )}
                                          : {rule.catalogProvider} /{" "}
                                          {rule.catalogModel}
                                        </p>
                                      )}
                                    </TableCell>
                                    <TableCell className="text-xs whitespace-nowrap">
                                      {t(`modelPricing.kinds.${rule.kind}`)}
                                    </TableCell>
                                    <TableCell className="min-w-48">
                                      {rule.tariff ? (
                                        <TariffSummary tariff={rule.tariff} />
                                      ) : rule.kind === "subscription" ? (
                                        <span className="text-muted-foreground">
                                          —
                                        </span>
                                      ) : (
                                        <RateSummary
                                          rates={rule.rates}
                                          unitTokens={unitTokens}
                                          preserveUsd
                                        />
                                      )}
                                    </TableCell>
                                    <TableCell className="min-w-52 py-3 text-xs whitespace-normal">
                                      {effectiveIntervals.length > 0 ? (
                                        <div className="space-y-1 font-mono tabular-nums">
                                          {effectiveIntervals.map(
                                            (interval, idx) => (
                                              <p
                                                key={`${interval.start ?? "s"}-${interval.end ?? "e"}-${idx}`}
                                              >
                                                {formatHalfOpenInterval(
                                                  interval.start,
                                                  interval.end,
                                                  locale,
                                                  {
                                                    openStart: t(
                                                      "modelPricing.explain.openStart"
                                                    ),
                                                    openEnd: t(
                                                      "modelPricing.explain.openEnd"
                                                    ),
                                                  }
                                                )}
                                              </p>
                                            )
                                          )}
                                        </div>
                                      ) : (
                                        <p className="font-mono tabular-nums">
                                          {formatTimestampWithOffset(
                                            rule.effectiveFrom,
                                            locale
                                          )}
                                        </p>
                                      )}
                                      {overrideLabel ? (
                                        <p className="mt-1 text-muted-foreground">
                                          {overrideLabel}
                                        </p>
                                      ) : effectiveIntervals.length === 0 ? (
                                        <p className="mt-1 text-muted-foreground">
                                          {t(
                                            "modelPricing.rules.shadowedFromStart"
                                          )}
                                        </p>
                                      ) : null}
                                    </TableCell>
                                    <TableCell className="text-right">
                                      <Button
                                        variant="ghost"
                                        size="icon"
                                        aria-label={t(
                                          "modelPricing.rules.deleteLabel",
                                          {
                                            model: rule.model,
                                          }
                                        )}
                                        disabled={!canManage}
                                        onClick={() => {
                                          remove.reset()
                                          rememberFocus()
                                          setDeleting(rule)
                                        }}
                                      >
                                        <Trash2 className="size-4" />
                                      </Button>
                                    </TableCell>
                                  </TableRow>
                                )
                              }
                            )}
                          </TableBody>
                        </Table>
                      </div>
                      {isGroupExplainOpen && explainTarget && (
                        <div className="border-t bg-muted/10 p-4">
                          <PricingExplainPanel
                            key={explainTarget.requestKey}
                            spaceId={spaceId}
                            initialProvider={explainTarget.provider}
                            initialModel={explainTarget.model}
                            autoSubmit={explainTarget.autoSubmit}
                            scrollIntoViewOnMount
                            onClose={() => setExplainTarget(null)}
                          />
                        </div>
                      )}
                    </section>
                  )
                })}
              </div>
            )
          )}
        </section>
      )}
      {settings && (
        <PricingSettingsDialog
          spaceId={spaceId}
          catalog={summary.data?.catalog}
          canManage={canManage}
          syncSource={syncSource}
          onSourceChange={setSyncSource}
          syncPending={sync.isPending}
          syncError={sync.isError}
          onSync={() => sync.mutate(syncSource)}
          onClose={() => setSettings(false)}
        />
      )}
      {resolver && (
        <PricingModelResolver
          key={JSON.stringify([spaceId, resolver.provider, resolver.model])}
          spaceId={spaceId}
          identity={resolver}
          coverage={resolver.coverage}
          canManage={canManage}
          onClose={() => setResolver(null)}
          onDraft={openDraft}
          onReturnFocus={() => {
            if (!openingRule.current) restoreFocus()
          }}
        />
      )}
      {draft && (
        <PricingRuleForm
          spaceId={spaceId}
          draft={draft}
          onClose={() => setDraft(null)}
          onSaved={refresh}
          onReturnFocus={restoreFocus}
        />
      )}
      {deleting && (
        <Dialog
          open
          onOpenChange={(open) => {
            if (!open && !remove.isPending) setDeleting(null)
          }}
        >
          <DialogContent
            size="compact"
            onCloseAutoFocus={(event) => {
              event.preventDefault()
              restoreFocus()
            }}
          >
            <DialogTitle>{t("modelPricing.rules.deleteTitle")}</DialogTitle>
            <DialogDescription>
              {t("modelPricing.rules.deleteDescription")}
            </DialogDescription>
            <p className="text-sm font-medium break-all">
              {deleting.provider} / {deleting.model}
            </p>
            {remove.isError && (
              <p role="alert" className="text-sm text-destructive">
                {t("modelPricing.rules.deleteError")}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                disabled={remove.isPending}
                onClick={() => setDeleting(null)}
              >
                {t("common.cancel")}
              </Button>
              <Button
                variant="destructive"
                disabled={remove.isPending}
                onClick={() => remove.mutate(deleting.uuid)}
              >
                {t("modelPricing.rules.delete")}
              </Button>
            </div>
          </DialogContent>
        </Dialog>
      )}
    </div>
  )
}

function EmptyState({
  title,
  description,
  action,
  onAction,
}: {
  title: string
  description?: string
  action?: string
  onAction?: () => void
}) {
  return (
    <div className="space-y-2 rounded-lg border border-dashed px-6 py-10 text-center">
      <h3 className="text-sm font-medium">{title}</h3>
      {description && (
        <p className="mx-auto max-w-prose text-sm leading-relaxed text-muted-foreground">
          {description}
        </p>
      )}
      {action && (
        <Button className="mt-2" variant="outline" size="sm" onClick={onAction}>
          {action}
        </Button>
      )}
    </div>
  )
}
function ErrorState({
  label,
  hint,
  retry,
}: {
  label: string
  hint?: string
  retry?: () => void
}) {
  const { t } = useTranslation()
  return (
    <div
      role="alert"
      className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive/20 bg-destructive/5 p-4"
    >
      <div className="space-y-1">
        <p className="text-sm">{label}</p>
        {hint ? <p className="text-xs text-muted-foreground">{hint}</p> : null}
      </div>
      {retry ? (
        <Button size="sm" variant="outline" onClick={retry}>
          {t("common.retry")}
        </Button>
      ) : null}
    </div>
  )
}
