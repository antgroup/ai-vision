import { useId, useState } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown, CircleHelp, Plus, X } from "lucide-react"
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
  onSelect,
}: {
  value?: string
  label: string
  choices: CategoryOption[]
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
          variant="outline"
          size="lg"
          className="max-w-full"
        >
          <span className="truncate">{selected?.label || value || label}</span>
          {value ? <ChevronDown /> : <Plus />}
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        aria-label={label}
        className="max-w-[calc(100vw-2rem)] p-1"
      >
        <Command label={searchLabel} shouldFilter={false}>
          <CommandInput
            placeholder={searchLabel}
            value={query}
            onValueChange={setQuery}
            maxLength={80}
          />
          <CommandList>
            {matches.map(({ key, label }) => (
              <CommandItem
                key={key}
                value={key}
                data-checked={key === value}
                onSelect={() => choose(key)}
              >
                {label}
              </CommandItem>
            ))}
            {name &&
              !choices.some(
                ({ key, label }) => key === name || label === name
              ) && (
                <CommandItem value={name} onSelect={() => choose(name)}>
                  <Plus />
                  {t("diagnose.diagnoser.management.createCategory", { name })}
                </CommandItem>
              )}
          </CommandList>
        </Command>
      </PopoverContent>
    </Popover>
  )
}

export function ManagementStatusSelect({
  id,
  status,
  onStatus,
  disabled,
}: {
  id?: string
  status: ManagementStatus | "unknown"
  onStatus: (value: ManagementStatus) => void
  disabled?: boolean
}) {
  const { t } = useTranslation()
  return (
    <Select
      value={status}
      disabled={disabled}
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
        className="w-(--radix-select-trigger-width) rounded-[1.25rem] ring-border dark:ring-border"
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
              className="min-h-10 data-[state=checked]:bg-accent"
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
  return (
    <div className="grid gap-4 sm:grid-cols-[minmax(9rem,1fr)_2fr]">
      <div className="grid content-start gap-2">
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
        <div className="flex flex-wrap items-center gap-1.5">
          {(path.length < 8 ? [...path, ""] : path).map((value, index) => {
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
              <CategoryLevel
                key={index}
                value={value}
                choices={choices}
                label={
                  index === 0
                    ? t("diagnose.diagnoser.management.selectFirst")
                    : t("diagnose.diagnoser.management.addLevel")
                }
                onSelect={(choice) => {
                  if (choice !== value) onPath([...prefix, choice])
                }}
              />
            )
          })}
          {path.length > 1 && (
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label={t("diagnose.diagnoser.management.removeLevel")}
              onClick={() => onPath(path.slice(0, -1))}
            >
              <X />
            </Button>
          )}
        </div>
      </div>
    </div>
  )
}
