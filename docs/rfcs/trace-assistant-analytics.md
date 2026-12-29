---
rfc: null
title: "Trace Assistant analytics with language models and AntV AVA"
kind: architecture
status: draft
implementation_status: not_started
created: "2026-12-24"
decision_record: null
---

# Trace Assistant analytics with language models and AntV AVA

[Discuss in #516](https://github.com/antgroup/ai-vision/issues/516) · [Original Trace Assistant scope in #307](https://github.com/antgroup/ai-vision/issues/307) · [Current behavior](../../ai-vision/docs/traces/assistant.md)

## Problem and goals

An engineer filters 125 traces, opens the first 50 and asks “Which failed trace took the longest?” The slowest failure is on page three. A chart of the five slowest calls on page one could look convincing and still answer the wrong question. After “Show that by model”, the engineer also needs to know which filters survived the follow-up and whether the data supports the new grouping.

Today the assistant runs fixed AVA browser queries over loaded evidence. Local interpreters and measured signals drive many answers, starter questions and chart choices. Selecting a Space model lets Django and AgentLens ask it to explain a bounded sample of up to 100 rows. The native full-range view compares aggregate windows. Those aggregates cannot identify an individual trace. Spending has its own pricing and coverage rules.

We want more flexible phrasing, suggestions that fit the investigation and charts that answer the question. Users should be able to inspect the scope, measurements and source records behind every claim. Keep the assistant embedded in trace and session views. A new analytics page, unrestricted database agent and automatic training on conversations are outside scope.

## Proposal

### Agree on one plan for each question

The UI supplies the active scope, filters, evidence version and supported operations. A local control can fill in a plan directly. For eligible free text, a user-selected model can propose fields from the same vocabulary. Resolve follow-ups against the last validated plan. If “that” refers to multiple records, ask which one. If the new request needs a wider scope, ask the user to select it.

For example, when the user has already selected all matching traces, the question above could yield this **illustrative** plan.

```json
{
  "scope": "filtered_traces",
  "filters": [{"field": "root_status", "op": "eq", "value": "error"}],
  "metric": "duration_ms",
  "operation": "rank",
  "order": "desc",
  "limit": 1,
  "presentation": "record"
}
```

The application binds this to the authorized Space, agent, time window and active filters. A proposed filter can narrow that selection. An unsupported operation, conflicting predicate, ambiguous reference or unavailable measurement produces a clarification or a specific limitation. The server rejects arbitrary fields, executable expressions, queries, URLs and model-supplied access scope. A model cannot authorize a request.

| Question | Execution and evidence | What the user sees |
| --- | --- | --- |
| “How many tokens did [2] use?” | Resolve the cited call against the current snapshot and its recorded usage. | The call's own count and reference. For a subtotal, label the reporting denominator and any overlap risk. |
| “Compare Read and Bash latency.” | Select named tools first, then compute a distribution over all valid loaded observations before trimming citations. | Aligned scales, sample sizes, missing values and inspectable calls. Exclude unrelated tools. |
| “What if we reduce usage to 20%?” | Run the existing local scenario calculation at the stated rates and mix. | On USD 60, show an estimate of USD 12 alongside observed spend. “By 20%” gives USD 48. |
| “Which failed trace took the longest across my filters?” | An authorized provider finds the maximum across the filtered set. Return limited rows, stable references and coverage. | A duration and a link to the matching trace. If coverage is incomplete, withhold the global claim. |

### Divide the work between AI Vision, the model and AVA

1. **Understand the request.** Preserve explicit controls and supported local questions without a model. Evaluate a schema-constrained model response for paraphrases, combinations and follow-ups. Compare it with AVA translation through a constrained engine. Inspect the resulting plan before any data access. Avoid a second, independently evolving parser per panel.
2. **Execute and check facts.** Keep loaded calculations in the browser. Django validates remote plans, reapplies authorization and compiles allowed operations to bounded provider queries. Use aggregate endpoints for aggregates and a separate ranked lookup for individual records. Evaluate AVA's `analyze()` with a constrained engine for that lookup. An engine must enforce time limits, row limits and filter semantics before execution. Keep raw database credentials and unrestricted SQL out of the browser and model.
3. **Explain the result.** Return the executed scope, units, matched and measured counts, completeness, exclusions, applicable prices and stable evidence references. Derive answers and plots from the same result. Preserve recorded zeroes and label missing or overlapping measurements. The model may explain verified facts. Its `supported` verdict applies to its explanation. Suppress conflicting numerical prose when reconciliation fails and keep the verified result visible.
4. **Suggest the next question.** Start with available metrics and evidence of a change. Evaluate AVA `suggest()` against a minimal allowed schema and profile when a user requests model help. Validate candidates through the same plan checks, remove duplicates and omit unsupported questions. A provider with hourly counts cannot support a suggestion about hourly P95.
5. **Choose a presentation.** Evaluate AVA `recommend()` for a chart specification over approved fields. Validate field bindings, units, series, grouping, cardinality and mark type. Rebuild points and drill-down links locally from the verified result. Retain exact values and a readable table or text fallback. Reject generated HTML, scripts, remote resources and fabricated points. A single ranked record rarely needs a chart.

## Alternatives and tradeoffs

| Approach | Benefit | Constraint to investigate |
| --- | --- | --- |
| Keep extending local rules and charts | Predictable, inexpensive, works offline on loaded records. | Each new wording and combined filter can create divergent behavior across scopes and languages. |
| Let AVA orchestrate analysis end to end | Reuses its question, query and chart capabilities. | We need to verify when execution occurs, what leaves the Space and how to intercept an invalid query or an unsupported chart. |
| Validate a common plan and use AVA at selected steps | One place to check scope, supported operations and evidence. Existing local paths stay available. | Requires a small shared vocabulary, an adapter and tests for incomplete plans. A model request adds latency and cost. |

The proposed first experiment uses the existing browser and Django deployment. Compare a constrained AVA engine with a typed Django lookup on the **same** filtered example. Consider a separate JavaScript runtime only if a measured capability gap justifies its image size, operational cost and additional trust boundary.

## Impact and compatibility

- **Consent and data flow.** Opening the panel makes no model request. Before any model step, check the scope and the user's selection. Keep billing and current aggregate questions local, even with an attached excerpt. Clarify uncertain billing requests locally. Do not pass protected text to a model to classify it. Any wider sharing policy requires separate review.
- **Model access.** Reuse Space connections through Django and AgentLens. Recheck permissions and masking on every request. Preserve the current sample limits, at most three eligible history pairs and one-send excerpt consent. Do not reuse excerpts for suggestions or chart selection. Inspect outgoing SDK payloads before enabling either feature. Disable a step if its payload cannot be constrained.
- **Freshness and failure.** Changing scope or filters invalidates stale references and pending results. Bound model calls per turn, cancel stale work and fall back to a local answer, table or clarification on timeout, permission loss or malformed output. Never silently substitute one page for all matches.
- **Rollout.** Add capabilities independently and preserve existing clients and local analysis. Expose supported operations per provider. Start with native filtered ranking. Keep other providers on supported scopes until parity is verified. Disable new steps independently on regression. This draft changes no production API, schema or deployment.
- **Observability.** Reuse the assistant's own trace project to compare step duration, outcome, coverage, model-call count and fallback reason. Keep raw questions, answers, excerpts, identifiers and credentials out of these measurements. Review aggregate failures and reproduce them with synthetic fixtures.

## Validation and implementation scope

**0.9 — stabilize existing answers and decide the design.** Capture the review cases below as a common comparison set. Keep feature work independently reviewable. Use the discussion to identify an owner, agree on payload and execution boundaries, and set per-turn cost and latency budgets.

| Feature issue | 0.9 scope | Proposed 0.10 direction |
| --- | --- | --- |
| [#436](https://github.com/antgroup/ai-vision/issues/436) · [#446](https://github.com/antgroup/ai-vision/pull/446) | Show verified, scoped token subtotals and reporting coverage. | Reuse a shared evidence result for explanations and follow-ups. |
| [#360](https://github.com/antgroup/ai-vision/issues/360) · [#453](https://github.com/antgroup/ai-vision/pull/453) | Keep deterministic rankings, fixed-rate scenarios and safe handling of unsupported requests. | Express comparisons and scenarios in the shared plan while preserving local billing controls. |
| [#393](https://github.com/antgroup/ai-vision/issues/393) · [#396](https://github.com/antgroup/ai-vision/pull/396) | Focus on chart correctness. A model-free distribution can ship independently. Preserve the model-assisted work as a reference for discussion. | Evaluate a shared model adapter and validated chart recommendations. |
| [#395](https://github.com/antgroup/ai-vision/issues/395) | Hold implementation pending a decision on execution and coverage. | Pilot cross-page ranking once the execution path and acceptance criteria are agreed. |

**0.10 — proposed rollout after a decision.** First compare the current behavior and candidate plans on fixed evidence. Then enable opt-in recommendations and one native full-filter lookup independently. Expand only after recording results for each provider and fallback path.

- Replay English, Chinese and Japanese prompts with a real Space model and in local mode. Compare matched intent, selected scope, reference accuracy, numerical agreement, suggestion usefulness, chart validity, model calls, elapsed time and cost per turn. Record the commit, model, dataset and repeated outcomes separately from fixture tests.
- With 125 matches and a page size of 50, find the slowest failure on page three from page one. Verify the link, page and sort invariance, a filter that removes the winner and explicit incomplete coverage. Check that an unauthorized record never appears.
- Verify 15 recorded tokens in one of five records, explicit zero versus missing, overlapping parents and samples over 100. For two tools with 2/20 and 9/20 slow calls, compare the full measured distributions and drill down to source calls. Check that a named pair excludes unrelated series.
- Inspect outbound requests for billing, masked fields, stale excerpts and local mode. Exercise ambiguous follow-ups, unsupported fields, invalid chart output, timeouts and cancellation. Treat exposure of protected data, incorrect scope, fabricated measurements or broken citations as release blockers.

## Open questions and related records

1. Which AVA APIs can reuse a Space model adapter, expose the exact outgoing payload and return a proposal before any query runs? Can `analyze()` enforce the same safeguards as a typed provider lookup? Resolve the explicit API criterion in #395 with its author before changing it.
2. For which tasks do model-assisted suggestions and chart choices outperform measured local defaults? What additional model-call, latency and cost budgets are acceptable? When should we ask users first?
3. Which plan fields should be shared by local controls, AVA and Django? How should providers declare unsupported combinations and partial coverage?

Please send initial feedback to [the RFC parent](https://github.com/antgroup/ai-vision/issues/516) by **4 January 2027, 18:00 Beijing time (10:00 UTC)**. Maintainers will summarize feedback, resolve outstanding tradeoffs and record an explicit decision following [the RFC process](0003-rfc-and-adr-process.md). The target releases are planning assumptions.

Further reading includes the [AVA API reference](https://ava.antv.vision/zh/documentation/reference/api/), [browser integration](https://ava.antv.vision/zh/documentation/browser/) and [custom engines](https://ava.antv.vision/zh/documentation/engines/custom/).
