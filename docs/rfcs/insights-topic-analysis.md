---
rfc: null
title: "Insights and built-in Topic Analysis"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-13"
decision_record: null
---

# Insights and built-in Topic Analysis

**Decision requested.** Add **Insights** alongside **Observation** and **Diagnosis** in AI Vision. Make **Topic Analysis** its first built-in feature, with one-time reports and continuous analysis for a single agent.

This draft follows [#315](https://github.com/antgroup/ai-vision/issues/315). A local prototype informed the proposal. This draft covers design only and carries no release commitment. Maintainers assign the number and record a decision separately.

## Problem and goals

A support lead asks on Monday, *Which requests went unresolved last week even though the agent ran without errors?* A refund tool can return the correct amount while the final answer quotes the original price. Filtering for execution errors misses this case.

| Module | Question | Where the reviewer starts |
| --- | --- | --- |
| Observation | What happened during this request? | A trace and its spans |
| Diagnosis | What went wrong in the cases we selected? | A diagnosis task and its findings |
| Insights | Which outcomes recur across requests, how often, and what should we check first? | A report with links to the underlying cases |

Start with one native trace as the unit of analysis. A session can produce several traces, so the report counts sampled traces. It cannot tell us how many unique users or completed tasks they represent.

### A weekly review

In a synthetic after-sales example, the report covers **442 analyzed traces**. The model labels 78 as problems, 347 as successes and 17 as having insufficient evidence.

| What the reviewer sees | How to read it |
| --- | --- |
| 55 problems with a known, error-free execution status | These 55 are included in the 78 problems. |
| 39 incorrect refund amounts | This topic accounts for 50% of the 78 problems. |
| 25 of those 39 suggest the agent ignored a shipping subsidy cap | Check the applied limit against the tool result and final answer. |

Selecting the refund topic shows its daily counts and expands the possible causes. A reviewer can open a trace, compare the quoted amount with the tool response and inspect a successful case with the same input when available. A proposed cause remains a hypothesis until the reviewer checks the evidence.

## Proposal

### Choose a question and a time window

Users select an agent in the current Space, a model connection and a question. Both modes support the same three directions.

| Direction | What gets grouped | What a row explains |
| --- | --- | --- |
| Problem attribution (default) | Unmet requests | Observed problem, possible cause and a suggested check |
| Successful practices | Successful requests | Outcome, useful practice and how to repeat it |
| Usage | All usable traces | Common intent and subtopic |

For the first two directions, keep task outcome and execution status separate. Preserve cases with insufficient evidence. A recovered timeout can still end in success. Exclude traces with unknown execution status from the filters for problems without errors and successes after errors.

- **Batch report.** Choose yesterday, the previous Monday through Sunday, or a rolling window. Freeze the start and exclusive end at submission. A retry keeps the same calendar dates and time zone.
- **Continuous analysis.** Start with a rolling window and check new trace starts on a schedule. Allow pause, resume and an immediate check. Reuse the topics discovered in the first batch with relevant examples. Keep unmatched examples visible. Starting a fresh analysis can discover different topics while preserving the previous report.

### Read the report and verify the counts

Lead with a short finding, coverage counts and outcome filters. Use linked AntV G2 charts for topic distribution and trends, followed by a table ordered by frequency. Selecting a chart segment, legend entry or row focuses the same topic. Selecting it again restores the full breakdown. Keep original traces accessible from the examples.

Yesterday uses hourly buckets and last week uses daily buckets in the saved time zone. Preserve empty buckets and distinguish repeated hours by offset. Zero means no analyzed examples in the current selection. Traffic may still have occurred.

Compute the breakdown from classified records. Show three counts so reviewers can judge coverage.

| Count | Meaning |
| --- | --- |
| Matched | Trace starts that satisfy the scope, time window and filters |
| Sampled | The newest matches up to the configured limit |
| Analyzed | Sampled traces left after dropping previously analyzed IDs and traces with both input and output empty |

Calculate each topic's share within the visible selection and show the denominator. The prototype samples up to 500 of the newest matches per window. It displays the latest 1,000 analyzed traces. A continuous report can therefore show fewer examples than its cumulative counters. Paired cases never increase totals.

### Keep deeper review optional

Use a LangGraph workflow to sample traces, discover or reuse topics, classify examples and validate each window. Expose two independent controls, both **off by default**. Open their details from the report header so the main view stays focused on findings.

| Control | What enabling it adds |
| --- | --- |
| In-depth agent review | For problem and success reports, inspect at most one representative case per window and optionally one contrasting case. Report whether the evidence supports or contradicts a hypothesis, or remains inconclusive. Cite inspected spans for a substantive verdict and suggest a next check. |
| Record analysis traces | Show a private call tree or timeline for each run. Include workflow steps, model requests observed by Insights, status, duration and counts. The choice applies to the initial run, retries and subsequent checks of that analysis. |

For a comparison, require opposite outcomes in the same window and identical, nonempty input previews without truncation. Conversation histories may differ. Review findings apply only to the inspected cases and leave aggregate labels unchanged.

Keep raw prompts, replies, credentials and provider-internal retries out of execution history. The worker measures the whole outbound request. It cannot see actual provider token use or spend. Exclude analysis runs from business sampling. Earlier unrecorded runs cannot be reconstructed.

## Alternatives and tradeoffs

A dashboard in Observation works well for predefined metrics. Topic discovery also needs a saved question, reusable categories and evidence behind each classification. Extending Diagnosis could reuse case review but would tie routine traffic reviews to the diagnosis workflow. A separate module adds navigation and scheduling work while keeping both existing workflows available.

Stable categories support comparisons over time but can hide emerging issues. Sampling the newest traces limits work per check but favors recent traffic. Older matches beyond the cap and late arrivals behind the cursor can be missed. Surface these limits before users generalize from a sample.

## Impact and compatibility

- **Access and data.** Keep reports private to their creator. Require an active agent binding, diagnosis execution permission, sensitive trace access and model connection read access in the same Space. Recheck access on reads and before model or evidence calls. The existing model trial interface can serve requests without creating diagnosis jobs.
- **Model exposure and cost.** Classification sends the question and bounded trace excerpts to the chosen model even with both optional controls off. The prototype limits each input and output excerpt to 240 characters. Review can send additional excerpts from up to eight spans per trace. Masking can miss sensitive text. Explain this before submission and use an approved connection. Reports retain the question, derived text and trace identifiers until deletion. A limit per window puts no ceiling on total recurring cost.
- **Operations.** Add storage for reports, classifications and optional run history, plus a background worker. Publish validated results and the cursor together. A failed window retains the previous result and cursor. A continuous retry uses the last successful cursor and a new cutoff. Retrying can incur charges. To roll back, stop scheduling and drain workers before reverting the application. Keep additive tables until their data can be removed safely.
- **Deletion.** Deleting a report removes its derived data and history while preserving source traces. When [native trace deletion](0004-trace-deletion.md) removes an analyzed trace, withdraw affected batch reports and clear the associated results and run history. Pause affected continuous analyses. Resuming starts fresh topic discovery.

This proposal leaves ingestion and existing diagnosis contracts unchanged. Cross-agent rankings, public sharing, automatic remediation and session-level analysis fall outside the first scope.

## Validation and implementation scope

A local prototype used eight synthetic scenarios with simulated model responses. Yesterday's reports covered 52–68 traces each and last week's covered 400–446. These examples exercised the report workflow. They provide no estimate of model accuracy or production cost.

| Planned check | Evidence needed before release |
| --- | --- |
| Report integrity | Reconcile filters, group totals, sample caps and paired examples against known inputs. Test empty windows, daylight saving changes and retries across midnight. |
| Continuous operation | Exercise pause, resume, late arrivals, interruptions and failed classifications. Check that incomplete windows never advance the cursor. |
| Privacy and isolation | Test all four combinations of review and recording, revoked access, cross-Space reads and source deletion. Verify that execution history cannot feed the next analysis. |
| Usefulness and cost | Compare outcomes and cited evidence with human reviews, including silent failures and recovered errors. Measure latency and model cost on representative workloads. |

## Open questions and related records

1. Which decisions can teams make from trace-level reports? Which require a session or a completed business task?
2. What evidence would persuade a reviewer to act on a possible cause or reject it?
3. When unmatched topics grow, how should teams revise categories while preserving comparisons with earlier weeks?

Share use cases in [#315](https://github.com/antgroup/ai-vision/issues/315) by **December 20, 2026 (UTC+8)** for the first round of feedback. Further discussion is welcome. Follow the [RFC process](0003-rfc-and-adr-process.md) for the decision.

Related designs include [LangSmith Insights](https://docs.langchain.com/langsmith/insights) and [Langfuse Topics](https://langfuse.com/docs/observability/features/topics).
