import type { RefObject } from "react"
import { useTranslation } from "react-i18next"
import { AlertDialogContent } from "@/components/dialogs/AlertDialogContent"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"

// Replacing a draft and sending it are separate actions, even without excerpts.
export function QuestionDraftDialog({
  question,
  input,
  onCancel,
  onReplace,
}: {
  question: string
  input: RefObject<HTMLTextAreaElement | null>
  onCancel: () => void
  onReplace: () => void
}) {
  const { t } = useTranslation()
  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open) onCancel()
      }}
    >
      <AlertDialogContent
        onCloseAutoFocus={(event) => {
          if (input.current) {
            event.preventDefault()
            input.current.focus()
          }
        }}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>
            {t("traceAssistant.compose.replaceTitle")}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {t("traceAssistant.compose.replaceHelp")}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <p className="max-h-32 overflow-y-auto rounded-lg bg-muted p-3 text-sm [overflow-wrap:anywhere]">
          {question}
        </p>
        <AlertDialogFooter>
          <AlertDialogCancel>
            {t("traceAssistant.compose.keep")}
          </AlertDialogCancel>
          <AlertDialogAction data-testid="replace-draft" onClick={onReplace}>
            {t("traceAssistant.compose.replace")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
