import { useEffect, useId, useRef, useState, type Ref } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  ArrowLeft,
  BookmarkPlus,
  CheckCircle2,
  ChevronRight,
  Loader2,
  Server,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import { Link } from "react-router-dom"
import { isServiceIdentityAgent, useAgent } from "@/contexts/AgentContext"
import { useSpace } from "@/contexts/SpaceContext"
import { powerContextUrl } from "@/labs/memory/memoryNavigation"
import { ApiBusinessError } from "@/lib/api"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import { OutcomeDetails } from "./OutcomeDetails"
import {
  integrationPath,
  createAgentScope,
  outcomeAction,
  saveBinding,
  type Preview,
} from "./api"

type Target = { space: string; agent: string }

// Shared and demo traces can render without the Space and Agent providers.
// Only mount these controls in the signed-in native trace view.
function useOutcomeAccess({ space, agent }: Target) {
  const { currentSpace } = useSpace()
  const { agents, agentTypes } = useAgent()
  const reportingAgent = agents.find((item) => item.uuid === agent)
  return {
    allowed:
      currentSpace?.id === space &&
      currentSpace.permissions?.includes("telemetry.trace.read_sensitive") &&
      !(reportingAgent && isServiceIdentityAgent(reportingAgent, agentTypes)),
    canBind:
      currentSpace?.permissions?.includes("space.settings.manage") ?? false,
  }
}

export function SaveOutcomeButton({
  space,
  agent,
  open,
  onClick,
  buttonRef,
}: Target & {
  open: boolean
  onClick: () => void
  buttonRef: Ref<HTMLButtonElement>
}) {
  const { t } = useTranslation()
  const { allowed } = useOutcomeAccess({ space, agent })
  if (!allowed) return null
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          ref={buttonRef}
          variant="ghost"
          size="icon"
          aria-label={t("pcOutcome.save")}
          aria-expanded={open}
          onClick={onClick}
        >
          <BookmarkPlus className="size-4" aria-hidden />
        </Button>
      </TooltipTrigger>
      {!open && (
        <TooltipContent side="bottom">{t("pcOutcome.save")}</TooltipContent>
      )}
    </Tooltip>
  )
}

export function SaveOutcome({
  space,
  agent,
  trace,
  targetKey,
  onClose,
}: Target & { trace: string; targetKey: string; onClose: () => void }) {
  const { t } = useTranslation()
  const { allowed, canBind } = useOutcomeAccess({ space, agent })
  const heading = useRef<HTMLHeadingElement>(null)
  const formId = useId()
  const qc = useQueryClient()
  const path =
    integrationPath(space, agent) + "/traces/" + encodeURIComponent(trace)
  const settingsUrl = powerContextUrl(
    new URLSearchParams({ spaceId: space, agent_uuid: agent }).toString()
  )
  const preview = useQuery({
    queryKey: ["powercontext-preview", targetKey],
    queryFn: () => outcomeAction<Preview>(path, "preview", {}),
    enabled: !!allowed,
    retry: false,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  })
  const data = preview.data
  const [existing, setExisting] = useState(false)
  const [scopeId, setScopeId] = useState("")
  const [targetChanged, setTargetChanged] = useState(false)
  const binding = useMutation({
    mutationKey: ["powercontext-write", targetKey],
    mutationFn: async (initial: Preview) => {
      const bindingPath = integrationPath(space, agent) + "/binding"
      if (existing && canBind) {
        await saveBinding(bindingPath, {
          server: initial.server,
          scope_id: scopeId.trim(),
          revision: initial.revision,
        })
      } else {
        await createAgentScope(bindingPath, initial.revision)
      }
      void qc.invalidateQueries({ queryKey: ["powercontext-binding", space] })
      await preview.refetch()
    },
  })
  const submit = useMutation({
    mutationKey: ["powercontext-write", targetKey],
    mutationFn: (sourceId: string) =>
      outcomeAction<{ source_id: string; scope_id: string }>(path, "submit", {
        source_id: sourceId,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({
        queryKey: ["powercontext-saved-traces", space, agent],
      })
    },
  })
  const writing = binding.isPending || submit.isPending
  const busy = writing || preview.fetchStatus !== "idle"
  const status =
    submit.error && "statusCode" in submit.error
      ? submit.error.statusCode
      : undefined
  const needsRefresh = status === 409 || status === 403 || status === 422
  const stale =
    status === 409 &&
    !(submit.error instanceof ApiBusinessError && submit.error.data)
  const bindingChanged =
    binding.error instanceof ApiBusinessError &&
    binding.error.statusCode === 409
  const error = preview.error ?? binding.error ?? submit.error
  const setup = data && !data.scope
  const receipt = submit.data
  const canContinue =
    !busy &&
    !preview.isError &&
    !bindingChanged &&
    (!existing || (canBind && !!scopeId.trim()))
  // After binding or saving the focused submit button disappears.
  useEffect(() => {
    heading.current?.focus({ preventScroll: true })
  }, [data?.scope?.id, receipt])

  async function refreshPreview() {
    const refreshed = await preview.refetch()
    if (!refreshed.isSuccess) return
    setTargetChanged(
      !!refreshed.data.scope &&
        (refreshed.data.server !== data?.server ||
          refreshed.data.scope.id !== data?.scope?.id)
    )
    binding.reset()
    submit.reset()
  }

  return (
    <section
      aria-label={t("pcOutcome.save")}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          event.preventDefault()
          onClose()
        }
      }}
      className="@container flex h-full min-h-0 min-w-0 flex-col bg-background text-sm [overflow-wrap:anywhere]"
    >
      <header className="flex shrink-0 items-center gap-2 border-b px-4 py-2">
        <img
          src="/assets/agents/powercontext.png"
          className="size-5 shrink-0"
          alt=""
        />
        <h2 ref={heading} tabIndex={-1} className="font-semibold outline-none">
          {t("pcOutcome.save")}
        </h2>
        {data && allowed && (
          <span
            className="hidden min-w-0 truncate text-xs text-muted-foreground @md:inline"
            title={data.agent}
          >
            {data.agent}
          </span>
        )}
        <Button
          size="sm"
          variant="ghost"
          aria-label={t("pcOutcome.back")}
          className="ml-auto @max-md:size-8 @max-md:p-0"
          disabled={writing}
          onClick={onClose}
        >
          <ArrowLeft aria-hidden />
          <span className="@max-md:hidden">{t("pcOutcome.back")}</span>
        </Button>
      </header>
      {!allowed ? (
        <p role="alert" className="p-5">
          {t("pcOutcome.noAccess")}
        </p>
      ) : (
        <>
          <div
            key={receipt?.source_id ? "saved" : data?.source_id}
            className="min-h-0 overflow-y-auto overscroll-contain p-4 @md:p-5"
          >
            {preview.isPending && (
              <p role="status" className="text-muted-foreground">
                {t("pcOutcome.loading")}
              </p>
            )}
            {data && (
              <div className="space-y-4 @md:space-y-5">
                {receipt ? (
                  <SavedReceipt
                    receipt={receipt}
                    settingsUrl={settingsUrl}
                    space={space}
                    agent={agent}
                  />
                ) : (
                  <div className="space-y-3 border-b pb-5">
                    {targetChanged && (
                      <p role="status" className="rounded-lg bg-muted p-3">
                        {t("pcOutcome.targetChanged")}
                      </p>
                    )}
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      <h3 className="font-semibold">{t("pcOutcome.target")}</h3>
                      <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
                        <Server className="size-3.5 shrink-0" aria-hidden />
                        {data.server}
                      </span>
                    </div>
                    {data.scope ? (
                      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                        <span className="text-xs text-muted-foreground">
                          Scope ID
                        </span>
                        <code className="text-xs break-all">
                          {data.scope.id}
                        </code>
                      </div>
                    ) : (
                      <form
                        id={formId}
                        className="space-y-3"
                        onSubmit={(event) => {
                          event.preventDefault()
                          if (canContinue) binding.mutate(data)
                        }}
                      >
                        <ScopeChoice
                          canBind={canBind}
                          agentName={data.agent}
                          disabled={busy}
                          existing={existing}
                          scopeId={scopeId}
                          onModeChange={(next) => {
                            if (!bindingChanged) binding.reset()
                            setExisting(next)
                          }}
                          onScopeChange={(next) => {
                            if (!bindingChanged) binding.reset()
                            setScopeId(next)
                          }}
                        />
                      </form>
                    )}
                  </div>
                )}
                <OutcomeDetails outcome={data.outcome} showQuestion />
              </div>
            )}
          </div>
          {!receipt && (
            <footer className="shrink-0 space-y-3 border-t px-4 py-3 @md:px-5">
              {error && (
                <div
                  role="alert"
                  className="max-h-24 overflow-y-auto text-sm text-destructive"
                >
                  {!preview.error && stale
                    ? t("pcOutcome.previewStale")
                    : error.message}{" "}
                  {preview.error instanceof ApiBusinessError &&
                    preview.error.statusCode === 409 &&
                    canBind && (
                      <Link className="underline" to={settingsUrl}>
                        {t("pcOutcome.settings")}
                      </Link>
                    )}
                </div>
              )}
              <div className="flex flex-wrap justify-end gap-2">
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={writing}
                  onClick={onClose}
                >
                  {t("common.cancel")}
                </Button>
                {(preview.isError || submit.isError || bindingChanged) && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={refreshPreview}
                  >
                    {t("pcOutcome.reload")}
                  </Button>
                )}
                {setup ? (
                  <Button
                    size="sm"
                    type="submit"
                    form={formId}
                    disabled={!canContinue}
                  >
                    {binding.isPending && (
                      <Loader2 aria-hidden className="animate-spin" />
                    )}
                    {t(
                      binding.isPending
                        ? "pcOutcome.binding"
                        : "pcOutcome.bindAndPreview"
                    )}
                  </Button>
                ) : (
                  data?.scope && (
                    <Button
                      size="sm"
                      disabled={busy || preview.isError || needsRefresh}
                      onClick={() => submit.mutate(data.source_id)}
                    >
                      {submit.isPending && (
                        <Loader2 aria-hidden className="animate-spin" />
                      )}
                      {t("pcOutcome.confirm")}
                    </Button>
                  )
                )}
              </div>
            </footer>
          )}
        </>
      )}
    </section>
  )
}

function SavedReceipt({
  receipt,
  settingsUrl,
  space,
  agent,
}: Target & {
  receipt: { scope_id: string; source_id: string }
  settingsUrl: string
}) {
  const { t } = useTranslation()
  return (
    <div className="space-y-3 border-b pb-5">
      <h3 role="status" className="flex items-center gap-2 font-semibold">
        <CheckCircle2
          className="size-4 text-[var(--color-success)]"
          aria-hidden
        />
        {t("pcOutcome.submitted")}
      </h3>
      <Link
        to={settingsUrl}
        state={{ savedAgent: agent, space }}
        className="inline-flex items-center gap-1 text-sm font-medium hover:underline"
      >
        {t("pcOutcome.openInMemory")}
        <ChevronRight aria-hidden className="size-4" />
      </Link>
      <details className="group/receipt text-xs">
        <summary className="flex w-fit cursor-pointer list-none items-center gap-1 text-muted-foreground hover:text-foreground">
          <ChevronRight
            className="size-3.5 group-open/receipt:rotate-90"
            aria-hidden
          />
          {t("pcOutcome.receipt")}
        </summary>
        <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
          <dt>Scope ID</dt>
          <dd className="font-mono break-all">{receipt.scope_id}</dd>
          <dt>Source ID</dt>
          <dd className="font-mono break-all">{receipt.source_id}</dd>
        </dl>
      </details>
    </div>
  )
}

function ScopeChoice({
  canBind,
  agentName,
  disabled,
  existing,
  scopeId,
  onModeChange,
  onScopeChange,
}: {
  canBind: boolean
  agentName: string
  disabled: boolean
  existing: boolean
  scopeId: string
  onModeChange: (existing: boolean) => void
  onScopeChange: (id: string) => void
}) {
  const { t } = useTranslation()
  return (
    <>
      {canBind ? (
        <fieldset
          disabled={disabled}
          className="flex min-w-0 flex-wrap gap-x-5 gap-y-2"
        >
          <legend className="sr-only">{t("pcOutcome.firstBinding")}</legend>
          {[false, true].map((useExisting) => (
            <label
              key={String(useExisting)}
              className="flex cursor-pointer items-center gap-2"
            >
              <input
                type="radio"
                name="pc-scope"
                className="size-4 accent-foreground"
                checked={useExisting === existing}
                onChange={() => onModeChange(useExisting)}
              />
              {t(
                useExisting
                  ? "pcOutcome.existingScope"
                  : "pcOutcome.createScope"
              )}
            </label>
          ))}
        </fieldset>
      ) : (
        <p>{t("pcOutcome.autoTarget", { agent: agentName })}</p>
      )}
      {canBind && existing && (
        <label className="grid max-w-lg gap-1.5 text-xs">
          Scope ID
          <Input
            autoComplete="off"
            spellCheck={false}
            required
            value={scopeId}
            placeholder={t("pcOutcome.scopePlaceholder")}
            disabled={disabled}
            onChange={(e) => onScopeChange(e.target.value)}
          />
        </label>
      )}
      <p className="text-xs leading-relaxed text-muted-foreground">
        {t("pcOutcome.firstBindingHint")}
      </p>
    </>
  )
}
