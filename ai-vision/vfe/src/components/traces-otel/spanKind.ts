import type { OTelSpan } from "./types"
import { resolveDecisionSpanInfo } from "@/components/labs/decision/decisionDisplay"
import { resolveMcpSpanInfo } from "@/labs/mcp/mcpDisplay"
import { resolveSpanSkill } from "@/labs/skill/skillDisplay"
import { sdkMemoryOperation } from "@/labs/memory/nativeMemory"
import {
  hasSynthesizedOperation,
  resolveOperationKind,
} from "../traces/shared/traceUserInput.ts"

const SPAN_KINDS = [
  "generation",
  "agent",
  "tool",
  "workflow",
  "task",
  "chain",
  "retriever",
  "embedding",
  "event",
  "span",
  "skill",
  "mcp",
  "memory",
  "routing",
  "approval",
  "decision",
] as const

export type SpanKind = (typeof SPAN_KINDS)[number]

const LANGFUSE_TYPE_MAP: Record<string, SpanKind> = {
  GENERATION: "generation",
  SPAN: "span",
  EVENT: "event",
  TOOL: "tool",
  AGENT: "agent",
  CHAIN: "chain",
  RETRIEVER: "retriever",
  EMBEDDING: "embedding",
}

const GEN_AI_KIND_MAP: Record<string, SpanKind> = {
  llm: "generation",
  chat: "span",
  mcp: "tool",
  reranker: "chain",
  step: "chain",
  guardrail: "span",
  generation: "generation",
  agent: "agent",
  tool: "tool",
  chain: "chain",
  retriever: "retriever",
  embedding: "embedding",
  workflow: "workflow",
  task: "task",
  span: "span",
  event: "event",
  skill: "skill",
}

const GEN_AI_OP_MAP: Record<string, SpanKind> = {
  invoke_agent: "agent",
  invoke_workflow: "workflow",
  retrieval: "retriever",
  memory: "chain",
  execute_tool: "tool",
  embed: "embedding",
  embedding: "embedding",
  embeddings: "embedding",
  create_embedding: "embedding",
  rerank: "chain",
  react: "chain",
}

const OTEL_KIND_MAP: Record<string, SpanKind> = {
  "1": "span", // INTERNAL
  "2": "span", // SERVER
  "3": "span", // CLIENT
  "4": "event", // PRODUCER
  "5": "event", // CONSUMER
}

function genAiSpanKind(value: unknown): SpanKind | undefined {
  const key = typeof value === "string" ? value.toLowerCase() : ""
  return Object.hasOwn(GEN_AI_KIND_MAP, key) ? GEN_AI_KIND_MAP[key] : undefined
}

/** Keep native Chain and Graph classification in the same precedence order. */
export function resolveSpanKind(span: OTelSpan): SpanKind | null {
  const decision = span.attributes
    ? resolveDecisionSpanInfo(span.attributes)
    : null
  if (decision) {
    if (decision.type === "model_routing") return "routing"
    if (decision.type === "tool_approval") return "approval"
    return "decision"
  }
  if (span.attributes && resolveMcpSpanInfo(span.attributes)) return "mcp"

  // Skill calls outrank the generic TOOL kind their spans also carry; both
  // native reports and shape-derived matches render as skills in the tree.
  if (resolveSpanSkill(span)) return "skill"
  if (sdkMemoryOperation(span.attributes)) return "memory"

  const attributes = span.attributes ?? {}
  const operation = attributes["gen_ai.operation.name"]
  const opName = typeof operation === "string" ? operation.toLowerCase() : ""
  const operationKind =
    resolveOperationKind(opName) === "GENERATION"
      ? "generation"
      : Object.hasOwn(GEN_AI_OP_MAP, opName)
        ? GEN_AI_OP_MAP[opName]
        : SPAN_KINDS.find((kind) => kind === opName)
  if (operationKind && !hasSynthesizedOperation(attributes))
    return operationKind

  const genAiKind = attributes["gen_ai.span.kind"]
  const lfType = attributes["langfuse.observation.type"]
  const lfKey = typeof lfType === "string" ? lfType.toUpperCase() : ""
  const lfKind = Object.hasOwn(LANGFUSE_TYPE_MAP, lfKey)
    ? LANGFUSE_TYPE_MAP[lfKey]
    : undefined

  // Follow the projector's SDK evidence order for synthesized operations.
  // Ordinary native spans keep the existing display order.
  if (operationKind) {
    const openInferenceKind = attributes["openinference.span.kind"]
    const reported = (
      [
        [lfType, lfKind],
        [genAiKind, genAiSpanKind(genAiKind)],
        [openInferenceKind, genAiSpanKind(openInferenceKind)],
      ] as const
    ).find(([value]) => value !== undefined && value !== null)
    if (!reported?.[0]) return operationKind
    if (reported[1]) return reported[1]
    return OTEL_KIND_MAP[String(span.kind)] ?? "span"
  } else {
    const knownKind = genAiSpanKind(genAiKind) ?? lfKind
    if (knownKind) return knownKind
  }

  if (span.kind !== null) {
    const mapped = OTEL_KIND_MAP[String(span.kind)]
    if (mapped) return mapped
  }

  if (opName) return "span"

  // Best-effort heuristic from span name — may produce false positives
  const name = (span.name || "").toLowerCase()
  if (
    name.includes("chat") ||
    name.includes("llm") ||
    name.includes("generation")
  )
    return "generation"
  if (name.includes("tool")) return "tool"
  if (name.includes("agent") || name.startsWith("turn")) return "agent"
  if (name.includes("retriev")) return "retriever"
  if (name.includes("embed")) return "embedding"
  if (name.includes("chain")) return "chain"
  return null
}
