import { useId, useRef } from "react"
import { useTranslation } from "react-i18next"
import { Check, ChevronDown, ChevronRight } from "lucide-react"

import { TraceContentIcon } from "@/components/traces/shared/TraceContentMarker"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"

import {
  TRACE_ACTIVITY_TYPES,
  TRACE_CONTENT_TYPES,
  TRACE_FILE_TYPES,
  type TraceContentFilter,
  type TraceContentType,
} from "./traceContentFilter"
import { traceToolbarControlClassName } from "./traceToolbarStyles"

function ChoiceBar<T extends string>({
  label,
  choices,
  value,
  labelFor,
  onChange,
}: {
  label: string
  choices: readonly T[]
  value: T
  labelFor: (choice: T) => string
  onChange: (choice: T) => void
}) {
  const name = useId()
  return (
    <div
      role="radiogroup"
      aria-labelledby={name}
      className="flex flex-wrap items-center gap-x-3 gap-y-1.5"
    >
      <span id={name} className="text-xs font-medium">
        {label}
      </span>
      <div className="flex min-w-0 flex-[1_1_10rem] rounded-md border border-input bg-muted/40 p-0.5">
        {choices.map((choice) => (
          <label key={choice} className="relative flex min-w-0 flex-1">
            <input
              type="radio"
              name={name}
              checked={value === choice}
              onChange={() => onChange(choice)}
              className="peer absolute inset-0 size-full cursor-pointer opacity-0"
            />
            <span className="flex min-h-7 w-full items-center justify-center rounded px-1.5 text-center text-xs text-muted-foreground peer-checked:bg-background peer-checked:font-medium peer-checked:text-foreground peer-checked:shadow-sm peer-hover:text-foreground peer-focus-visible:ring-2 peer-focus-visible:ring-ring">
              {labelFor(choice)}
            </span>
          </label>
        ))}
      </div>
    </div>
  )
}

export function TraceContentPicker({
  filter,
  expanded,
  onExpandedChange,
  onChange,
}: {
  filter?: TraceContentFilter
  expanded: boolean
  onExpandedChange: (expanded: boolean) => void
  onChange: (filter: TraceContentFilter | undefined) => void
}) {
  const { t } = useTranslation()
  const panelId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const types = filter?.types ?? []
  const mode = filter?.mode ?? "all"
  const direction = filter?.direction ?? "any"
  function update(next: TraceContentFilter) {
    onChange(next.types.length || next.direction !== "any" ? next : undefined)
  }

  function typeOption(type: TraceContentType) {
    const checked = types.includes(type)
    return (
      <label
        key={type}
        className={cn(
          "relative flex min-h-7 min-w-0 cursor-pointer items-center gap-1.5 rounded-md px-1.5 text-xs hover:bg-muted has-focus-visible:ring-2 has-focus-visible:ring-ring pointer-coarse:min-h-8",
          checked && "bg-muted/60 font-medium"
        )}
      >
        <input
          type="checkbox"
          checked={checked}
          className="absolute inset-0 size-full cursor-pointer opacity-0"
          onChange={(event) =>
            update({
              types: TRACE_CONTENT_TYPES.filter((candidate) =>
                candidate === type
                  ? event.currentTarget.checked
                  : types.includes(candidate)
              ),
              direction,
              mode,
            })
          }
        />
        <TraceContentIcon type={type} className="text-muted-foreground" />
        <span className="min-w-0 break-words">
          {t(`traceContent.topics.${type}`)}
        </span>
        {checked && (
          <Check aria-hidden="true" className="ml-auto size-3.5 shrink-0" />
        )}
      </label>
    )
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-2">
        <Button
          ref={triggerRef}
          type="button"
          variant="outline"
          size="sm"
          className={traceToolbarControlClassName}
          aria-expanded={expanded}
          aria-controls={panelId}
          onClick={() => onExpandedChange(!expanded)}
        >
          {t("traceContentFilter.picker")}
          {expanded ? (
            <ChevronDown aria-hidden="true" className="size-3" />
          ) : (
            <ChevronRight aria-hidden="true" className="size-3" />
          )}
        </Button>
        {filter && (
          <Button
            type="button"
            variant="ghost"
            size="xs"
            className="text-muted-foreground"
            aria-label={t("traceContentFilter.clear")}
            onClick={() => {
              onChange(undefined)
              triggerRef.current?.focus()
            }}
          >
            {t("traceContentFilter.clearShort")}
          </Button>
        )}
      </div>
      <div id={panelId} hidden={!expanded} className="space-y-2 border-b pb-2">
        <fieldset>
          <legend className="mb-1 text-xs font-medium">
            {t("traceContentFilter.files")}
          </legend>
          <div className="grid grid-cols-2 gap-x-1">
            {TRACE_FILE_TYPES.map(typeOption)}
          </div>
        </fieldset>
        <ChoiceBar
          label={t("traceContentFilter.direction")}
          choices={["any", "input", "output"] as const}
          value={direction}
          labelFor={(choice) => t(`traceContentFilter.directions.${choice}`)}
          onChange={(choice) => update({ types, direction: choice, mode })}
        />
        <div className="border-t pt-2">
          <fieldset>
            <legend className="mb-1 text-xs font-medium">
              {t("traceContentFilter.activity")}
            </legend>
            <div className="grid grid-cols-2 gap-x-1">
              {TRACE_ACTIVITY_TYPES.map(typeOption)}
            </div>
          </fieldset>
        </div>
        {types.length > 1 && (
          <div className="space-y-1.5 border-t pt-2">
            <ChoiceBar
              label={t("traceContentFilter.combine")}
              choices={["all", "any"] as const}
              value={mode}
              labelFor={(choice) => t(`traceContentFilter.${choice}`)}
              onChange={(choice) => update({ types, direction, mode: choice })}
            />
            <p className="text-xs leading-relaxed text-muted-foreground">
              {t("traceContentFilter.hint")}
            </p>
          </div>
        )}
      </div>
    </div>
  )
}
