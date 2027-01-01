import { useEffect, useId, useMemo, useRef, useState } from "react"
import { ArrowLeft, ArrowUpRight, Info, ShieldCheck } from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  buildPilotCapturePreviewConfig,
  buildPilotSetupWizardUrl,
  getPilotCaptureVisibleFields,
  PILOT_CAPTURE_SIMULATED_TASK,
} from "./pilotCapturePreviewData"

export function PilotCapturePreview({
  spaceId,
  onBack,
  onClose,
  onOpenSetupWizard,
}: {
  spaceId: string
  onBack: () => void
  onClose: () => void
  onOpenSetupWizard: () => void
}) {
  const { t } = useTranslation()
  const toggleId = useId()
  const toggleRef = useRef<HTMLInputElement>(null)
  const [captureMessageContent, setCaptureMessageContent] = useState(false)

  useEffect(() => {
    toggleRef.current?.focus()
  }, [])

  const configPreview = useMemo(
    () => buildPilotCapturePreviewConfig(captureMessageContent),
    [captureMessageContent]
  )
  const visibleFields = useMemo(
    () => getPilotCaptureVisibleFields(captureMessageContent),
    [captureMessageContent]
  )
  const setupWizardUrl = useMemo(
    () => buildPilotSetupWizardUrl(spaceId),
    [spaceId]
  )

  return (
    <>
      <DialogHeader className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <DialogTitle>{t("productGuide.demo.pilotCapture.title")}</DialogTitle>
          <Badge
            variant="secondary"
            data-testid="pilot-capture-simulated-badge"
          >
            {t("productGuide.demo.pilotCapture.simulatedBadge")}
          </Badge>
          <Badge variant="outline">
            {PILOT_CAPTURE_SIMULATED_TASK.clientName} · LoongSuite Pilot
          </Badge>
        </div>
        <DialogDescription>
          {t("productGuide.demo.pilotCapture.description")}
        </DialogDescription>
      </DialogHeader>

      <div
        className="min-h-0 space-y-4 overflow-y-auto overscroll-contain p-1"
        data-testid="pilot-capture-preview"
      >
        <label
          htmlFor={toggleId}
          className="flex cursor-pointer items-start gap-3 rounded-lg border bg-card p-3 text-sm transition-colors focus-within:ring-[3px] focus-within:ring-ring/50 hover:bg-muted/40"
        >
          <input
            ref={toggleRef}
            id={toggleId}
            type="checkbox"
            className="mt-0.5 size-4 shrink-0 cursor-pointer accent-primary"
            checked={captureMessageContent}
            onChange={(event) => setCaptureMessageContent(event.target.checked)}
          />
          <span className="min-w-0 flex-1 space-y-1">
            <span className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-foreground">
                {t("productGuide.demo.pilotCapture.toggleLabel")}
              </span>
              <Badge
                variant={captureMessageContent ? "default" : "secondary"}
                data-testid="pilot-capture-state-badge"
              >
                {t(
                  captureMessageContent
                    ? "productGuide.demo.pilotCapture.stateOn"
                    : "productGuide.demo.pilotCapture.stateOff"
                )}
              </Badge>
            </span>
            <span className="block text-xs leading-relaxed text-muted-foreground">
              {t("productGuide.demo.pilotCapture.toggleHelp")}
            </span>
          </span>
        </label>

        <section
          className="space-y-3 rounded-lg border bg-card p-3.5"
          aria-labelledby={`${toggleId}-task-heading`}
          data-testid="pilot-capture-task-preview"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3
              id={`${toggleId}-task-heading`}
              className="text-sm font-medium text-foreground"
            >
              {t("productGuide.demo.pilotCapture.taskHeading")}
            </h3>
            <span className="text-xs text-muted-foreground">
              {t("productGuide.demo.pilotCapture.taskSimulatedLabel")}
            </span>
          </div>

          <dl className="grid grid-cols-1 gap-2 rounded-md border bg-muted/40 p-2.5 text-xs sm:grid-cols-3">
            <div className="min-w-0 space-y-0.5">
              <dt className="text-muted-foreground">
                {t("productGuide.demo.pilotCapture.fields.toolName")}
              </dt>
              <dd className="font-mono font-medium text-foreground">
                <code>{visibleFields.toolName}</code>
              </dd>
            </div>
            <div className="min-w-0 space-y-0.5">
              <dt className="text-muted-foreground">
                {t("productGuide.demo.pilotCapture.fields.duration")}
              </dt>
              <dd className="font-mono font-medium text-foreground">
                {t("productGuide.demo.pilotCapture.durationMs", {
                  ms: visibleFields.durationMs,
                })}
              </dd>
            </div>
            <div className="min-w-0 space-y-0.5">
              <dt className="text-muted-foreground">
                {t("productGuide.demo.pilotCapture.fields.status")}
              </dt>
              <dd className="flex items-center gap-1.5 font-medium text-emerald-700 dark:text-emerald-400">
                <span
                  className="inline-block size-2 rounded-full bg-current"
                  aria-hidden="true"
                />
                <span>{t("productGuide.demo.pilotCapture.statusOk")}</span>
              </dd>
            </div>
          </dl>

          {visibleFields.includeQuestionAndAnswer ? (
            <div
              className="space-y-2.5"
              data-testid="pilot-capture-content-fields"
            >
              <div className="space-y-1 rounded-md border bg-muted/25 p-2.5 text-xs">
                <p className="font-medium text-muted-foreground">
                  {t("productGuide.demo.pilotCapture.fields.question")}
                </p>
                <p className="leading-relaxed text-foreground">
                  {t("productGuide.demo.pilotCapture.sample.question")}
                </p>
              </div>

              <div className="grid gap-2.5 sm:grid-cols-2">
                <div className="min-w-0 space-y-1 rounded-md border bg-muted/25 p-2.5 text-xs">
                  <p className="font-medium text-muted-foreground">
                    {t("productGuide.demo.pilotCapture.fields.toolArguments")}
                  </p>
                  <pre className="overflow-x-auto rounded bg-muted p-2 font-mono text-[11px] leading-relaxed wrap-anywhere whitespace-pre-wrap text-foreground">
                    <code>{visibleFields.toolArgumentsJson}</code>
                  </pre>
                </div>
                <div className="min-w-0 space-y-1 rounded-md border bg-muted/25 p-2.5 text-xs">
                  <p className="font-medium text-muted-foreground">
                    {t("productGuide.demo.pilotCapture.fields.toolResult")}
                  </p>
                  <pre className="overflow-x-auto rounded bg-muted p-2 font-mono text-[11px] leading-relaxed wrap-anywhere whitespace-pre-wrap text-foreground">
                    <code>{visibleFields.toolResultJson}</code>
                  </pre>
                </div>
              </div>

              <div className="space-y-1 rounded-md border bg-muted/25 p-2.5 text-xs">
                <p className="font-medium text-muted-foreground">
                  {t("productGuide.demo.pilotCapture.fields.answer")}
                </p>
                <p className="leading-relaxed text-foreground">
                  {t("productGuide.demo.pilotCapture.sample.answer")}
                </p>
              </div>
            </div>
          ) : (
            <p
              className="rounded-md border border-dashed bg-muted/30 p-3 text-xs leading-relaxed text-muted-foreground"
              data-testid="pilot-capture-omitted-notice"
            >
              {t("productGuide.demo.pilotCapture.omittedNotice")}
            </p>
          )}
        </section>

        <section
          className="space-y-2.5 rounded-lg border bg-card p-3.5"
          aria-labelledby={`${toggleId}-config-heading`}
          data-testid="pilot-capture-config-preview"
        >
          <div className="space-y-0.5">
            <h3
              id={`${toggleId}-config-heading`}
              className="text-sm font-medium text-foreground"
            >
              {t("productGuide.demo.pilotCapture.configHeading")}
            </h3>
            <p className="text-xs leading-relaxed text-muted-foreground">
              {t("productGuide.demo.pilotCapture.configDescription")}
            </p>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div
              className="min-w-0 space-y-1.5"
              data-testid="pilot-capture-client-config"
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                <span className="font-medium text-foreground">
                  {t("productGuide.demo.pilotCapture.clientConfigTitle")}
                </span>
                <Badge
                  variant={
                    configPreview.clientCaptureMessageContent
                      ? "default"
                      : "secondary"
                  }
                  className="font-mono text-[11px]"
                >
                  captureMessageContent:{" "}
                  {String(configPreview.clientCaptureMessageContent)}
                </Badge>
              </div>
              <pre className="overflow-x-auto rounded-md border bg-muted p-2.5 font-mono text-[11px] leading-relaxed wrap-anywhere whitespace-pre-wrap text-foreground">
                <code>{configPreview.clientConfigJson}</code>
              </pre>
            </div>

            <div
              className="min-w-0 space-y-1.5"
              data-testid="pilot-capture-otlp-config"
            >
              <div className="flex flex-wrap items-center justify-between gap-1.5 text-xs">
                <span className="font-medium text-foreground">
                  {t("productGuide.demo.pilotCapture.otlpConfigTitle")}
                </span>
                <Badge
                  variant={
                    configPreview.otlpCaptureMessageContent
                      ? "default"
                      : "secondary"
                  }
                  className="font-mono text-[11px]"
                >
                  captureMessageContent:{" "}
                  {String(configPreview.otlpCaptureMessageContent)}
                </Badge>
              </div>
              <pre className="overflow-x-auto rounded-md border bg-muted p-2.5 font-mono text-[11px] leading-relaxed wrap-anywhere whitespace-pre-wrap text-foreground">
                <code>{configPreview.otlpConfigJson}</code>
              </pre>
            </div>
          </div>

          <details className="text-xs">
            <summary className="w-fit cursor-pointer text-muted-foreground hover:text-foreground">
              {t("productGuide.demo.pilotCapture.fullConfigSummary")}
            </summary>
            <pre className="mt-2 max-h-48 overflow-auto rounded-md border bg-muted p-2.5 font-mono text-[11px] leading-relaxed wrap-anywhere whitespace-pre-wrap text-foreground">
              <code>{configPreview.fullConfigJson}</code>
            </pre>
          </details>
        </section>

        <section
          className="space-y-2 rounded-lg border bg-muted/35 p-3.5 text-xs leading-relaxed"
          aria-labelledby={`${toggleId}-verify-heading`}
          data-testid="pilot-capture-verification-note"
        >
          <div className="flex items-center gap-1.5 font-medium text-foreground">
            <Info className="size-3.5 shrink-0" aria-hidden="true" />
            <h3 id={`${toggleId}-verify-heading`}>
              {t("productGuide.demo.pilotCapture.verifyHeading")}
            </h3>
          </div>
          <p className="text-muted-foreground">
            {t("productGuide.demo.pilotCapture.verifySteps")}
          </p>
          <p className="text-muted-foreground">
            {t("productGuide.demo.pilotCapture.verifyCaveat")}
          </p>
          <p className="flex items-start gap-1.5 text-muted-foreground">
            <ShieldCheck
              className="mt-0.5 size-3.5 shrink-0 text-foreground"
              aria-hidden="true"
            />
            <span>{t("productGuide.demo.pilotCapture.safetyNote")}</span>
          </p>
        </section>
      </div>

      <DialogFooter className="flex-row flex-wrap items-center justify-between gap-2 sm:justify-between">
        <Button type="button" variant="ghost" onClick={onBack}>
          <ArrowLeft className="size-4" aria-hidden="true" />
          {t("productGuide.demo.pilotCapture.back")}
        </Button>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <Button type="button" variant="outline" onClick={onClose}>
            {t("common.close")}
          </Button>
          <Button asChild>
            <Link to={setupWizardUrl} onClick={onOpenSetupWizard}>
              {t("productGuide.demo.pilotCapture.openSetupWizard")}
              <ArrowUpRight className="size-4" aria-hidden="true" />
            </Link>
          </Button>
        </div>
      </DialogFooter>
    </>
  )
}
