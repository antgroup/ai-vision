import { useRef, type RefObject } from "react"
import { useTranslation } from "react-i18next"
import { ArrowUp, RotateCcw } from "lucide-react"
import { Button } from "@/components/ui/button"

export type AggregateDraft = {
  scope: "window" | "cost"
  text: string
}

export function AggregateComposer({
  scope,
  text,
  setText,
  onClear,
  onSubmit,
  disabled,
  inputRef,
}: AggregateDraft & {
  setText: (text: string) => void
  onClear?: () => void
  onSubmit: (question: string) => void
  inputRef?: RefObject<HTMLTextAreaElement | null>
  disabled?: boolean
}) {
  const { t } = useTranslation()
  const fallback = useRef<HTMLTextAreaElement>(null)
  const input = inputRef ?? fallback
  function submit() {
    if (!disabled && text.trim()) onSubmit(text.trim())
    input.current?.focus()
  }
  return (
    <footer className="mx-auto w-full max-w-xl shrink-0 space-y-2 p-4 pt-2">
      <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>{t("traceAssistant.aggregate.local")}</span>
        {onClear && (
          <Button
            type="button"
            size="xs"
            variant="ghost"
            onClick={() => {
              onClear()
              input.current?.focus()
            }}
          >
            <RotateCcw />
            {t("traceAssistant.clear")}
          </Button>
        )}
      </div>
      <div className="flex items-end gap-1.5 rounded-xl border bg-background p-2.5 focus-within:border-chart-1/70 focus-within:ring-2 focus-within:ring-chart-1/10">
        <textarea
          ref={input}
          disabled={disabled}
          data-testid="aggregate-input"
          aria-label={t("traceAssistant.question")}
          placeholder={t("traceAssistant.aggregate." + scope)}
          rows={2}
          maxLength={1000}
          className="min-w-0 flex-1 resize-none px-1 py-0.5 text-sm outline-none placeholder:text-muted-foreground"
          value={text}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              !event.shiftKey &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault()
              submit()
            }
          }}
        />
        <Button
          type="button"
          size="icon-sm"
          disabled={disabled || !text.trim()}
          aria-label={t("traceAssistant.send")}
          onClick={() => submit()}
        >
          <ArrowUp />
        </Button>
      </div>
    </footer>
  )
}
