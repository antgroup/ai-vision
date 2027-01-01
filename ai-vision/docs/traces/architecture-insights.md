# Architecture Insights for manually selected traces

The native SigNoz list already owns the selection, Agent and Space. The operator selects three to five runs of one scenario. The list keeps its existing two-trace Compare action. Architecture Insights opens in a dialog and uses the last selection as the initial baseline.

## Design sketch

```text
Trace list   [x] A   [x] B   [x] C   [ ] D       [Architecture Insights]
                                                           |
                                                           v
Baseline      [ A ]    [ B ]    [ C selected ]       3/3 traces loaded

Service / Tool    Total   A                   B                C
docs / search       4     [2] Repeated call   [1]              [1]
crm  / search       1      0                  [1] New service   0

A, docs / search, [2]  ->  [span 1] [span 2]  ->  native span drawer
                         <- close drawer and resume with the same baseline
```

Choosing B recomputes differences locally. A and C now lack the CRM call that B made. The totals stay at four and one. Counts alone cannot establish retries or task success.

## Evidence and lifecycle

- [TraceInsights](../../vfe/src/pages/traces-otel/TraceInsights.tsx) captures the list's query window on open. Each selected ID gets one native detail request using the current Space, Agent UUID and original product. Queries use the signed-in user's scope and a per-opening key. Closing the comparison or changing the list selection or scope discards the session and cancels pending reads.
- [The matrix](../../vfe/src/pages/traces-otel/traceDependencyMatrix.ts) keeps only the service, tool and span ID for each observed MCP call. It reuses [the MCP resolver](../../vfe/src/labs/mcp/mcpSpanInfo.ts), which excludes blocked and cancelled operations. The pair of service and tool identifies a row even when either name contains dots. An extra tool on a known service and an entirely new service have distinct labels.
- A successful trace without the tool contributes zero. Unavailable or incomplete evidence contributes a dash and reduces coverage. For example, if C fails, the dialog still shows A and B and 2/3 coverage. It pauses differences until the operator replaces C or retries its request successfully. A baseline also needs at least one loaded peer.
- Opening a span delegates to the native drawer with the same time bounds. The comparison remains mounted behind the drawer and retains the chosen baseline, call list and loaded results until dismissed. A page reload ends the comparison.

Run `pnpm run test:traceCompare` in `ai-vision/vfe` for [count, coverage, navigation and isolation assertions](../../vfe/tests/traceDependencyMatrix.test.ts).
