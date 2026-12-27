import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import {
  ChevronDown,
  ChevronRight,
  CircleHelp,
  Folder,
  Plus,
  CornerLeftUp,
} from "lucide-react"
import { cn } from "@/lib/utils"
import {
  Command,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import { Button } from "@/components/ui/button"
import {
  Select,
  SelectContent,
  SelectGroup,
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
  type CategoryOption,
  statusKeys,
  type ManagementStatus,
} from "./management"

const statusChoices = ["调试中", "上线", "下线"] as const
const statusColors = {
  调试中: "bg-amber-500/15 text-amber-700! dark:text-amber-400!",
  上线: "bg-emerald-500/15 text-emerald-700! dark:text-emerald-400!",
  下线: "bg-muted text-muted-foreground!",
  unknown: "bg-muted text-muted-foreground!",
}

function FieldHelp({ title, text }: { title: string; text: string }) {
  const { t } = useTranslation()
  return (
    <Tooltip disableHoverableContent>
      <TooltipTrigger asChild>
        <Button
          type="button"
          size="icon-xs"
          variant="ghost"
          className="size-4"
          aria-label={t("diagnose.diagnoser.form.sectionHelp", { title })}
        >
          <CircleHelp className="size-4" />
        </Button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        sideOffset={6}
        className="max-w-[min(25rem,90vw)]"
      >
        {text}
      </TooltipContent>
    </Tooltip>
  )
}

function CategoryLevel({
  value,
  label,
  choices,
  isFirst,
  isCurrent,
  onSelect,
  onRemove,
}: {
  value?: string
  label: string
  choices: CategoryOption[]
  isFirst: boolean
  isCurrent: boolean
  onRemove?: () => void
  onSelect: (name: string) => void
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  const name = query.trim()
  const search = name.toLocaleLowerCase()
  const selected = choices.find((choice) => choice.key === value)
  const matches = choices.filter(
    ({ key, label }) =>
      key.toLocaleLowerCase().includes(search) ||
      label.toLocaleLowerCase().includes(search)
  )
  const displayLabel = selected?.label || value || label
  const addLevel = !isFirst && !value
  const searchLabel = t("diagnose.diagnoser.management.findCategory")
  function choose(next: string) {
    onSelect(next)
    setOpen(false)
  }
  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (next) setQuery("")
      }}
    >
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-label={displayLabel}
          title={displayLabel}
          className={cn(
            "max-w-full min-w-0 shrink gap-1.5 rounded-lg px-1.5 font-normal text-muted-foreground hover:bg-background aria-expanded:bg-background",
            isCurrent && "font-medium text-foreground",
            isFirst && !value && "w-full justify-start",
            addLevel &&
              "size-7 rounded-full bg-background p-0 text-foreground shadow-xs hover:ring-1 hover:ring-border"
          )}
        >
          {addLevel ? (
            <Plus className="size-4" />
          ) : (
            <>
              {isFirst && <Folder className="size-4 text-muted-foreground" />}
              <span className="truncate">{displayLabel}</span>
              {!value && <ChevronDown className="ml-auto" />}
            </>
          )}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align={addLevel ? "end" : "start"}
        sideOffset={addLevel ? 14 : 12}
        collisionPadding={12}
        aria-label={displayLabel}
        className="max-w-[calc(100vw-2rem)] gap-0 rounded-2xl p-1 data-closed:hidden"
      >
        <Command
          label={searchLabel}
          shouldFilter={false}
          className="searchable-command"
        >
          <CommandInput
            placeholder={searchLabel}
            value={query}
            onValueChange={setQuery}
            maxLength={80}
          />
          <CommandList
            className="overscroll-contain"
            onWheel={(event) => event.stopPropagation()}
            onTouchMove={(event) => event.stopPropagation()}
          >
            {matches.map(({ key, label }) => (
              <CommandItem
                key={key}
                value={key}
                data-checked={key === value}
                onSelect={() => choose(key)}
              >
                <span className="wrap-anywhere">{label}</span>
              </CommandItem>
            ))}
            {name &&
              !choices.some(
                ({ key, label }) => key === name || label === name
              ) && (
                <CommandItem value={name} onSelect={() => choose(name)}>
                  <Plus />
                  <span className="wrap-anywhere">
                    {t("diagnose.diagnoser.management.createCategory", {
                      name,
                    })}
                  </span>
                </CommandItem>
              )}
          </CommandList>
        </Command>
        {onRemove && !name && (
          <div className="mt-1 border-t pt-1">
            <Button
              type="button"
              variant="ghost"
              className="w-full justify-start text-muted-foreground"
              onClick={() => {
                setOpen(false)
                onRemove()
              }}
            >
              <CornerLeftUp />
              {t("diagnose.diagnoser.management.removeLevel")}
            </Button>
          </div>
        )}
      </PopoverContent>
    </Popover>
  )
}

function ManagementStatusSelect({
  id,
  status,
  onStatus,
}: {
  id?: string
  status: ManagementStatus | "unknown"
  onStatus: (value: ManagementStatus) => void
}) {
  const { t } = useTranslation()
  return (
    <Select
      value={status}
      onValueChange={(value) => onStatus(value as ManagementStatus)}
    >
      <SelectTrigger
        id={id}
        aria-label={t("diagnose.diagnoser.management.status")}
        className="w-full rounded-full bg-muted px-3.5 data-[size=default]:h-10"
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent
        position="popper"
        align="start"
        sideOffset={4}
        className="w-(--radix-select-trigger-width) rounded-2xl ring-border dark:ring-border [&_[data-radix-select-viewport]]:min-w-0"
      >
        <SelectGroup>
          {(status === "unknown"
            ? ["unknown" as const, ...statusChoices]
            : statusChoices
          ).map((value) => (
            <SelectItem
              key={value}
              value={value}
              disabled={value === "unknown"}
              className="min-h-10 cursor-pointer rounded-lg"
            >
              <span
                className={`inline-flex items-center rounded-md px-2.5 py-0.5 text-xs leading-5 font-semibold ${statusColors[value]}`}
              >
                {t(statusKeys[value])}
              </span>
            </SelectItem>
          ))}
        </SelectGroup>
      </SelectContent>
    </Select>
  )
}

export function ManagementFields({
  status,
  onStatus,
  path,
  onPath,
  options,
  categoryRequired = true,
}: {
  status: ManagementStatus | "unknown"
  onStatus: (value: ManagementStatus) => void
  path: string[]
  onPath: (value: string[]) => void
  categoryRequired?: boolean
  options: CategoryOption[]
}) {
  const { t } = useTranslation()
  const id = useId()
  const canAddLevel = path.length < 8
  return (
    <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_10rem]">
      <div
        role="group"
        aria-labelledby={id}
        className="grid min-w-0 content-start gap-2"
      >
        <div className="flex items-center gap-1 text-sm font-medium text-muted-foreground">
          <span id={id}>
            {t("diagnose.diagnoser.filterCategory")}{" "}
            {categoryRequired && <span className="text-destructive">*</span>}
          </span>
          <FieldHelp
            title={t("diagnose.diagnoser.filterCategory")}
            text={t("diagnose.diagnoser.management.categoryHelp")}
          />
        </div>
        <div
          className={cn(
            "relative flex min-h-10 min-w-0 flex-wrap items-center gap-y-1 rounded-2xl bg-muted py-1 pr-2 pl-1.5",
            canAddLevel && path.length > 0 && "pr-11"
          )}
        >
          {(canAddLevel ? [...path, ""] : path).map((value, index) => {
            const prefix = path.slice(0, index)
            const siblings = prefix.reduce(
              (nodes, key) =>
                nodes.find((node) => node.key === key)?.children ?? [],
              options
            )
            const choices =
              value && !siblings.some((node) => node.key === value)
                ? [...siblings, { key: value, label: value }]
                : siblings
            return (
              <div
                key={index}
                className={cn(
                  "flex max-w-full min-w-0 items-center",
                  !value &&
                    (index === 0 ? "flex-1" : "absolute top-1.5 right-2")
                )}
              >
                {index > 0 && value && (
                  <ChevronRight
                    aria-hidden
                    className="size-3.5 shrink-0 text-muted-foreground/70"
                  />
                )}
                <CategoryLevel
                  value={value}
                  choices={choices}
                  isFirst={index === 0}
                  isCurrent={index === path.length - 1}
                  label={
                    index === 0
                      ? t("diagnose.diagnoser.management.selectFirst")
                      : t("diagnose.diagnoser.management.addLevel")
                  }
                  onSelect={(choice) => {
                    if (choice !== value) onPath([...prefix, choice])
                  }}
                  onRemove={
                    index > 0 && index === path.length - 1
                      ? () => onPath(prefix)
                      : undefined
                  }
                />
              </div>
            )
          })}
        </div>
      </div>
      <div className="grid min-w-0 content-start gap-2">
        <div className="flex items-center gap-1 text-sm font-medium text-muted-foreground">
          <label htmlFor={id + "-status"}>
            {t("diagnose.diagnoser.management.status")}
          </label>
          <FieldHelp
            title={t("diagnose.diagnoser.management.status")}
            text={t("diagnose.diagnoser.management.statusHelp")}
          />
        </div>
        <ManagementStatusSelect
          id={id + "-status"}
          status={status}
          onStatus={onStatus}
        />
      </div>
    </div>
  )
}
