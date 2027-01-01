# Architecture Insights

Architecture Insights compares the MCP services and tools that 3–5 selected
native traces called. Check 3–5 rows in one project's trace list and choose
**Architecture Insights**. The [page](../../vfe/src/pages/traces-otel/TraceInsightsPage.tsx)
opens at `/trace/insights` and is a new view.

```
Architecture Insights / <Agent>                              [← Back to trace list]
┌ Coverage 3/3 loaded                                                             ┐
│ T1 trace-A MCP calls: 2 [Set as baseline: T1]  T2 trace-B …  T3 trace-C Baseline │
└─────────────────────────────────────────────────────────────────────────────────┘
[Observed calls] [Services / tools] [Added vs baseline] [Missing vs baseline] [Count changes]
┌ Service / tool     Total  Traces  T3 Baseline  T1                T2               ┐
│ docs                 4     3/3        1        2                 1                │
│  ▾ docs.search       4     3/3        1        2 More calls +1   1 Same count      │
│     T1 a2 40ms query=… [Open span ↗]                                              │
│ crm [Added service]  1     1/3        0        0                 1                │
│  › crm.search        1     1/3        0        0                 1 Added service +1│
└─────────────────────────────────────────────────────────────────────────────────┘
```

## Counting

The [model](../../vfe/src/pages/traces-otel/traceInsightsData.ts) reuses the
pairwise comparison's per-trace recognition, so decision, PowerContext SDK/HTTP
and blocked or cancelled tool spans never count. Rows are keyed by service and
tool. Calls without a reported service are grouped by tool name and never
marked as an added or missing service. Unselected traces are never read.

Each non-baseline cell shows the count and one difference: more or fewer calls
to the same tool, an added or missing tool, or an added or missing service. The
copy describes observed calls only and does not infer retries or task outcomes.

## Partial data

- A trace that fails to load or returns incomplete detail shows `—`, lowers
  coverage (for example 2/3) and never counts as a missing dependency.
- Without a usable baseline (none chosen, not in the selection or failed to
  load), differences pause and the page asks for a new baseline.

## State and navigation

The URL holds the whole selection: repeated `trace` parameters and `baseline`.
Switching the baseline replaces the history entry and recomputes from loaded
detail without new reads. **Open span** pushes the trace list with the source
span focused, so browser Back restores the same selection and baseline.
Switching project clears both. The pairwise **Compare** action is unchanged.

## Tests

`pnpm test:traceCompare` covers counts, differences, partial coverage, paused
baselines and navigation helpers. `tests/e2e/traceInsights.spec.ts` runs the
selection, baseline switching, source-span return, pairwise Compare and degraded
states in a browser against synthetic fixtures.
