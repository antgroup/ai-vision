/** Coverage of the read window, separate from usage reported by model calls. */
export interface TraceCoverage {
  reason: "summary_limit"
  includedTraceCount: number
  excludedTraceCount: number
}

export function readTraceCoverage(
  meta: { complete?: boolean; coverage?: TraceCoverage } | undefined,
  allowPartial: boolean,
  expected: { traceCount: number } | "operations"
): TraceCoverage | undefined {
  // Legacy event streams have no completeness field. Metrics always require it.
  if (
    meta &&
    meta.coverage === undefined &&
    (meta.complete === true ||
      (expected === "operations" && meta.complete === undefined))
  ) {
    return undefined
  }
  const coverage = meta?.coverage
  if (
    allowPartial &&
    meta?.complete === false &&
    coverage?.reason === "summary_limit" &&
    Number.isSafeInteger(coverage.includedTraceCount) &&
    coverage.includedTraceCount > 0 &&
    Number.isSafeInteger(coverage.excludedTraceCount) &&
    coverage.excludedTraceCount > 0 &&
    (expected === "operations" ||
      coverage.includedTraceCount === expected.traceCount)
  ) {
    return coverage
  }
  throw new Error("A complete window or verified trace coverage is required")
}
