import { useEffect, useId, useRef, useState } from "react"
import {
  Bot,
  CircleDollarSign,
  CircleHelp,
  Database,
  GitBranch,
  Play,
  Plug,
  Puzzle,
  Sparkles,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import {
  fetchNativeSessionList,
  fetchNativeTraceDetail,
} from "@/components/traces-otel/api"
import { Button } from "@/components/ui/button"
import { DialogContent } from "@/components/dialogs/DialogContent"
import {
  Dialog,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { api, ApiBusinessError, throwOnApiError } from "@/lib/api"
import { getPresetTimeWindow } from "@/lib/timeFilter"
import { buildTraceVerificationReport } from "@/pages/onboarding/traceVerificationReport"
import {
  PILOT_CAPTURE_PREVIEW_CLIENT,
  pilotSetupWizardPath,
} from "@/pages/onboarding/pilotCapturePreview"
import { getCurrentLocale } from "@/i18n"
import { PilotCapturePreview } from "./PilotCapturePreview"

export interface DemoReceipt {
  agent_uuid: string
  agent_product: string
  trace_id: string
  span_count: number
  diagnoser_uuid: string
  comparison_trace_id: string
  comparison_span_count: number
  scenarios: {
    session: DemoTraceAnchor & { session_id: string; turns: DemoTraceAnchor[] }
    mcp: DemoTraceAnchor & { span_id: string }
    skill: DemoTraceAnchor & { span_id: string }
    decision: DemoTraceAnchor & { span_id: string }
    memory: DemoTraceAnchor & { span_id: string }
    subagent: DemoTraceAnchor & { span_id: string }
    unknown_usage: DemoTraceAnchor & { span_id: string }
  }
  cost_comparison: {
    scene: string
    previous_trace_id: string
    previous_span_count: number
  }
}

interface DemoTraceAnchor {
  trace_id: string
  span_count: number
}

const demoScenarios = [
  { id: "guided", icon: Play, featured: true },
  { id: "assistant", icon: Sparkles, featured: false },
  { id: "subagent", icon: Bot, featured: false },
  { id: "unknownUsage", icon: CircleHelp, featured: false },
  { id: "session", icon: CircleDollarSign, featured: false },
  { id: "mcp", icon: Plug, featured: false },
  { id: "skill", icon: Puzzle, featured: false },
  { id: "decision", icon: GitBranch, featured: false },
  { id: "memory", icon: Database, featured: false },
] as const

export type DemoScenario = (typeof demoScenarios)[number]["id"]

function isTraceAnchor(
  anchor: DemoTraceAnchor | null | undefined
): anchor is DemoTraceAnchor {
  return (
    !!anchor &&
    /^[0-9a-f]{32}$/.test(anchor.trace_id) &&
    !/^0+$/.test(anchor.trace_id) &&
    Number.isSafeInteger(anchor.span_count) &&
    anchor.span_count > 0
  )
}

function isSpanId(spanId: string | null | undefined): spanId is string {
  return (
    typeof spanId === "string" &&
    /^[0-9a-f]{16}$/.test(spanId) &&
    !/^0+$/.test(spanId)
  )
}

async function waitForDemoReady<T>(
  signal: AbortSignal,
  check: () => Promise<T>,
  stage: "read" | "import" = "read"
) {
  // Ingest acceptance precedes visibility in the trace index.
  // Dashboard reads can also occupy query capacity during preparation.
  for (let attempt = 0; attempt < 45; attempt++) {
    if (signal.aborted) throw new Error("Demo preparation was aborted")
    try {
      const result = await check()
      if (result) return result
    } catch (error) {
      if (!(error instanceof ApiBusinessError)) throw error
      const retryable =
        stage === "import"
          ? error.statusCode === 429 && error.code === 3037
          : error.statusCode === 404 ||
            error.statusCode === 429 ||
            error.code === 3019 ||
            error.code === 3035
      if (!retryable) throw error
    }
    await new Promise<void>((resolve) => {
      window.setTimeout(resolve, 1000)
    })
  }
  throw new Error("The demo data did not become readable")
}

function readDemoTrace(
  spaceId: string,
  demo: DemoReceipt,
  anchor: DemoTraceAnchor & { span_id?: string },
  signal: AbortSignal,
  window?: { from: string; to: string }
) {
  return waitForDemoReady(signal, async () => {
    const { data } = throwOnApiError(
      await fetchNativeTraceDetail(spaceId, anchor.trace_id, {
        agentProduct: demo.agent_product,
        agentUuid: demo.agent_uuid,
        from: window?.from,
        to: window?.to,
        detail: "1",
        signal,
      })
    )
    if (
      data?.traceId !== anchor.trace_id ||
      data.spans?.length !== anchor.span_count ||
      (anchor.span_id &&
        !data.spans.some((span) => span.span_id === anchor.span_id)) ||
      !data.spans.every(
        (span) =>
          span.trace_id === anchor.trace_id &&
          /^[0-9a-f]{16}$/.test(span.span_id) &&
          !/^0+$/.test(span.span_id)
      )
    )
      return false

    const report = buildTraceVerificationReport(data, anchor.span_count)
    return (
      report.readState === "complete" &&
      !report.missingParentIds.length &&
      !report.cycleSpanIds.length
    )
  })
}

function readDemoSession(
  spaceId: string,
  demo: DemoReceipt,
  signal: AbortSignal
) {
  const { session_id: sessionId } = demo.scenarios.session
  return waitForDemoReady(signal, async () => {
    const { data } = throwOnApiError(
      await fetchNativeSessionList(
        spaceId,
        {
          agent_product: demo.agent_product,
          agent_uuid: demo.agent_uuid,
          session_id: sessionId,
          session_semantics: "canonical-trace-v1",
          limit: 1,
        },
        signal
      )
    )
    return (
      data?.data.some(
        (item) =>
          item.session_id === sessionId &&
          item.trace_count >= demo.scenarios.session.turns.length
      ) ?? false
    )
  })
}

export function DemoConsentDialog({
  spaceId,
  hasDemoAgent,
  onClose,
  onReady,
}: {
  spaceId: string
  hasDemoAgent: boolean
  onClose: (options?: { restoreFocus?: boolean }) => void
  onReady: (
    demo: DemoReceipt,
    scenario: DemoScenario,
    signal: AbortSignal
  ) => Promise<void>
}) {
  const { t } = useTranslation()
  const radioGroup = useId()
  const request = useRef<AbortController | null>(null)
  const [view, setView] = useState<"scenarios" | "pilotCapture" | "returned">(
    "scenarios"
  )
  const [scenario, setScenario] = useState<DemoScenario>("guided")
  const [status, setStatus] = useState<"confirm" | "working" | "error">(
    "confirm"
  )
  useEffect(
    () => () => {
      const controller = request.current
      request.current = null
      controller?.abort()
    },
    []
  )

  const confirm = async () => {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    const timeout = window.setTimeout(() => controller.abort(), 60_000)
    setStatus("working")
    try {
      const { data } = await waitForDemoReady(
        controller.signal,
        async () =>
          throwOnApiError(
            await api.post<{ code: number; data?: DemoReceipt }>(
              `/spaces/${encodeURIComponent(spaceId)}/onboarding/demo`,
              { consent: true, language: getCurrentLocale() },
              { signal: controller.signal }
            )
          ),
        "import"
      )
      const previousAnchor = data?.cost_comparison
        ? {
            trace_id: data.cost_comparison.previous_trace_id,
            span_count: data.cost_comparison.previous_span_count,
          }
        : null
      if (
        !data?.agent_uuid ||
        !data.agent_product ||
        !data.diagnoser_uuid ||
        !isTraceAnchor(data) ||
        !isTraceAnchor({
          trace_id: data.comparison_trace_id,
          span_count: data.comparison_span_count,
        }) ||
        data.comparison_trace_id === data.trace_id ||
        !isTraceAnchor(data.scenarios?.session) ||
        typeof data.scenarios.session.session_id !== "string" ||
        !data.scenarios.session.session_id.trim() ||
        !Array.isArray(data.scenarios.session.turns) ||
        data.scenarios.session.turns.length < 3 ||
        !data.scenarios.session.turns.every(isTraceAnchor) ||
        new Set(data.scenarios.session.turns.map((turn) => turn.trace_id))
          .size !== data.scenarios.session.turns.length ||
        !(
          [
            "mcp",
            "skill",
            "decision",
            "memory",
            "subagent",
            "unknown_usage",
          ] as const
        ).every((id) => {
          const anchor = data.scenarios?.[id]
          return isTraceAnchor(anchor) && isSpanId(anchor.span_id)
        }) ||
        typeof data.cost_comparison?.scene !== "string" ||
        !data.cost_comparison.scene.trim() ||
        !isTraceAnchor(previousAnchor)
      )
        throw new Error("Invalid demo receipt")
      const extendedWindow = getPresetTimeWindow("7d")
      const checks: Array<{
        anchor: DemoTraceAnchor & { span_id?: string }
        window?: { from: string; to: string }
      }> =
        scenario === "guided"
          ? [
              { anchor: data },
              {
                anchor: {
                  trace_id: data.comparison_trace_id,
                  span_count: data.comparison_span_count,
                },
              },
            ]
          : scenario === "assistant"
            ? [
                { anchor: data },
                { anchor: previousAnchor!, window: extendedWindow },
              ]
            : scenario === "unknownUsage"
              ? [
                  {
                    anchor: data.scenarios.unknown_usage,
                    window: extendedWindow,
                  },
                ]
              : scenario === "session"
                ? data.scenarios.session.turns.map((anchor) => ({ anchor }))
                : [{ anchor: data.scenarios[scenario] }]
      // An open dashboard can already occupy the Space's trace query slots.
      for (const { anchor, window: readWindow } of checks)
        await readDemoTrace(
          spaceId,
          data,
          anchor,
          controller.signal,
          readWindow
        )
      if (scenario === "session")
        await readDemoSession(spaceId, data, controller.signal)
      if (controller.signal.aborted)
        throw new Error("Demo preparation was aborted")
      await onReady(data, scenario, controller.signal)
      if (controller.signal.aborted)
        throw new Error("Demo preparation was aborted")
    } catch {
      if (request.current === controller) {
        controller.abort()
        setStatus("error")
      }
    } finally {
      window.clearTimeout(timeout)
      if (request.current === controller) request.current = null
    }
  }
  const close = () => {
    const controller = request.current
    request.current = null
    controller?.abort()
    onClose()
  }

  if (view === "pilotCapture")
    return (
      <Dialog open onOpenChange={(open) => !open && close()}>
        <DialogContent
          size="detail"
          showCloseButton={false}
          className="grid-rows-[auto_minmax(0,1fr)_auto] overflow-hidden [@media(max-height:420px)]:grid-rows-[auto_auto_auto] [@media(max-height:420px)]:overflow-y-auto"
        >
          <DialogHeader>
            <Button
              className="self-start"
              size="sm"
              variant="outline"
              onClick={() => setView("returned")}
            >
              {t("pilotCapturePreview.back")}
            </Button>
            <DialogTitle>
              {t("pilotCapturePreview.title", {
                client: PILOT_CAPTURE_PREVIEW_CLIENT.name,
              })}
            </DialogTitle>
            <DialogDescription>
              {t("pilotCapturePreview.subtitle")}
            </DialogDescription>
          </DialogHeader>
          <div
            key="pilotCapture"
            className="min-h-0 min-w-0 overflow-y-auto overscroll-contain p-1"
          >
            <PilotCapturePreview
              setupHref={pilotSetupWizardPath(
                PILOT_CAPTURE_PREVIEW_CLIENT.product,
                spaceId
              )}
              onOpenSetup={() => onClose({ restoreFocus: false })}
            />
          </div>
          <DialogFooter className="flex-row flex-wrap justify-end">
            <Button onClick={close}>{t("common.close")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    )

  return (
    <Dialog open onOpenChange={(open) => !open && close()}>
      <DialogContent
        size="detail"
        showCloseButton={false}
        className="grid-rows-[auto_minmax(0,1fr)_auto] overflow-hidden [@media(max-height:420px)]:grid-rows-[auto_auto_auto] [@media(max-height:420px)]:overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle>{t("productGuide.demo.entry")}</DialogTitle>
          <DialogDescription>
            {t(
              hasDemoAgent
                ? "productGuide.demo.reopenDescription"
                : "productGuide.demo.description"
            )}
          </DialogDescription>
        </DialogHeader>
        <div className="min-h-0 overflow-y-auto overscroll-contain p-1">
          <fieldset disabled={status === "working"} className="min-w-0">
            <legend className="mb-2 text-sm font-medium">
              {t("productGuide.demo.selectScenario")}
            </legend>
            <div className="grid gap-2 sm:grid-cols-2">
              {demoScenarios.map(({ id, icon: Icon, featured }) => (
                <label
                  key={id}
                  className={
                    featured ? "block min-w-0 sm:col-span-2" : "block min-w-0"
                  }
                >
                  <input
                    className="peer sr-only"
                    type="radio"
                    name={radioGroup}
                    value={id}
                    checked={scenario === id}
                    aria-labelledby={`${radioGroup}-${id}-title`}
                    aria-describedby={`${radioGroup}-${id}-description`}
                    onChange={() => setScenario(id)}
                  />
                  <span className="flex h-full cursor-pointer items-start gap-3 rounded-lg border p-2.5 text-start peer-checked:border-primary peer-checked:bg-muted peer-focus-visible:ring-[3px] peer-focus-visible:ring-ring/50 peer-disabled:cursor-wait sm:p-3">
                    <Icon
                      className="mt-0.5 size-4 shrink-0"
                      aria-hidden="true"
                    />
                    <span className="min-w-0">
                      <span
                        id={`${radioGroup}-${id}-title`}
                        className="block text-sm font-medium text-balance"
                      >
                        {t(`productGuide.demo.scenarios.${id}.title`)}
                      </span>
                      <span
                        id={`${radioGroup}-${id}-description`}
                        className="mt-0.5 block text-xs leading-relaxed text-balance text-muted-foreground"
                      >
                        {t(`productGuide.demo.scenarios.${id}.description`)}
                      </span>
                    </span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="mt-2 flex flex-col items-start gap-3 rounded-lg border p-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h3 className="text-sm font-medium text-balance">
                {t("pilotCapturePreview.entryTitle")}
              </h3>
              <p
                id={`${radioGroup}-pilot-capture-description`}
                className="mt-0.5 text-xs leading-relaxed text-balance text-muted-foreground"
              >
                {t("pilotCapturePreview.entryDescription")}
              </p>
            </div>
            <Button
              type="button"
              size="sm"
              variant="outline"
              autoFocus={view === "returned"}
              disabled={status === "working"}
              aria-describedby={`${radioGroup}-pilot-capture-description`}
              onClick={() => setView("pilotCapture")}
            >
              {t("pilotCapturePreview.entryAction")}
            </Button>
          </div>
        </div>
        <div className="space-y-2">
          {status === "working" && (
            <p role="status" className="text-sm">
              {t("productGuide.demo.working")}
            </p>
          )}
          {status === "error" && (
            <p role="alert" className="text-sm text-destructive">
              {t("productGuide.demo.failed")}
            </p>
          )}
          <DialogFooter className="flex-row flex-wrap justify-end">
            <Button variant="outline" onClick={close}>
              {t("common.cancel")}
            </Button>
            <Button
              disabled={status === "working"}
              onClick={() => void confirm()}
            >
              {t(
                `productGuide.demo.${status === "error" ? "retry" : hasDemoAgent ? "openScene" : "confirm"}`
              )}
            </Button>
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  )
}
