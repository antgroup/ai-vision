# Architecture Insights for manually selected traces

[NativeTracePage](../../vfe/src/pages/traces-otel/NativeTracePage.tsx) uses the existing SigNoz selection bar. The user chooses runs of one scenario in the current Space and Agent, optionally narrowing the list with the Scene filter. The selection defines the sample. The UI assigns A–E in check order and initially selects the last checked trace as the baseline.

## Design sketch

This sketch shows the new comparison dialog with C as the baseline. The list is the existing surface for before and after screenshots. The dialog has no earlier version.

```text
Trace list  [x] A   [x] B   [x] C   [ ] D
            [Run diagnosis]  [Compare (2)]  [Architecture Insights (3–5)]
                                                    |
                                                    v
Architecture Insights                                          [Close]
Baseline        ( ) A            ( ) B           (•) C       3/3 loaded

MCP path        Calls   Traces   A               B               C
v docs.search     4       3/3    2 (+1 call)     1               1
  Source spans   [A span 1] [A span 2] [B span 1] [C span 1]
> crm.search      1       1/3    0               1 (new service) 0

[A span 2] -> Native trace drawer focused on A's second docs.search span
           <- Close drawer to return to the same baseline and expanded path
```

## Evidence and failure handling

- Each checked row keeps its bounded detail window and the list window that produced it. Changing user, Space, Agent, source, time selection, view, search or filters resets the sample. Paging retains checked rows.
- Opening [the dialog](../../vfe/src/pages/traces-otel/TraceDependencyInsights.tsx) reads only the 3–5 checked IDs through the existing native detail API and scheduler. The dialog keeps service, tool and source identities in memory. Baseline changes recompute the comparison locally.
- [The aggregation](../../vfe/src/pages/traces-otel/traceDependencies.ts) counts one recorded call per identified MCP span using [the shared resolver](../../vfe/src/labs/mcp/mcpSpanInfo.ts). Service and tool form a tuple. A new or missing service takes precedence over a change of tools on an existing service. Paths present on both sides show the call-count difference. Counts describe observed calls, including calls with errors. They carry no retry or task outcome classification.
- The [MCP span contract](../../agent-plugins/docs/standard/aivision/agent-spans.md) identifies tool requests with `mcp.request_type=tools/call`. Discovery and other explicit protocol operations contribute zero calls. Older tool spans can supply a qualified name without a request type. If either name contains a dot, separate Server and Tool labels preserve the boundary.
- Coverage counts usable detail reads over selected traces. Path frequency counts traces containing that path over loaded traces. A valid trace with no MCP calls contributes zero calls. Empty, partial, mismatched or failed reads and incomplete tool identities stay unavailable. Comparing dependencies requires the baseline and at least one other loaded trace.
- If B fails, coverage is 2/3 and the two available traces contribute three calls to `docs.search`. If C fails, differences pause until C loads or the user chooses an available baseline. Retry requests only failed details.
- Expanding a path shows up to five source spans across the sample in selection order. Longer lists show the displayed and total counts with controls to load up to five more, show all or collapse to five. The totals include all counted calls. Switching the baseline and returning from a source preserve the visible links.
- Opening a span uses the original trace ID, span ID and pinned time bounds. Closing the drawer restores focus to the source link. Closing the dialog returns to the checked rows. Selecting exactly two rows enables the existing pairwise comparison.

## Reproduction

Run from `ai-vision/vfe` with the [frontend prerequisites](../../vfe/README.md#trace-labs-regression-tests). The Chromium tests exercise the running application with synthetic list and detail responses and mocked platform APIs.

```sh
npm run test:traceCompare
npm run test:i18n
npm run test:e2e -- tests/e2e/traceDependencies.spec.ts tests/e2e/traceCompareLinkage.spec.ts --workers=1
```
