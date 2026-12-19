import { useLocation } from "react-router-dom"
import { Fragment, useRef, useState } from "react"
import { useIsMutating, useQuery } from "@tanstack/react-query"
import { Bot, ChevronDown, Link2, Pencil, Plus } from "lucide-react"
import { isImageIcon } from "@/agents/lib/agentProducts"
import { TraceCopyButton } from "@/components/traces/shared/TraceTextContent"
import { Badge } from "@/components/ui/badge"
import { useTranslation } from "react-i18next"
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
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip"
import {
  spaceIntegrationPath,
  loadConnection,
  loadTraceBindings,
  type TraceBindings,
  type SpaceConnectionSettings,
} from "@/features/powercontext/api"
import {
  BindingForm,
  SpaceConnection,
} from "@/features/powercontext/PowerContextConnection"
import { SavedTraces } from "@/features/powercontext/SavedTraces"

export default function PowerContextPage() {
  const { t } = useTranslation()
  const { currentSpace } = useSpace()
  const canManage = currentSpace?.permissions.includes("space.settings.manage")
  const canView = currentSpace?.permissions.includes(
    "telemetry.trace.read_sensitive"
  )
  if (!currentSpace) return null
  if (!canManage && !canView) return <p>{t("pcOutcome.noAccess")}</p>
  return (
    <PowerContextContent
      key={currentSpace.id}
      space={currentSpace.id}
      manage={!!canManage}
    />
  )
}

function PowerContextContent({
  space,
  manage,
}: {
  space: string
  manage: boolean
}) {
  const { t } = useTranslation()
  const path =
    spaceIntegrationPath(space) + (manage ? "/connection" : "/bindings")
  const query = useQuery<SpaceConnectionSettings | TraceBindings>({
    queryKey: ["powercontext-binding", space, path],
    queryFn: ({ signal }) =>
      manage ? loadConnection(path) : loadTraceBindings(path, signal),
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

type Panel =
  | { kind: "connection" | "add" }
  | { kind: "edit" | "history"; id: string }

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
  const { state } = useLocation()
  const [panel, setPanel] = useState<Panel | null>(() =>
    canView &&
    state?.space === space &&
    connection.agent_scopes[state.savedAgent]
      ? { kind: "history", id: state.savedAgent }
      : null
  )
  const opener = useRef<HTMLButtonElement | null>(null)
  const busy = useIsMutating({ mutationKey: ["powercontext-write", space] }) > 0
  function close() {
    setPanel(null)
    opener.current?.focus()
  }
  function toggle(trigger: HTMLButtonElement, next: Panel) {
    if (
      panel?.kind === next.kind &&
      (!("id" in next) || ("id" in panel && panel.id === next.id))
    )
      return close()
    opener.current = trigger
    setPanel(next)
  }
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
    <div
      className="space-y-5"
      onKeyDown={(event) => {
        if (
          panel &&
          event.key === "Escape" &&
          !busy &&
          !event.defaultPrevented &&
          event.currentTarget.contains(event.target as Node)
        ) {
          event.preventDefault()
          close()
        }
      }}
    >
      {settings && (
        <SpaceConnection
          space={space}
          binding={settings}
          configuring={panel?.kind === "connection"}
          busy={busy}
          onConfigure={(trigger) => toggle(trigger, { kind: "connection" })}
          onClose={close}
        />
      )}
      <section className="space-y-3" aria-labelledby="pc-bindings-heading">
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
                    variant={
                      addDisabledReason || panel?.kind === "add"
                        ? "outline"
                        : "default"
                    }
                    disabled={!!addDisabledReason || busy}
                    aria-expanded={panel?.kind === "add"}
                    onClick={(event) =>
                      toggle(event.currentTarget, { kind: "add" })
                    }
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
        {settings && panel?.kind === "add" && !addDisabledReason && (
          <div className="rounded-xl border p-4">
            <BindingForm
              key={connection.revision}
              space={space}
              unbound={unbound}
              binding={settings}
              onClose={close}
            />
          </div>
        )}
        {rows.length ? (
          <div className="@container">
            <Table
              className="@max-3xl:block @3xl:table-fixed"
              aria-labelledby="pc-bindings-heading"
            >
              <TableHeader className="bg-muted/50 @max-3xl:sr-only [&_th]:h-9 [&_th]:text-xs [&_th]:text-muted-foreground">
                <TableRow className="border-none">
                  <TableHead className="w-[35%] rounded-l-lg pl-4">
                    Agent
                  </TableHead>
                  <TableHead>Scope ID</TableHead>
                  <TableHead className="w-[29%] rounded-r-lg pr-4 text-right">
                    {t("dashboard.rowActions")}
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody className="@max-3xl:block">
                {rows.map(([id, scope]) => {
                  const agent = byId.get(id)
                  const icon =
                    agent?.icon ||
                    agentTypes.find(
                      (type) => type.agent_product === agent?.agent_product
                    )?.icon
                  const readable = canView && agent && eligibleIds.has(id)
                  const editable = settings && eligibleIds.has(id)
                  const viewing =
                    readable && panel?.kind === "history" && panel.id === id
                  const editing =
                    editable && panel?.kind === "edit" && panel.id === id
                  return (
                    <Fragment key={id}>
                      <TableRow className="@max-3xl:grid @max-3xl:grid-cols-[minmax(0,1fr)] @max-3xl:gap-2 @max-3xl:py-4 [&_td]:min-w-0 [&_td]:whitespace-normal @max-3xl:[&_td]:p-0 @3xl:[&_td]:py-4">
                        <TableCell className="pl-4">
                          <div className="flex items-center gap-2.5">
                            <span
                              aria-hidden="true"
                              className="grid size-8 shrink-0 place-items-center rounded-lg bg-muted/60"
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
                                <code className="mt-0.5 block text-xs break-all text-muted-foreground">
                                  {id}
                                </code>
                              )}
                            </div>
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex items-center gap-1">
                            <span className="mr-1 shrink-0 text-xs text-muted-foreground @3xl:hidden">
                              Scope ID
                            </span>
                            <code className="min-w-0 break-all select-all">
                              {scope.id}
                            </code>
                            <TraceCopyButton
                              value={scope.id}
                              label={t("modelConnections.copy", {
                                field: "Scope ID",
                              })}
                              className="shrink-0 text-muted-foreground hover:text-foreground"
                            />
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap justify-end gap-1">
                            {readable && (
                              <Button
                                size="sm"
                                variant="ghost"
                                aria-expanded={!!viewing}
                                disabled={busy}
                                onClick={(event) =>
                                  toggle(event.currentTarget, {
                                    kind: "history",
                                    id,
                                  })
                                }
                              >
                                {t("pcOutcome.viewSaved")}
                                <ChevronDown
                                  className={viewing ? "rotate-180" : ""}
                                />
                              </Button>
                            )}
                            {editable && (
                              <Button
                                size="sm"
                                variant="ghost"
                                aria-expanded={!!editing}
                                disabled={busy}
                                onClick={(event) =>
                                  toggle(event.currentTarget, {
                                    kind: "edit",
                                    id,
                                  })
                                }
                              >
                                <Pencil />
                                {t("common.edit")}
                              </Button>
                            )}
                          </div>
                        </TableCell>
                      </TableRow>
                      {(editing || viewing) && (
                        <TableRow className="hover:bg-transparent @max-3xl:block">
                          <TableCell
                            colSpan={3}
                            className="p-4 whitespace-normal @max-3xl:block @max-3xl:px-0"
                          >
                            {editing && settings && (
                              <BindingForm
                                key={connection.revision}
                                editing={{ id, name: label(id) }}
                                unbound={unbound}
                                space={space}
                                binding={settings}
                                onClose={close}
                              />
                            )}
                            {viewing && agent && (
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
                          </TableCell>
                        </TableRow>
                      )}
                    </Fragment>
                  )
                })}
              </TableBody>
            </Table>
          </div>
        ) : panel?.kind === "add" ? null : (
          <div className="grid justify-items-center gap-3 rounded-xl border border-dashed p-8 text-center text-sm text-muted-foreground">
            <Link2 aria-hidden="true" className="size-6" />
            <p>
              {t(
                settings
                  ? "pcOutcome.emptyBindings"
                  : "pcOutcome.noTraceBindings"
              )}
            </p>
          </div>
        )}
      </section>
    </div>
  )
}
