import { useState } from "react"
import { useTranslation } from "react-i18next"
import {
  ArrowUpRight,
  ChartNoAxesCombined,
  ChevronDown,
  CircleAlert,
  Clock3,
  Coins,
  Files,
  GitBranch,
  History,
  Layers3,
  Scale,
  Sparkles,
} from "lucide-react"
import type { Analysis, Scope, Topic } from "./analysis"
import { LocalSuggestions } from "./LocalSuggestions"

const topicIcons = {
  latency: Clock3,
  errors: CircleAlert,
  tokens: Coins,
  sequence: GitBranch,
  skills: Layers3,
  media: Files,
  compare: Scale,
  recovery: History,
  overview: ChartNoAxesCombined,
}

export function QuestionStarters({
  scope,
  suggestions,
  stats,
  promptFor,
  choose,
  empty,
  showPrompt,
}: {
  scope: Scope
  suggestions: Topic[]
  stats?: Analysis
  promptFor: (topic: Topic) => string
  choose: (question: string, topic?: Topic) => void
  empty: boolean
  showPrompt?: boolean
}) {
  const { t } = useTranslation()
  const [expanded, setExpanded] = useState(false)
  const visible = expanded ? suggestions : suggestions.slice(0, 4)
  return (
    <div className="@container/starters space-y-4">
      <div className="assistant-intro flex items-center gap-3">
        <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-chart-1/10 text-chart-1">
          <Sparkles className="size-5" aria-hidden="true" />
        </div>
        <div className="min-w-0">
          <h3 className="text-base font-semibold">
            {t("traceAssistant.welcome." + scope)}
          </h3>
          <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
            {empty
              ? t("traceAssistant.empty")
              : t("traceAssistant.intro." + scope)}
          </p>
        </div>
      </div>
      {!empty && (
        <>
          {stats && (
            <LocalSuggestions stats={stats} scope={scope} ask={choose} />
          )}
          <div className="space-y-1.5">
            <div
              data-testid="starter-grid"
              className="grid grid-cols-1 gap-2 @min-[27rem]/starters:grid-cols-2"
            >
              {visible.map((topic) => {
                const Icon = topicIcons[topic]
                const question = promptFor(topic)
                const label =
                  scope === "session" && topic === "sequence" ? "turns" : topic
                return (
                  <button
                    key={topic}
                    type="button"
                    data-testid={"ask-" + topic}
                    title={question}
                    className="group flex min-h-10 min-w-0 items-center gap-2.5 rounded-lg border bg-background px-3 py-2 text-left text-[13px] leading-5 hover:border-chart-1/40 hover:bg-chart-1/5 focus-visible:outline-2 focus-visible:outline-ring @min-[27rem]/starters:min-h-12"
                    onClick={() => choose(question, topic)}
                  >
                    <Icon
                      aria-hidden="true"
                      className="size-4 shrink-0 text-chart-1"
                    />
                    <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                      {showPrompt ||
                      (scope !== "spans" &&
                        ["errors", "latency", "tokens"].includes(topic))
                        ? question
                        : t("traceAssistant.starters." + label)}
                    </span>
                    <ArrowUpRight
                      aria-hidden="true"
                      className="size-3.5 shrink-0 text-muted-foreground/70 group-hover:text-chart-1"
                    />
                  </button>
                )
              })}
            </div>
            {suggestions.length > 4 && (
              <button
                type="button"
                aria-expanded={expanded}
                data-testid="more-questions"
                className="mx-auto flex min-h-8 items-center gap-1 rounded-md px-2 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
                onClick={() => setExpanded(!expanded)}
              >
                {t(
                  expanded
                    ? "traceAssistant.compose.less"
                    : "traceAssistant.compose.more"
                )}
                <ChevronDown
                  className={expanded ? "size-3.5 rotate-180" : "size-3.5"}
                  aria-hidden="true"
                />
              </button>
            )}
          </div>
        </>
      )}
    </div>
  )
}
