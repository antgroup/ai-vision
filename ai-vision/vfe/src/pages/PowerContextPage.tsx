import { useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Bot,
  CircleCheck,
  CircleHelp,
  Link2,
  LoaderCircle,
  Pencil,
  Plug,
  Plus,
  Settings2,
} from "lucide-react"
import { isImageIcon } from "@/agents/lib/agentProducts"
import { TraceCopyButton } from "@/components/traces/shared/TraceTextContent"
import { Badge } from "@/components/ui/badge"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { DialogContent } from "@/components/dialogs/DialogContent"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import { ApiBusinessError } from "@/lib/api"
import { useSpace } from "@/contexts/SpaceContext"
import { isServiceIdentityAgent, useAgent } from "@/contexts/AgentContext"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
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
  loadConnection,
  loadTraceBindings,
  type TraceBindings,
  saveBinding,
  testConnection,
  type SpaceConnectionSettings,
} from "@/features/powercontext/api"

import { SavedTraces } from "@/features/powercontext/SavedTraces"

export default function PowerContextPage() {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const canManage = currentSpace?.permissions.includes("space.settings.manage")
  const canView = currentSpace?.permissions.includes(
    "telemetry.trace.read_sensitive"
  )
  return (
    <section className="mx-auto w-full max-w-[100rem] min-w-0 space-y-7 px-4 py-7 sm:px-8 sm:py-8">
      <h1 className="text-2xl font-semibold tracking-tight">
        {t(canManage ? "pcOutcome.settings" : "pcOutcome.nav")}
      </h1>
      {currentSpace &&
        (canManage ? (
          <SpaceConnection key={currentSpace.id} space={currentSpace.id} />
        ) : canView ? (
          <TraceBrowser key={currentSpace.id} space={currentSpace.id} />
        ) : (
          <p>{t("pcOutcome.noAccess")}</p>
        ))}
    </section>
  )
}

function TraceBrowser({ space }: { space: string }) {
  const { t } = useTranslation()
  const path = spaceIntegrationPath(space) + "/bindings"
  const query = useQuery({
    queryKey: ["powercontext-binding", space, path],
    queryFn: ({ signal }) => loadTraceBindings(path, signal),
    retry: false,
    gcTime: 0,
  })
  if (query.error)
    return (
      <div role="alert" className="space-y-3">
        <p className="text-sm text-destructive">{query.error.message}</p>
        <Button
          variant="outline"
          disabled={query.isFetching}
          onClick={() => void query.refetch()}
        >
          {t("common.retry")}
        </Button>
      </div>
    )
  if (!query.data) return <p role="status">{t("pcOutcome.loading")}</p>
  return <BindingList space={space} connection={query.data} />
}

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

function SpaceConnection({ space }: { space: string }) {
  const { t } = useTranslation()
  const [configuring, setConfiguring] = useState(false)
  const path = spaceIntegrationPath(space) + "/connection"
  const query = useQuery({
    queryKey: ["powercontext-binding", space, path],
    queryFn: () => loadConnection(path),
    retry: false,
  })
  const check = useMutation({
    mutationFn: (revision: number) => testConnection(path, revision),
    retry: false,
  })
  if (query.error)
    return (
      <p role="alert" className="text-sm text-destructive">
        {query.error.message}
      </p>
    )
  if (!query.data) return <p role="status">{t("pcOutcome.loading")}</p>
  const { server, revision } = query.data
  const current = check.variables === revision
  const testing = current && check.isPending
  return (
    <>
      <section className="flex flex-wrap items-center gap-4 rounded-xl border bg-card p-4 sm:p-5">
        <div className="grid size-12 shrink-0 place-items-center rounded-xl border bg-background">
          <img
            src="/assets/agents/powercontext.png"
            alt=""
            className="size-8 object-contain"
          />
        </div>
        <div className="min-w-0 flex-[1_1_12rem]">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="font-semibold">{t("pcOutcome.spaceConnection")}</h2>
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
          <p className="mt-1 text-sm break-all text-muted-foreground">
            {server || t("pcOutcome.unconfigured")}
          </p>
          {current && check.isError && (
            <p role="alert" className="mt-1 text-sm text-destructive">
              {t(connectionErrorKey(check.error))}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {server && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={testing}
              onClick={() => check.mutate(revision)}
            >
              {testing ? <LoaderCircle className="animate-spin" /> : <Plug />}
              {t(testing ? "pcOutcome.testing" : "pcOutcome.testConnection")}
            </Button>
          )}
          <Dialog open={configuring} onOpenChange={setConfiguring}>
            <DialogTrigger asChild>
              <Button
                size="sm"
                variant={query.data.server ? "outline" : "default"}
              >
                <Settings2 />
                {t("pcOutcome.configureConnection")}
              </Button>
            </DialogTrigger>
            <DialogContent size="form" aria-describedby={undefined}>
              <DialogHeader>
                <DialogTitle>{t("pcOutcome.configureConnection")}</DialogTitle>
              </DialogHeader>
              <ConnectionForm
                key={query.data.revision}
                path={path}
                space={space}
                binding={query.data}
                onClose={() => setConfiguring(false)}
              />
            </DialogContent>
          </Dialog>
        </div>
      </section>
      <BindingList space={space} connection={query.data} />
    </>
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
  const change = useMutation({
    mutationFn: () =>
      saveBinding(path, {
        server,
        revision: binding.revision,
        ...(switching && bindingCount > 0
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
      className="grid gap-5 text-sm"
      onSubmit={(e) => {
        e.preventDefault()
        if (approved && !change.isPending) change.mutate()
      }}
    >
      <div className="grid gap-2">
        <label htmlFor="pc-server">PowerContext Server</label>
        <Input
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
            setClearToken(false)
            setToken("")
          }}
        />
        {serverHint && (
          <p id="pc-server-hint" className="text-xs text-muted-foreground">
            {serverHint}
          </p>
        )}
      </div>
      <div className="grid min-w-0 gap-2">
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
            hasSavedToken && !clearToken ? t("pcOutcome.keepToken") : ""
          }
        />
      </div>
      {approved && switching && bindingCount > 0 && (
        <p role="status" className="rounded-lg bg-muted p-3 text-sm">
          {t("pcOutcome.switchImpact", { total: bindingCount })}
        </p>
      )}
      {hasSavedToken && (
        <label className="flex items-center gap-2">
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
      {change.error && (
        <p role="alert" className="text-sm text-destructive">
          {t(connectionErrorKey(change.error))}
        </p>
      )}
      <DialogFooter>
        <Button
          type="button"
          variant="outline"
          onClick={onClose}
          disabled={change.isPending}
        >
          {t("common.cancel")}
        </Button>
        <Button type="submit" disabled={!approved || change.isPending}>
          {t(
            change.isPending
              ? "pcOutcome.verifying"
              : switching
                ? "pcOutcome.switchServer"
                : "pcOutcome.bind"
          )}
        </Button>
      </DialogFooter>
    </form>
  )
}

function BindingList({
  space,
  connection,
}: {
  space: string
  connection: SpaceConnectionSettings | TraceBindings
}) {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const settings =
    currentSpace?.permissions.includes("space.settings.manage") &&
    "server" in connection
      ? connection
      : null
  const canView = currentSpace?.permissions.includes(
    "telemetry.trace.read_sensitive"
  )
  const { agents, agentTypes, loading } = useAgent()
  const [editor, setEditor] = useState<{ agentId?: string } | null>(null)
  const editing = editor?.agentId
  const eligibleIds = new Set(
    agents.flatMap((a) =>
      a.uuid && a.status !== 0 && !isServiceIdentityAgent(a, agentTypes)
        ? [a.uuid]
        : []
    )
  )
  const byId = new Map(agents.map((a) => [a.uuid, a]))
  const label = (id: string) => {
    const agent = byId.get(id)
    return agent?.custom_name || agent?.name || agent?.agent_product || id
  }
  const rows = Object.entries(connection.agent_scopes).sort(
    ([a], [b]) => label(a).localeCompare(label(b)) || a.localeCompare(b)
  )
  const unbound = [...eligibleIds]
    .filter((id) => !connection.agent_scopes[id])
    .map((id) => ({ id, label: label(id) }))
  const addDisabledReason = !settings?.server
    ? t("pcOutcome.unconfigured")
    : loading
      ? t("pcOutcome.loading")
      : !unbound.length
        ? t("pcOutcome.noUnboundAgents")
        : ""
  return (
    <section className="space-y-4" aria-labelledby="pc-bindings-heading">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2
          id="pc-bindings-heading"
          className="flex items-center gap-2 text-base font-semibold"
        >
          {t("pcOutcome.bindingList")}{" "}
          <Badge variant="secondary">{rows.length}</Badge>
        </h2>
        {settings && (
          <Tooltip>
            <TooltipTrigger asChild>
              <span tabIndex={addDisabledReason ? 0 : undefined}>
                <Button
                  size="sm"
                  disabled={!!addDisabledReason}
                  onClick={() => setEditor({})}
                >
                  <Plus />
                  {t("pcOutcome.addBinding")}
                </Button>
              </span>
            </TooltipTrigger>
            {addDisabledReason && (
              <TooltipContent>{addDisabledReason}</TooltipContent>
            )}
          </Tooltip>
        )}
      </div>
      {rows.length ? (
        <div className="overflow-hidden rounded-xl border">
          <Table
            className="max-md:block md:table-fixed"
            aria-labelledby="pc-bindings-heading"
          >
            <TableHeader className="bg-muted/40 max-md:sr-only [&_th]:text-xs [&_th]:text-muted-foreground">
              <TableRow>
                <TableHead className="w-[34%] md:pl-15">Agent</TableHead>
                <TableHead>Scope ID</TableHead>
                <TableHead className="w-[30%] text-right md:pr-6">
                  {t("dashboard.rowActions")}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody className="max-md:block">
              {rows.map(([id, scope]) => {
                const agent = byId.get(id)
                const icon =
                  agent?.icon ||
                  agentTypes.find(
                    (type) => type.agent_product === agent?.agent_product
                  )?.icon
                return (
                  <TableRow
                    key={id}
                    className="max-md:grid max-md:grid-cols-[minmax(0,1fr)_auto] max-md:items-center max-md:gap-2 max-md:p-4 [&_td]:min-w-0 [&_td]:whitespace-normal max-md:[&_td]:p-0 md:[&_td]:py-4"
                  >
                    <TableCell>
                      <div className="flex items-center gap-3">
                        <span
                          aria-hidden="true"
                          className="grid size-9 shrink-0 place-items-center rounded-lg bg-muted/60"
                        >
                          {isImageIcon(icon) ? (
                            <img
                              src={icon!}
                              alt=""
                              className="size-5 object-contain"
                            />
                          ) : (
                            icon || (
                              <Bot className="size-5 text-muted-foreground" />
                            )
                          )}
                        </span>
                        <div className="min-w-0">
                          <span className="font-medium break-all">
                            {label(id)}
                          </span>
                          {label(id) !== id && (
                            <code className="mt-1 block text-xs break-all text-muted-foreground">
                              {id}
                            </code>
                          )}
                        </div>
                      </div>
                    </TableCell>
                    <TableCell className="max-md:col-span-2 max-md:row-start-2">
                      <div className="flex items-center gap-1">
                        <code className="min-w-0 text-sm break-all select-all">
                          {scope.id}
                        </code>
                        <TraceCopyButton
                          value={scope.id}
                          label={t("modelConnections.copy", {
                            field: "Scope ID",
                          })}
                          className="text-muted-foreground hover:text-foreground"
                        />
                      </div>
                    </TableCell>
                    <TableCell className="text-right max-md:col-span-2">
                      <div className="flex flex-wrap justify-end gap-1">
                        {canView && agent && eligibleIds.has(id) && (
                          <SavedTraces
                            key={connection.revision}
                            space={space}
                            agent={id}
                            name={label(id)}
                            product={agent.agent_product}
                            scope={scope.id}
                            revision={connection.revision}
                          />
                        )}
                        {settings && eligibleIds.has(id) && (
                          <Button
                            size="sm"
                            variant="ghost"
                            className="md:border-0"
                            onClick={() => setEditor({ agentId: id })}
                          >
                            <Pencil />
                            {t("common.edit")}
                          </Button>
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                )
              })}
            </TableBody>
          </Table>
        </div>
      ) : (
        <div className="grid justify-items-center gap-3 rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">
          <Link2 aria-hidden="true" className="size-6" />
          <p>
            {t(
              settings ? "pcOutcome.emptyBindings" : "pcOutcome.noTraceBindings"
            )}
          </p>
        </div>
      )}
      {settings &&
        editor &&
        (editing
          ? eligibleIds.has(editing) && connection.agent_scopes[editing]
          : !addDisabledReason) && (
          <Dialog
            open
            onOpenChange={(open) => {
              if (!open) setEditor(null)
            }}
          >
            <DialogContent size="form">
              <DialogHeader>
                <DialogTitle>
                  {editing
                    ? t("pcOutcome.editBinding", { agent: label(editing) })
                    : t("pcOutcome.addBinding")}
                </DialogTitle>
                <DialogDescription
                  className={editing ? "font-mono break-all" : undefined}
                >
                  {editing || t("pcOutcome.scopeHint")}
                </DialogDescription>
              </DialogHeader>
              <BindingForm
                key={connection.revision}
                editing={editing}
                unbound={unbound}
                space={space}
                binding={settings}
                onClose={() => setEditor(null)}
              />
            </DialogContent>
          </Dialog>
        )}
    </section>
  )
}

function BindingForm({
  binding,
  editing,
  unbound,
  space,
  onClose,
}: FormProps & {
  editing?: string
  unbound: { id: string; label: string }[]
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [selected, setSelected] = useState("")
  const agentId = editing ?? selected
  const currentScope = editing ? binding.agent_scopes[editing] : null
  const [scope, setScope] = useState(currentScope?.id ?? "")
  const change = useMutation({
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
      className="grid gap-4 text-sm"
      onSubmit={(e) => {
        e.preventDefault()
        if (canSave) change.mutate()
      }}
    >
      {!editing && (
        <div className="grid min-w-0 gap-2">
          <label htmlFor="pc-agent">Agent</label>
          <Select
            value={selected}
            disabled={change.isPending}
            onValueChange={(id) => {
              change.reset()
              setSelected(id)
            }}
          >
            <SelectTrigger id="pc-agent" className="w-full min-w-0">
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
      <label className="grid gap-2">
        Scope ID
        <Input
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
      {currentScope?.title &&
        currentScope.title !== currentScope.id &&
        scope.trim() === currentScope.id && (
          <p className="text-xs text-muted-foreground">
            {t("pcOutcome.scopeName", { name: currentScope.title })}
          </p>
        )}
      {change.error && (
        <p role="alert" className="text-sm text-destructive">
          {change.error.message}
        </p>
      )}
      <DialogFooter>
        <Button
          type="button"
          variant="ghost"
          onClick={onClose}
          disabled={change.isPending}
        >
          {t("common.cancel")}
        </Button>
        <Button type="submit" disabled={!canSave}>
          {t(change.isPending ? "pcOutcome.verifying" : "pcOutcome.bind")}
        </Button>
      </DialogFooter>
    </form>
  )
}
