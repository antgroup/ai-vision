import type { OTelSpan } from "./types"

/** Prefer the reported status object, then fall back to the flat status field. */
export function normalizedStatusCode(
  span: Pick<OTelSpan, "status" | "status_code">
): string | null {
  const statusCode = span.status?.code
  const value =
    statusCode === undefined ||
    statusCode === null ||
    String(statusCode).trim() === ""
      ? span.status_code
      : statusCode
  if (value === undefined || value === null) return null
  const code = String(value).trim()
  return code === "" ? null : code.toUpperCase()
}

export function isRecognizedErrorStatusCode(
  code: string | null | undefined
): boolean {
  return code === "2" || code === "ERROR" || code === "STATUS_CODE_ERROR"
}

/** A declared tool call; wrappers and model calls do not become tools by name alone. */
export function isReportedToolCallSpan(span: OTelSpan): boolean {
  const attrs = span.attributes ?? {}
  const is = (value: unknown, ...choices: string[]) =>
    typeof value === "string" && choices.includes(value.trim().toLowerCase())
  const operation =
    typeof attrs["gen_ai.operation.name"] === "string"
      ? attrs["gen_ai.operation.name"].trim().toLowerCase()
      : ""
  return (
    operation === "execute_tool" ||
    operation === "tool" ||
    (!operation &&
      (is(attrs["gen_ai.span.kind"], "tool", "mcp") ||
        is(attrs["langfuse.observation.type"], "tool")))
  )
}

/** Only newly ingested Codex projections carry a command-level decision. */
export function codexCommandOutcome(attrs: OTelSpan["attributes"]) {
  if (attrs?.["gen_ai.tool.name"] !== "exec") return
  const result = attrs["aivision.codex.command_outcome"]
  if (result === "error" || result === "unknown") return result
  const exit = attrs["code.tool.exit_code"]
  if (result === "ok" && (exit === "0" || exit === 0)) return result
}

/** A successful dispatch or an OK span alone can still describe a running tool. */
export function hasConfirmedToolCompletion(attrs: OTelSpan["attributes"]) {
  return (
    attrs?.["pilot.tool.outcome"] === "ok" ||
    codexCommandOutcome(attrs) === "ok"
  )
}

export function hasPilotToolError(span: OTelSpan): boolean {
  return (
    (span.attributes?.["pilot.tool.outcome"] === "error" ||
      codexCommandOutcome(span.attributes) === "error") &&
    isReportedToolCallSpan(span)
  )
}

export function hasLangfuseErrorLevel(
  span: Pick<OTelSpan, "attributes">
): boolean {
  return (
    String(span.attributes?.["langfuse.observation.level"] ?? "")
      .trim()
      .toUpperCase() === "ERROR"
  )
}

export function hasExplicitErrorMarker(span: OTelSpan): boolean {
  if (isRecognizedErrorStatusCode(normalizedStatusCode(span))) return true
  return hasPilotToolError(span) || hasLangfuseErrorLevel(span)
}
