import { api, ApiBusinessError, throwOnApiError } from "@/lib/api"
import { scheduleNativeQuery } from "@/components/traces-otel/nativeQueryScheduler"
import type {
  CatalogStatus,
  ModelPricingExplain,
  PricingCandidate,
  PricingInventory,
  PricingRule,
  PricingRuleDeletePreview,
  PricingRuleInput,
  PricingSummary,
  PricingSyncSource,
} from "./types"

export const PRICING_PREVIEW_TOKEN_HEADER = "X-Pricing-Preview-Token"

interface Envelope<T> {
  code: number
  message: string
  data: T
}
const base = (spaceId: string) =>
  `/spaces/${encodeURIComponent(spaceId)}/model-pricing`
export async function getModelPricing(
  spaceId: string
): Promise<PricingSummary> {
  return throwOnApiError(await api.get<Envelope<PricingSummary>>(base(spaceId)))
    .data
}
export async function searchPricingCatalog(
  spaceId: string,
  filters: {
    provider?: string
    model?: string
    q?: string
    reference?: boolean
  }
) {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(filters))
    if (value) params.set(key, String(value))
  return throwOnApiError(
    await api.get<
      Envelope<{
        catalog: CatalogStatus
        candidates: PricingCandidate[]
        warnings: string[]
      }>
    >(`${base(spaceId)}/catalog?${params}`)
  ).data
}
export async function syncPricingCatalog(
  spaceId: string,
  source: PricingSyncSource = "auto"
) {
  return throwOnApiError(
    await api.post<Envelope<unknown>>(`${base(spaceId)}/sync`, { source })
  ).data
}
export function isPricingRuleConflict(error: unknown): boolean {
  return (
    error instanceof ApiBusinessError &&
    typeof error.data === "object" &&
    error.data !== null &&
    "error_key" in error.data &&
    error.data.error_key === "PRICING_RULE_CONFLICT"
  )
}

export async function createPricingRule(
  spaceId: string,
  input: PricingRuleInput
) {
  return throwOnApiError(
    await api.post<Envelope<PricingRule>>(`${base(spaceId)}/rules`, input)
  ).data
}
export async function importPricingRules(
  spaceId: string,
  input: {
    format: "json" | "yaml"
    document: string
    preview: boolean
    catalogSnapshot?: string
  }
) {
  return throwOnApiError(
    await api.post<
      Envelope<{ count: number; preview: boolean; rules: PricingRule[] }>
    >(`${base(spaceId)}/rules/import`, input)
  ).data
}
function errorDataKey(error: unknown): string | null {
  if (
    error instanceof ApiBusinessError &&
    typeof error.data === "object" &&
    error.data !== null &&
    "error_key" in error.data &&
    typeof error.data.error_key === "string"
  ) {
    return error.data.error_key
  }
  return null
}

export function isPricingPreviewStale(error: unknown): boolean {
  return (
    error instanceof ApiBusinessError &&
    error.statusCode === 409 &&
    errorDataKey(error) === "PRICING_PREVIEW_STALE"
  )
}

export function isPricingAgentNotFound(error: unknown): boolean {
  return (
    error instanceof ApiBusinessError &&
    error.statusCode === 404 &&
    errorDataKey(error) === "AGENT_NOT_FOUND"
  )
}

export function isPricingRuleNotFound(error: unknown): boolean {
  if (isPricingAgentNotFound(error)) return false
  if (error instanceof ApiBusinessError && error.statusCode === 404) return true
  return (
    error instanceof Error &&
    "statusCode" in error &&
    (error as { statusCode?: unknown }).statusCode === 404
  )
}

export async function getPricingRuleDeletePreview(
  spaceId: string,
  ruleId: string,
  params: { from: string; to: string; agent_uuid?: string },
  signal?: AbortSignal
): Promise<PricingRuleDeletePreview> {
  const query = new URLSearchParams()
  query.set("from", params.from)
  query.set("to", params.to)
  if (params.agent_uuid) query.set("agent_uuid", params.agent_uuid)
  return throwOnApiError(
    await scheduleNativeQuery(
      () =>
        api.get<Envelope<PricingRuleDeletePreview>>(
          `${base(spaceId)}/rules/${encodeURIComponent(ruleId)}/delete-preview?${query}`,
          { signal }
        ),
      signal
    )
  ).data
}

export async function deletePricingRule(
  spaceId: string,
  uuid: string,
  previewToken: string
) {
  const token = previewToken.trim()
  if (!token) {
    throw new Error("A pricing delete preview token is required.")
  }
  throwOnApiError(
    await api.delete<Envelope<unknown>>(
      `${base(spaceId)}/rules/${encodeURIComponent(uuid)}`,
      { headers: { [PRICING_PREVIEW_TOKEN_HEADER]: token } }
    )
  )
}

export const inventoryRetry = {
  retry: (failureCount: number, error: Error) =>
    failureCount === 0 &&
    error instanceof ApiBusinessError &&
    error.statusCode === 429 &&
    error.code === 3037 &&
    inventoryRetryDelay(error) <= 30_000,
  retryDelay: (_attempt: number, error: Error) => inventoryRetryDelay(error),
}

function inventoryRetryDelay(error: Error) {
  const header =
    error instanceof ApiBusinessError ? error.retryAfter?.trim() : undefined
  if (!header) return 1000
  if (/^\d+$/.test(header)) return Number(header) * 1000
  const date = Date.parse(header)
  return Number.isFinite(date) ? Math.max(0, date - Date.now()) : 1000
}

export async function getPricingInventory(
  spaceId: string,
  window: {
    from: string
    to: string
    agent_product?: string
    agent_uuid?: string
  },
  signal?: AbortSignal
): Promise<PricingInventory> {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(window))
    if (value) params.set(key, String(value))
  const data = throwOnApiError(
    await scheduleNativeQuery(
      () =>
        api.get<Envelope<PricingInventory>>(
          `${base(spaceId)}/inventory?${params}`
        ),
      signal
    )
  ).data
  if (data.complete !== true || data.provider !== "signoz")
    throw new Error("Incomplete native pricing inventory")
  return data
}

export interface ExplainModelPricingParams {
  provider: string
  model: string
  at?: string
  billingMode?: "pay_as_you_go" | "subscription"
  responseModel?: string
}

export async function explainModelPricing(
  spaceId: string,
  params: ExplainModelPricingParams,
  signal?: AbortSignal
): Promise<ModelPricingExplain> {
  const query = new URLSearchParams()
  query.set("provider", params.provider)
  query.set("model", params.model)
  if (params.at) query.set("at", params.at)
  if (params.billingMode) query.set("billingMode", params.billingMode)
  if (params.responseModel) query.set("responseModel", params.responseModel)
  return throwOnApiError(
    await api.get<Envelope<ModelPricingExplain>>(
      `${base(spaceId)}/explain?${query}`,
      { signal }
    )
  ).data
}
