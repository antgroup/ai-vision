import { Copy } from "lucide-react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"

import { Button } from "@/components/ui/button"
import { writeClipboardText } from "@/lib/clipboard"

import { useOnboardingPublicUrl } from "./useOnboarding"

export function ApplicationConnectionDetails({
  spaceId,
  agentUuid,
  includeOtlpEndpoint = false,
}: {
  spaceId: string
  agentUuid?: string
  includeOtlpEndpoint?: boolean
}) {
  const { t } = useTranslation()
  const deploymentUrl = useOnboardingPublicUrl()
  const fields = [
    { label: t("agentAccess.connection.agentUuid"), value: agentUuid },
    { label: t("agentAccess.connection.spaceUuid"), value: spaceId },
    {
      label: t("agentAccess.connection.baseUrl"),
      value: deploymentUrl.data,
      empty: deploymentUrl.isPending ? t("common.loading") : undefined,
    },
    ...(includeOtlpEndpoint
      ? [
          {
            label: t("agentAccess.connection.otlpEndpoint"),
            value: deploymentUrl.data
              ? `${deploymentUrl.data.replace(/\/$/, "")}/api/public/otel`
              : undefined,
            empty: deploymentUrl.isPending ? t("common.loading") : undefined,
          },
        ]
      : []),
  ]

  async function copy(value: string) {
    try {
      await writeClipboardText(value)
      toast.success(t("common.copied"))
    } catch {
      toast.error(t("common.copyFailed"))
    }
  }

  return (
    <div className="rounded-xl border border-border bg-muted/25 p-4">
      <dl className="grid gap-4 sm:grid-cols-2">
        {fields.map(({ label, value, empty }) => {
          const copyLabel = t("agentAccess.connection.copyField", {
            field: label,
          })
          return (
            <div key={label} className="min-w-0 sm:last:col-span-2">
              <dt className="text-xs text-muted-foreground">{label}</dt>
              <dd className="flex min-h-7 items-start gap-1">
                {value ? (
                  <>
                    <code className="min-w-0 pt-1 text-xs leading-5 wrap-anywhere">
                      {value}
                    </code>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      className="size-7 shrink-0 text-muted-foreground"
                      aria-label={copyLabel}
                      title={copyLabel}
                      onClick={() => void copy(value)}
                    >
                      <Copy className="size-3.5" aria-hidden="true" />
                    </Button>
                  </>
                ) : (
                  <span className="pt-1 text-xs text-muted-foreground">
                    {empty ?? t("agentAccess.connection.notAvailable")}
                  </span>
                )}
              </dd>
            </div>
          )
        })}
      </dl>
    </div>
  )
}
