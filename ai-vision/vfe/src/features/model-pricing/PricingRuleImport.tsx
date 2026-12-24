import { useState } from "react"
import { useTranslation } from "react-i18next"
import { Button } from "@/components/ui/button"
import { Dialog, DialogDescription, DialogTitle } from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { importPricingRules } from "./api"
import type { PricingRule, PricingTariff } from "./types"

export function TariffSummary({ tariff }: { tariff: PricingTariff }) {
  const { t } = useTranslation()
  return (
    <div className="space-y-1 text-xs">
      <div>
        {tariff.currency} ·{" "}
        {t("modelPricing.tariff.discount", { value: tariff.discount })}
      </div>
      {Object.entries(tariff.rates).map(([meter, rate]) => (
        <div key={meter} className="break-all">
          {t(`modelPricing.tariff.meters.${meter}`, { defaultValue: meter })}:{" "}
          {rate.price} / {rate.per}
        </div>
      ))}
      <div className="text-muted-foreground">
        {t("modelPricing.tariff.conversion", {
          value: tariff.usdPerCurrencyUnit,
        })}
      </div>
      {tariff.overrides.length > 0 && (
        <details>
          <summary className="cursor-pointer">
            {t("modelPricing.tariff.overrides", {
              count: tariff.overrides.length,
            })}
          </summary>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap">
            {JSON.stringify(tariff.overrides, null, 2)}
          </pre>
        </details>
      )}
    </div>
  )
}

export function PricingRuleImport({
  spaceId,
  onClose,
  onSaved,
  onReturnFocus,
}: {
  spaceId: string
  onClose: () => void
  onSaved: () => Promise<void>
  onReturnFocus: () => void
}) {
  const { t } = useTranslation()
  const [format, setFormat] = useState<"json" | "yaml">("json")
  const [document, setDocument] = useState("")
  const [preview, setPreview] = useState<PricingRule[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const loadFile = async (file: File | undefined) => {
    if (!file) return
    setPreview(null)
    setError("")
    if (file.size > 1024 * 1024) {
      setError(t("modelPricing.import.fileLimit"))
      return
    }
    setBusy(true)
    try {
      setDocument(await file.text())
      setFormat(/\.ya?ml$/i.test(file.name) ? "yaml" : "json")
    } catch {
      setError(t("modelPricing.import.error"))
    } finally {
      setBusy(false)
    }
  }
  const loadExample = () => {
    setFormat("json")
    setPreview(null)
    setError("")
    setDocument(
      JSON.stringify(
        {
          rules: [
            {
              provider: "example-supplier",
              model: "example-image-model",
              kind: "manual",
              effectiveFrom: new Date().toISOString(),
              tariff: {
                currency: "CNY",
                usdPerCurrencyUnit: "0.125",
                discount: "0.8",
                rates: { images: { price: "1.25", per: "1" } },
              },
            },
          ],
        },
        null,
        2
      )
    )
  }
  const submit = async (dryRun: boolean) => {
    setBusy(true)
    setError("")
    try {
      const catalogSnapshot = preview?.find(
        (rule) => rule.catalogSnapshot
      )?.catalogSnapshot
      const result = await importPricingRules(spaceId, {
        format,
        document,
        preview: dryRun,
        ...(!dryRun && catalogSnapshot ? { catalogSnapshot } : {}),
      })
      if (dryRun) {
        setPreview(result.rules)
      } else {
        await onSaved()
        onClose()
      }
    } catch (err) {
      setPreview(null)
      setError(
        err instanceof Error ? err.message : t("modelPricing.import.error")
      )
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busy) onClose()
      }}
    >
      <DialogContent
        size="form"
        className="min-w-0 overflow-y-auto [overflow-wrap:anywhere]"
        showCloseButton={!busy}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          onReturnFocus()
        }}
      >
        <DialogTitle>{t("modelPricing.import.title")}</DialogTitle>
        <DialogDescription>
          {t("modelPricing.import.description")}
        </DialogDescription>
        <div className="flex flex-wrap items-end gap-2">
          <label className="flex min-w-0 flex-1 flex-col gap-1 text-sm">
            {t("modelPricing.import.file")}
            <input
              type="file"
              accept=".json,.yaml,.yml"
              disabled={busy}
              className="w-full min-w-0 text-xs"
              onChange={(event) => {
                void loadFile(event.target.files?.[0])
                event.target.value = ""
              }}
            />
          </label>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={loadExample}
          >
            {t("modelPricing.import.example")}
          </Button>
        </div>
        <label className="space-y-1 text-sm">
          {t("modelPricing.import.format")}
          <select
            value={format}
            disabled={busy}
            className="block h-9 rounded-md border bg-background px-3"
            onChange={(event) => {
              setFormat(event.target.value as "json" | "yaml")
              setPreview(null)
              setError("")
            }}
          >
            <option value="json">JSON</option>
            <option value="yaml">YAML</option>
          </select>
        </label>
        <label className="space-y-1 text-sm">
          {t("modelPricing.import.document")}
          <textarea
            value={document}
            disabled={busy}
            maxLength={1024 * 1024}
            className="block min-h-40 w-full rounded-md border bg-background p-2 font-mono text-xs"
            placeholder={'{"rules": []}'}
            onChange={(event) => {
              setDocument(event.target.value)
              setPreview(null)
              setError("")
            }}
          />
        </label>
        {preview && (
          <div className="max-h-60 space-y-2 overflow-auto rounded-md border p-3">
            <p className="text-sm font-medium">
              {t("modelPricing.import.validated", { count: preview.length })}
            </p>
            {preview.map((rule) => (
              <div key={rule.uuid} className="border-t pt-2 text-xs">
                <p className="font-medium break-all">
                  {rule.provider} / {rule.model}
                </p>
                <p>{rule.effectiveFrom}</p>
                {rule.tariff ? (
                  <TariffSummary tariff={rule.tariff} />
                ) : (
                  <pre className="whitespace-pre-wrap">
                    {JSON.stringify(rule.rates)}
                  </pre>
                )}
              </div>
            ))}
          </div>
        )}
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <div className="flex flex-wrap justify-end gap-2">
          <Button
            variant="outline"
            disabled={busy || !document.trim()}
            onClick={() => void submit(true)}
          >
            {t("modelPricing.import.preview")}
          </Button>
          <Button
            disabled={busy || !preview?.length}
            onClick={() => void submit(false)}
          >
            {t("modelPricing.import.commit")}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
