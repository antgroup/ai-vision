import { useTranslation } from "react-i18next"
import { useMemo } from "react"
import { useLocation, useSearchParams } from "react-router-dom"

import { Skeleton } from "@/components/ui/skeleton"
import { SignedLinkMessage } from "@/components/traces/shared/SignedLinkMessage"
import {
  isInvalidSignedLinkError,
  useSignedLinkQuery,
} from "@/components/traces/shared/signedLink"
import { TraceLinkShell } from "@/components/traces/shared/TraceLinkShell"
import { ObservationDetailPanel } from "@/components/traces-lf"
import type { DisplayExchangeRates } from "@/features/model-pricing/currency"
import type {
  LangfuseObservationDetail,
  LangfuseTraceDetail,
} from "@/agents/types/langfuse"

type ApiResponse<T> =
  | { code: 0; message?: string; data: T }
  | { code: number; message?: string; data?: unknown }

type ObservationLinkDetailResponse = {
  trace: LangfuseTraceDetail
  observation: LangfuseObservationDetail
  selected_observation_id: string
  agent_product?: string
  space_id: string
  exchange_rates?: DisplayExchangeRates | null
}

function isSuccess<T>(
  response: ApiResponse<T> | undefined
): response is { code: 0; message?: string; data: T } {
  return !!response && response.code === 0
}

function ObservationLinkLoading({ embedded }: { embedded: boolean }) {
  return (
    <TraceLinkShell showBrand={!embedded}>
      <div className="flex h-full flex-col gap-3 p-4">
        <Skeleton className="h-6 w-1/2" />
        <Skeleton className="h-4 w-1/3" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-24 w-full" />
      </div>
    </TraceLinkShell>
  )
}

export default function ObservationLinkPage() {
  return <ObservationLinkVisit key={useLocation().key} />
}

function ObservationLinkVisit() {
  const { t } = useTranslation()
  const [searchParams] = useSearchParams()
  const payload = searchParams.get("payload") || ""
  const sig = searchParams.get("sig") || ""
  const embedded = searchParams.get("embed") === "1"

  const queryString = useMemo(() => {
    const params = new URLSearchParams()
    if (payload) params.set("payload", payload)
    if (sig) params.set("sig", sig)
    return params.toString()
  }, [payload, sig])

  const { data, error, isLoading, refetch } = useSignedLinkQuery<
    ApiResponse<ObservationLinkDetailResponse>
  >(payload && sig ? `/observation-link/detail?${queryString}` : null)

  const detail = isSuccess<ObservationLinkDetailResponse>(data)
    ? data.data
    : null

  if (!payload || !sig) {
    return (
      <SignedLinkMessage
        title={t("linkPage.invalidTitle")}
        message={t("linkPage.missingSignature")}
      />
    )
  }

  if (isLoading) {
    return <ObservationLinkLoading embedded={embedded} />
  }

  if (!detail) {
    const invalid = isInvalidSignedLinkError(error)
    return (
      <SignedLinkMessage
        title={t("linkPage.failedTitle")}
        message={t(
          invalid ? "linkPage.invalidDescription" : "linkPage.retryDescription"
        )}
        onRetry={invalid ? undefined : () => void refetch()}
      />
    )
  }

  return (
    <TraceLinkShell
      showBrand={!embedded}
      exchangeRates={detail.exchange_rates ?? null}
    >
      <ObservationDetailPanel
        observationId={detail.selected_observation_id}
        traceId={detail.trace.id}
        spaceId={detail.space_id}
        agentProduct={detail.agent_product || undefined}
        desensitized={false}
        preloadedDetail={detail.observation}
      />
    </TraceLinkShell>
  )
}
