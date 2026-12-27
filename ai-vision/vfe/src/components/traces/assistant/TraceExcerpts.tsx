import { useTranslation } from "react-i18next"
import { Paperclip, X } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Popover,
  PopoverAnchor,
  PopoverTrigger,
  PopoverContent,
} from "@/components/ui/popover"
import type { Excerpts } from "./answers"

// Show exactly the prefix that would be sent. Do not serialize objects, expand
// media, or fall back to a child span when the trace itself has no text.
function excerpt(value: unknown) {
  if (typeof value !== "string") return undefined
  const text = Array.from(value.slice(0, 3000)).slice(0, 1500).join("")
  return text.trim() ? text : undefined
}

export function TraceExcerpts({
  preview,
  selected,
  onChange,
  disabled,
}: {
  preview: { input: unknown; output: unknown }
  selected: Excerpts
  onChange: (value: Excerpts) => void
  disabled: boolean
}) {
  const { t } = useTranslation()
  const choices = {
    input: excerpt(preview.input),
    output: excerpt(preview.output),
  }
  if (!choices.input && !choices.output) return null
  const attached = Object.keys(selected).length
  return (
    <>
      <Popover>
        <PopoverTrigger asChild>
          <Button
            variant={attached ? "secondary" : "ghost"}
            size="xs"
            type="button"
            disabled={disabled}
            data-testid="trace-excerpts"
          >
            <Paperclip aria-hidden="true" />
            {attached
              ? t("traceAssistant.attached", { count: attached })
              : t("traceAssistant.attach")}
          </Button>
        </PopoverTrigger>
        {/* Keep the picker above the editor even when the toolbar wraps. */}
        <PopoverAnchor
          aria-hidden="true"
          className="pointer-events-none absolute inset-0"
        />
        <PopoverContent
          aria-label={t("traceAssistant.attach")}
          side="top"
          align="center"
          sideOffset={8}
          className="max-h-[min(60dvh,var(--radix-popover-content-available-height))] w-[min(25rem,var(--radix-popover-trigger-width))] gap-3 overflow-auto rounded-xl"
        >
          <p className="text-xs text-muted-foreground">
            {t("traceAssistant.review")}
          </p>
          {(["input", "output"] as const).map((field) => {
            const text = choices[field]
            if (!text) return null
            return (
              <div key={field} className="space-y-1">
                <label className="flex items-center gap-2 font-medium">
                  <input
                    type="checkbox"
                    checked={selected[field] === text}
                    onChange={(event) => {
                      const next = { ...selected }
                      if (event.target.checked) next[field] = text
                      else delete next[field]
                      onChange(next)
                    }}
                  />
                  {t(`traceSearch.types.${field}`)}
                  {text !== preview[field] && (
                    <span className="text-xs text-muted-foreground">
                      {t("traceAssistant.truncated")}
                    </span>
                  )}
                </label>
                <pre className="max-h-28 overflow-auto rounded-md bg-muted p-2 text-xs [overflow-wrap:anywhere] whitespace-pre-wrap">
                  {text}
                </pre>
              </div>
            )
          })}
        </PopoverContent>
      </Popover>
      {(["input", "output"] as const).map((field) => {
        if (!selected[field]) return null
        const label = t(`traceSearch.types.${field}`)
        return (
          <button
            key={field}
            type="button"
            data-testid={"remove-excerpt-" + field}
            aria-label={t("traceAssistant.compose.remove", { field: label })}
            className="inline-flex min-h-6 items-center gap-1 rounded-md bg-muted px-2 text-xs hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
            disabled={disabled}
            onClick={() => {
              const next = { ...selected }
              delete next[field]
              onChange(next)
            }}
          >
            {label}
            <X aria-hidden="true" className="size-3" />
          </button>
        )
      })}
    </>
  )
}
