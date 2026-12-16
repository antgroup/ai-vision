import { useMutation, useQueryClient } from "@tanstack/react-query"
import { ChevronDown, Loader2 } from "lucide-react"
import { useId } from "react"
import { useTranslation } from "react-i18next"
import { toast } from "sonner"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { cn } from "@/lib/utils"
import { builtinRuleSource } from "../builtinDiagnoserPolicy"
import { updateDiagnoser } from "../diagnoserApi"
import type { DiagnoserDTO } from "../types"
import {
  managementStatus,
  managementStatuses,
  statusKeys,
  type ManagementStatus,
} from "./management"

const dotColor = {
  上线: "bg-emerald-500",
  调试中: "bg-amber-500",
  下线: "bg-muted-foreground/60",
}

export function DiagnoserStatusMenu({
  target,
  name,
}: {
  target: DiagnoserDTO
  name: string
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const labelId = useId()
  const current = managementStatus(target.spec.status)
  const save = useMutation({
    mutationFn: (status: ManagementStatus) =>
      updateDiagnoser(
        target.space_uuid,
        target.uuid,
        target.type === "custom" && !builtinRuleSource(target.spec)
          ? { spec_patch: { status } }
          : { spec: { status } },
        target.agent_uuid
      ),
    onSuccess: () =>
      client.invalidateQueries({
        queryKey: ["diagnosers", target.space_uuid, target.agent_uuid],
      }),
    onError: (error) => toast.error(error.message),
  })
  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={t("diagnose.diagnoser.management.changeStatusTitle", {
            name,
          })}
          title={t("diagnose.diagnoser.management.statusHelp")}
          aria-describedby={labelId}
          disabled={save.isPending}
          aria-busy={save.isPending}
          className={cn(
            "inline-flex h-6 cursor-pointer items-center gap-0.5 rounded-md bg-muted px-1.5 text-xs transition-colors hover:ring-1 hover:ring-current/30 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:cursor-wait data-[state=open]:ring-1 data-[state=open]:ring-current/30",
            current === "上线" &&
              "bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
            current === "调试中" &&
              "bg-amber-500/10 text-amber-700 dark:text-amber-400"
          )}
        >
          <span id={labelId}>{t(statusKeys[current])}</span>
          {save.isPending ? (
            <Loader2 className="size-3 animate-spin" />
          ) : (
            <ChevronDown className="size-3" />
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        aria-label={t("diagnose.diagnoser.management.changeStatus")}
        className="min-w-36 rounded-xl p-1"
        align="start"
        sideOffset={6}
      >
        <DropdownMenuRadioGroup value={current}>
          {managementStatuses.map((value) => (
            <DropdownMenuRadioItem
              key={value}
              value={value}
              className="min-h-9 cursor-pointer rounded-lg text-sm font-normal"
              onSelect={() => {
                if (value !== current && !save.isPending) save.mutate(value)
              }}
            >
              <span className={cn("size-2 rounded-full", dotColor[value])} />
              {t(statusKeys[value])}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
