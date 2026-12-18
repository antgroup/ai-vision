import type { ReactNode } from "react"
import { useTranslation } from "react-i18next"

import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { DiagnoserFormSection } from "./DiagnoserFormSection"

interface PromptSectionProps {
  title: string
  help?: string
  enabled?: boolean
  toggle?: ReactNode
  required?: boolean
  system: ReactNode
  children: ReactNode
}

/** Each stage owns its selection. Both open on the task the author wrote. */
export function PromptSection({
  title,
  help,
  enabled = true,
  toggle,
  required,
  system,
  children,
}: PromptSectionProps) {
  const { t } = useTranslation()
  return (
    <Tabs defaultValue="user" className="@container/prompt min-w-0">
      <DiagnoserFormSection
        title={title}
        help={help}
        headingExtra={toggle}
        actions={
          enabled && (
            <TabsList
              aria-label={title}
              className="w-full max-w-full rounded-xl group-data-horizontal/tabs:h-auto @md/prompt:w-fit"
            >
              {(["system", "user"] as const).map((role) => (
                <TabsTrigger
                  key={role}
                  value={role}
                  className="h-auto min-h-8 min-w-0 gap-1 rounded-lg px-1 text-xs leading-5 wrap-anywhere whitespace-normal @md/prompt:flex-auto @md/prompt:px-3 data-active:shadow-xs"
                >
                  {t(`diagnose.diagnoser.llmExecution.${role}`)}
                  {required && role === "user" && (
                    <span aria-hidden="true" className="text-destructive">
                      *
                    </span>
                  )}
                </TabsTrigger>
              ))}
            </TabsList>
          )
        }
      >
        {enabled && (
          <>
            <TabsContent value="system" className="min-w-0">
              {system}
            </TabsContent>
            <TabsContent value="user" className="min-w-0">
              {children}
            </TabsContent>
          </>
        )}
      </DiagnoserFormSection>
    </Tabs>
  )
}
