import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import {
  CircleCheck,
  CircleHelp,
  LoaderCircle,
  Plug,
  Settings2,
} from "lucide-react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { ApiBusinessError } from "@/lib/api"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import {
  integrationPath,
  spaceIntegrationPath,
  saveBinding,
  testConnection,
  type SpaceConnectionSettings,
} from "./api"

function connectionErrorKey(error: Error) {
  if (error instanceof ApiBusinessError) {
    const reason = (error.data as { reason?: string } | undefined)?.reason
    if (reason === "authentication") return "pcOutcome.testAuthFailed"
    if (reason === "timeout") return "pcOutcome.testTimeout"
    if (reason === "blocked") return "pcOutcome.blockedServer"
    if (reason === "invalid_address") return "pcOutcome.invalidServer"
    if (reason === "unapproved") return "pcOutcome.unapprovedServer"
    if (error.statusCode === 409) return "pcOutcome.testStale"
  }
  return "pcOutcome.testFailed"
}

export function SpaceConnection({
  space,
  binding,
  configuring,
  onConfigure,
  onClose,
  busy,
}: FormProps & {
  configuring: boolean
  onConfigure: (trigger: HTMLButtonElement) => void
  busy: boolean
}) {
  const { t } = useTranslation()
  const path = spaceIntegrationPath(space) + "/connection"
  const { server, revision } = binding
  const check = useMutation({
    mutationFn: (revision: number) => testConnection(path, revision),
    retry: false,
  })
  const current = check.variables === revision
  const testing = current && check.isPending
  return (
    <section className="border-b pb-5" aria-labelledby="pc-connection-heading">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          <h2
            id="pc-connection-heading"
            className="flex items-center gap-2 text-sm font-medium"
          >
            <img
              src="/assets/agents/powercontext.png"
              alt=""
              className="size-5 object-contain"
            />
            {t("pcOutcome.spaceConnection")}
          </h2>
          <span className="text-sm break-all text-muted-foreground">
            {server || t("pcOutcome.unconfigured")}
          </span>
          {current && check.isSuccess && (
            <span
              role="status"
              className="inline-flex items-center gap-1 text-xs font-medium text-[var(--color-success)]"
            >
              <CircleCheck className="size-3.5" aria-hidden="true" />
              {t("pcOutcome.testPassed")}
            </span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {server && !configuring && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={testing || busy}
              onClick={() => check.mutate(revision)}
            >
              {testing ? <LoaderCircle className="animate-spin" /> : <Plug />}
              {t(testing ? "pcOutcome.testing" : "pcOutcome.testConnection")}
            </Button>
          )}
          <Button
            size="sm"
            variant={server || configuring ? "outline" : "default"}
            disabled={busy || testing}
            onClick={(event) => onConfigure(event.currentTarget)}
            aria-expanded={configuring}
          >
            <Settings2 />
            {t("pcOutcome.configureConnection")}
          </Button>
        </div>
      </div>
      {current && check.isError && (
        <p role="alert" className="mt-2 text-sm text-destructive">
          {t(connectionErrorKey(check.error))}
        </p>
      )}
      {configuring && (
        <ConnectionForm
          key={revision}
          path={path}
          space={space}
          binding={binding}
          onClose={onClose}
        />
      )}
    </section>
  )
}

type FormProps = {
  space: string
  binding: SpaceConnectionSettings
  onClose: () => void
}

function ConnectionForm({
  path,
  space,
  binding,
  onClose,
}: FormProps & { path: string }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [address, setAddress] = useState(
    binding.server || binding.servers[0] || ""
  )
  const server = address.trim().replace(/\/+$/, "")
  const approved =
    binding.servers.includes(server) ||
    (binding.allow_public_https && /^https:\/\//i.test(server))
  const serverHint =
    !binding.allow_public_https && !binding.servers.length
      ? t("pcOutcome.noServer")
      : server && !approved
        ? binding.allow_public_https
          ? t("pcOutcome.blockedServer")
          : t("pcOutcome.allowedServers", {
              servers: binding.servers.join(", "),
            })
        : ""
  const [token, setToken] = useState("")
  const hasSavedToken = binding.has_token && binding.server === server
  const tokenHint = [
    t("pcOutcome.tokenSource"),
    t(hasSavedToken ? "pcOutcome.tokenClearHint" : "pcOutcome.tokenOptional"),
  ].join(" ")
  const switching = Boolean(binding.server && binding.server !== server)
  const bindingCount = Object.keys(binding.agent_scopes).length
  const [clearToken, setClearToken] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const needsConfirmation = switching && bindingCount > 0
  const canSave = approved && (!needsConfirmation || confirmed)
  const change = useMutation({
    mutationKey: ["powercontext-write", space],
    mutationFn: () =>
      saveBinding(path, {
        server,
        revision: binding.revision,
        ...(needsConfirmation && confirmed
          ? { confirm_server_switch: true }
          : {}),
        ...(clearToken || token ? { token: clearToken ? "" : token } : {}),
      }),
    onSuccess: () => {
      toast.success(t("pcOutcome.connectionSaved"))
      onClose()
      return qc.invalidateQueries({ queryKey: ["powercontext-binding", space] })
    },
  })
  return (
    <form
      aria-label={t("pcOutcome.configureConnection")}
      className="mt-5 grid grid-cols-1 gap-4 text-sm sm:grid-cols-2"
      onSubmit={(e) => {
        e.preventDefault()
        if (canSave && !change.isPending) change.mutate()
      }}
    >
      <div className="grid min-w-0 content-start gap-2">
        <label htmlFor="pc-server">{t("pcSettings.server")}</label>
        <Input
          autoFocus
          id="pc-server"
          type="url"
          required
          autoComplete="off"
          spellCheck={false}
          placeholder="https://pc.example.org"
          value={address}
          disabled={change.isPending}
          aria-invalid={Boolean(server && !approved)}
          aria-describedby={serverHint ? "pc-server-hint" : undefined}
          onChange={(event) => {
            change.reset()
            setAddress(event.target.value)
            setConfirmed(false)
            setClearToken(false)
            setToken("")
          }}
        />
        {serverHint && (
          <p
            id="pc-server-hint"
            className="text-xs break-all text-muted-foreground"
          >
            {serverHint}
          </p>
        )}
      </div>
      <div className="grid min-w-0 content-start gap-2">
        <div className="flex items-center gap-1">
          <label htmlFor="pc-token">{t("pcOutcome.token")}</label>
          <Tooltip>
            <TooltipTrigger
              type="button"
              aria-label={t("pcOutcome.tokenHelp")}
              className="inline-flex size-5 cursor-help items-center justify-center rounded-sm text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            >
              <CircleHelp className="size-4" aria-hidden="true" />
            </TooltipTrigger>
            <TooltipContent
              side="top"
              sideOffset={6}
              collisionPadding={12}
              className="max-w-[min(22rem,calc(100vw-2rem))] leading-5 [overflow-wrap:anywhere]"
            >
              {tokenHint}
            </TooltipContent>
          </Tooltip>
        </div>
        <span id="pc-token-hint" hidden>
          {tokenHint}
        </span>
        <Input
          id="pc-token"
          aria-describedby="pc-token-hint"
          type="password"
          autoComplete="new-password"
          disabled={clearToken || change.isPending}
          value={token}
          onChange={(e) => {
            change.reset()
            setToken(e.target.value)
          }}
          placeholder={
            hasSavedToken && !clearToken
              ? t("pcOutcome.keepToken")
              : t("pcOutcome.tokenOptional")
          }
        />
        {hasSavedToken && (
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <Checkbox
              disabled={change.isPending}
              checked={clearToken}
              onCheckedChange={(checked) => {
                change.reset()
                setClearToken(checked === true)
                setToken("")
              }}
            />
            {t("pcOutcome.clearToken")}
          </label>
        )}
      </div>
      {approved && needsConfirmation && (
        <div className="col-span-full grid gap-2 rounded-lg bg-[var(--color-bg-warning)] p-3">
          <p role="status" id="pc-switch-impact">
            {t("pcOutcome.switchImpact", { total: bindingCount })}
          </p>
          <label className="flex items-center gap-2 font-medium">
            <Checkbox
              aria-describedby="pc-switch-impact"
              disabled={change.isPending}
              checked={confirmed}
              onCheckedChange={(checked) => setConfirmed(checked === true)}
            />
            {t("pcSettings.confirmSwitch")}
          </label>
        </div>
      )}
      {change.error && (
        <p
          role="alert"
          className="col-span-full text-sm break-words text-destructive"
        >
          {t(connectionErrorKey(change.error))}
        </p>
      )}
      <div className="col-span-full flex flex-wrap justify-end gap-2">
        <Button
          type="button"
          size="sm"
          variant="ghost"
          onClick={onClose}
          disabled={change.isPending}
        >
          {t("common.cancel")}
        </Button>
        <Button size="sm" type="submit" disabled={!canSave || change.isPending}>
          {t(
            change.isPending
              ? "pcOutcome.verifying"
              : switching
                ? "pcOutcome.switchServer"
                : "pcOutcome.bind"
          )}
        </Button>
      </div>
    </form>
  )
}

export function BindingForm({
  binding,
  editing,
  unbound,
  space,
  onClose,
}: FormProps & {
  editing?: { id: string; name: string }
  unbound: { id: string; label: string }[]
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [selected, setSelected] = useState("")
  const agentId = editing?.id ?? selected
  const currentScope = editing ? binding.agent_scopes[editing.id] : null
  const [scope, setScope] = useState(currentScope?.id ?? "")
  const change = useMutation({
    mutationKey: ["powercontext-write", space],
    mutationFn: () =>
      saveBinding(integrationPath(space, agentId) + "/binding", {
        server: binding.server,
        scope_id: scope.trim(),
        revision: binding.revision,
      }),
    onSuccess: () => {
      toast.success(t("pcOutcome.bindingSaved"))
      onClose()
      return qc.invalidateQueries({ queryKey: ["powercontext-binding", space] })
    },
  })
  const canSave =
    !change.isPending &&
    !!scope.trim() &&
    (!!editing || unbound.some(({ id }) => id === selected))
  return (
    <form
      aria-label={
        editing
          ? t("pcOutcome.editBinding", { agent: editing.name })
          : t("pcOutcome.addBinding")
      }
      className={
        editing
          ? "grid max-w-2xl gap-3 text-sm"
          : "grid grid-cols-1 items-end gap-3 text-sm sm:grid-cols-2"
      }
      onSubmit={(e) => {
        e.preventDefault()
        if (canSave) change.mutate()
      }}
    >
      {!editing && (
        <div className="grid min-w-0 content-start gap-2">
          <label htmlFor="pc-agent">Agent</label>
          <Select
            value={selected}
            disabled={change.isPending}
            onValueChange={(id) => {
              change.reset()
              setSelected(id)
            }}
          >
            <SelectTrigger autoFocus id="pc-agent" className="w-full min-w-0">
              <SelectValue placeholder={t("pcOutcome.selectAgent")} />
            </SelectTrigger>
            <SelectContent
              position="popper"
              className="w-(--radix-select-trigger-width)"
            >
              {unbound.map(({ id, label }) => (
                <SelectItem
                  key={id}
                  value={id}
                  textValue={label}
                  className="*:last:min-w-0"
                >
                  <span className="max-w-1/2 shrink-0 truncate">{label}</span>
                  <span className="truncate font-mono text-xs text-muted-foreground">
                    {id}
                  </span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      <label className="grid min-w-0 gap-2">
        Scope ID
        <Input
          autoFocus={!!editing}
          required
          autoComplete="off"
          spellCheck={false}
          disabled={change.isPending}
          placeholder={t("pcOutcome.scopePlaceholder")}
          value={scope}
          onChange={(e) => {
            change.reset()
            setScope(e.target.value)
          }}
        />
      </label>
      <div className="col-span-full flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 text-xs [overflow-wrap:anywhere] text-muted-foreground">
          <p>{t("pcSettings.destination")}</p>
          {currentScope?.title &&
            currentScope.title !== currentScope.id &&
            scope.trim() === currentScope.id && (
              <p className="text-xs text-muted-foreground">
                {t("pcOutcome.scopeName", { name: currentScope.title })}
              </p>
            )}
          {change.error && (
            <p
              role="alert"
              className="col-span-full text-sm break-words text-destructive"
            >
              {change.error.message}
            </p>
          )}
        </div>
        <div className="ml-auto flex flex-wrap justify-end gap-2">
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={onClose}
            disabled={change.isPending}
          >
            {t("common.cancel")}
          </Button>
          <Button size="sm" type="submit" disabled={!canSave}>
            {t(change.isPending ? "pcOutcome.verifying" : "pcOutcome.bind")}
          </Button>
        </div>
      </div>
    </form>
  )
}
