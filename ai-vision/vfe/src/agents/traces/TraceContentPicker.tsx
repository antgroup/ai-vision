import { useId } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover"
import { TraceBadge } from "@/components/traces-otel/shared/TraceBadge"
import { cn } from "@/lib/utils"

import {
  TRACE_CONTENT_TYPES,
  type TraceContentFilter,
  type TraceContentType,
} from "./traceContentFilter"
import { traceToolbarControlClassName } from "./traceToolbarStyles"

export function TraceContentPicker({
  filter,
  onChange,
}: {
  filter?: TraceContentFilter
  onChange: (filter: TraceContentFilter | undefined) => void
}) {
  const { t } = useTranslation()
  const id = useId()
  const types = filter?.types ?? []
  const mode = filter?.mode ?? "all"
  const direction = filter?.direction ?? "any"
  function update(next: TraceContentFilter) {
    onChange(next.types.length || next.direction !== "any" ? next : undefined)
  }
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className={cn(
            traceToolbarControlClassName,
            filter &&
              "border-[var(--color-border-labs)] bg-[var(--color-bg-labs)] text-[var(--color-labs)]"
          )}
        >
          {t("traceContentFilter.label")}
          {types.length > 0 && (
            <span className="tabular-nums">{types.length}</span>
          )}
          <ChevronDown aria-hidden="true" className="size-3" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        collisionPadding={12}
        className="max-h-[min(70dvh,30rem,var(--radix-popover-content-available-height))] w-72 max-w-[calc(100vw-2rem)] space-y-3 overflow-y-auto p-3"
      >
        <fieldset>
          <legend className="mb-1.5 text-xs font-medium">
            {t("traceContentFilter.picker")}
          </legend>
          <div className="grid grid-cols-2 gap-x-1">
            {TRACE_CONTENT_TYPES.map((type) => (
              <label
                key={type}
                className="flex min-w-0 cursor-pointer items-center gap-2 rounded px-1 py-1.5 text-xs hover:bg-muted"
              >
                <input
                  type="checkbox"
                  className="size-3.5 shrink-0 accent-primary"
                  checked={types.includes(type)}
                  onChange={(event) =>
                    update({
                      types: TRACE_CONTENT_TYPES.filter((candidate) =>
                        candidate === type
                          ? event.target.checked
                          : types.includes(candidate)
                      ),
                      direction,
                      mode,
                    })
                  }
                />
                <span className="[overflow-wrap:anywhere]">
                  {t(`traceContent.topics.${type}`)}
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        {types.length > 1 && (
          <fieldset>
            <legend className="mb-1.5 text-xs font-medium">
              {t("traceContentFilter.combine")}
            </legend>
            <div className="flex flex-wrap gap-x-2 gap-y-1">
              {(["all", "any"] as const).map((choice) => (
                <label
                  key={choice}
                  className="inline-flex cursor-pointer items-center gap-1 text-xs"
                >
                  <input
                    type="radio"
                    className="size-3.5 shrink-0 accent-primary"
                    name={`${id}-content-mode`}
                    checked={mode === choice}
                    onChange={() => update({ types, direction, mode: choice })}
                  />
                  {t(`traceContentFilter.${choice}`)}
                </label>
              ))}
            </div>
          </fieldset>
        )}
        <fieldset>
          <legend className="mb-1.5 text-xs font-medium">
            {t("traceContentFilter.direction")}
          </legend>
          <div className="flex flex-wrap gap-x-3 gap-y-1">
            {(["any", "input", "output"] as const).map((choice) => (
              <label
                key={choice}
                className="inline-flex cursor-pointer items-center gap-1 text-xs"
              >
                <input
                  type="radio"
                  className="size-3.5 shrink-0 accent-primary"
                  name={`${id}-content-direction`}
                  checked={direction === choice}
                  onChange={() => update({ types, direction: choice, mode })}
                />
                {t(`traceContentFilter.directions.${choice}`)}
              </label>
            ))}
          </div>
        </fieldset>
        <p className="text-xs text-muted-foreground">
          {t("traceContentFilter.hint")}
        </p>
        {filter && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onChange(undefined)}
          >
            {t("traceContentFilter.clear")}
          </Button>
        )}
      </PopoverContent>
    </Popover>
  )
}

export function TraceContentMatchBadges({
  types,
}: {
  types?: TraceContentType[]
}) {
  const { t } = useTranslation()
  const matched =
    types && TRACE_CONTENT_TYPES.filter((type) => types.includes(type))
  if (!matched?.length) return null
  return (
    <div
      role="group"
      aria-label={t("traceContentFilter.matched")}
      className="mt-1 flex flex-wrap gap-1"
    >
      {matched.map((type) => (
        <TraceBadge key={type}>{t(`traceContent.topics.${type}`)}</TraceBadge>
      ))}
    </div>
  )
}
