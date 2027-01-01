export const connectionSteps = [
  "connect",
  "chooseAgent",
  "framework",
  "application",
  "configure",
  "verify",
  "connected",
  "pluginConfigure",
] as const

export const dashboardSteps = [
  "scope",
  "overview",
  "usage",
  "trend",
  "operations",
] as const

export const assistantSteps = [
  "assistantTotals",
  "assistantDrivers",
  "assistantGrowth",
  "assistantSavings",
  "assistantDone",
] as const

export const subagentSteps = [
  "subagentBranch",
  "subagentApproval",
  "subagentPreviews",
] as const

export const investigateSteps = [
  "investigateB",
  "investigateInspectB",
  "investigateA",
  "investigateDone",
] as const

export interface InvestigateTransitionInput {
  step: GuideStep
  hasDemo: boolean
  traceId?: string
  demoTraceId?: string
  comparisonTraceId?: string
  localMode: boolean
  lastModel: boolean
  lastTopic: string
  lastCallType: string
  lastOutcome: string
  lastCitedIds: string[]
  selectedSpanId?: string
}

/** Pure transition check for the skippable local AVA timeout exercise. */
export function nextInvestigateStep(
  input: InvestigateTransitionInput
): GuideStep | undefined {
  if (!input.hasDemo || !input.demoTraceId || !input.comparisonTraceId) return
  const isLocalToolError =
    input.localMode &&
    !input.lastModel &&
    input.lastTopic === "errors" &&
    input.lastCallType === "tool" &&
    input.lastOutcome === "error"
  if (
    input.step === "investigateB" &&
    input.traceId === input.demoTraceId &&
    isLocalToolError
  )
    return "investigateInspectB"
  if (
    input.step === "investigateA" &&
    input.traceId === input.comparisonTraceId &&
    isLocalToolError
  )
    return "investigateDone"
  return undefined
}

export const guideSteps = [
  ...connectionSteps,
  ...dashboardSteps,
  "traces",
  ...investigateSteps,
  "enhanced",
  "enhancedCall",
  "mcpConfig",
  "mcpImport",
  "mcpConfigReady",
  "call",
  "inspect",
  "check",
  "chooseDiagnoser",
  "run",
  "result",
  "evidence",
  "compare",
  "compareCalls",
  "compareEvidence",
  "qualityBoard",
  ...assistantSteps,
  ...subagentSteps,
  "skillShortfall",
  "unknownUsage",
] as const
export type GuideStep = (typeof guideSteps)[number]
export interface GuideProgress {
  step: GuideStep
  status: "active" | "paused" | "dismissed" | "completed"
  demo?: {
    traceId: string
    ruleUuid: string
    comparisonTraceId?: string
    mcpConfigSeen?: boolean
    evidenceSpanId?: string
    subagentTraceId?: string
    subagentSpanId?: string
    skillTraceId?: string
    skillSpanId?: string
    unknownUsageTraceId?: string
    unknownUsageSpanId?: string
    costScene?: string
    qualityUrl?: string
  }
}

function guideUserStoragePrefix(user: string) {
  return `ai-vision:product-guide:v3:${encodeURIComponent(user)}:`
}

export function guideStorageKey(user: string, space: string, agent: string) {
  return `${guideUserStoragePrefix(user)}${encodeURIComponent(space)}:${encodeURIComponent(agent)}`
}

export function readGuideProgress(key: string): GuideProgress | null {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "null")
    if (
      !value ||
      !guideSteps.includes(value.step) ||
      !["active", "paused", "dismissed", "completed"].includes(value.status)
    )
      return null
    if (
      value.demo &&
      (!/^[0-9a-f]{32}$/.test(value.demo.traceId) ||
        typeof value.demo.ruleUuid !== "string" ||
        !value.demo.ruleUuid ||
        (value.demo.comparisonTraceId !== undefined &&
          (!/^[0-9a-f]{32}$/.test(value.demo.comparisonTraceId) ||
            value.demo.comparisonTraceId === value.demo.traceId)) ||
        (value.demo.evidenceSpanId !== undefined &&
          !/^[0-9a-f]{16}$/.test(value.demo.evidenceSpanId)) ||
        (value.demo.subagentTraceId !== undefined &&
          !/^[0-9a-f]{32}$/.test(value.demo.subagentTraceId)) ||
        (value.demo.subagentSpanId !== undefined &&
          !/^[0-9a-f]{16}$/.test(value.demo.subagentSpanId)) ||
        (value.demo.skillTraceId !== undefined &&
          !/^[0-9a-f]{32}$/.test(value.demo.skillTraceId)) ||
        (value.demo.skillSpanId !== undefined &&
          !/^[0-9a-f]{16}$/.test(value.demo.skillSpanId)) ||
        (value.demo.unknownUsageTraceId !== undefined &&
          !/^[0-9a-f]{32}$/.test(value.demo.unknownUsageTraceId)) ||
        (value.demo.unknownUsageSpanId !== undefined &&
          !/^[0-9a-f]{16}$/.test(value.demo.unknownUsageSpanId)) ||
        (value.demo.costScene !== undefined &&
          (typeof value.demo.costScene !== "string" ||
            !value.demo.costScene.trim())) ||
        (value.demo.qualityUrl !== undefined &&
          (typeof value.demo.qualityUrl !== "string" ||
            !value.demo.qualityUrl.startsWith("/badcase?"))))
    )
      return null
    return value
  } catch {
    return null
  }
}

export function saveGuideProgress(key: string, value: GuideProgress) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // The walkthrough remains usable without persistent browser storage.
  }
}

export function dismissActiveGuideProgress(user: string) {
  const prefix = guideUserStoragePrefix(user)
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i)
      if (!key?.startsWith(prefix)) continue
      const progress = readGuideProgress(key)
      if (progress?.status === "active") {
        saveGuideProgress(key, { step: progress.step, status: "dismissed" })
      }
    }
  } catch {
    // The current guide can still be dismissed in memory.
  }
}

/** Remove demo-owned scene and assistant query flags while preserving user filters. */
export function stripDemoTraceQueryParams(params: URLSearchParams) {
  const demoCostScene = params.get("demo_cost_scene")
  if (demoCostScene && params.get("scene") === demoCostScene) {
    params.delete("scene")
  }
  params.delete("demo_cost_scene")
  params.delete("demo_assistant")
  params.delete("demo_scene")
}

/** Preserve the selected identity and time window, never another page's detail IDs. */
export function guideRoute(path: string, search: string) {
  const current = new URLSearchParams(search)
  const next = new URLSearchParams()
  for (const key of [
    "spaceId",
    "agent",
    "agent_uuid",
    "range",
    "from",
    "to",
    "source_system",
  ]) {
    const value = current.get(key)
    if (value) next.set(key, value)
  }
  return `${path}?${next}`
}
