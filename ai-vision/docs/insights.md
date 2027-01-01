# Insights topic analysis

[Topic Analysis](../vfe/src/pages/InsightsPage.tsx) lives at `/insights/topics`.
It answers a question over one Agent instance. The Django control plane owns
the schedule, categories and evidence. Its [LangGraph agent](../aivision-py-be/apps/core/services/insight_agent.py)
processes each window. It reads the existing native Trace
list and uses the [AgentLens custom LLM trial](../../agentlens/docs/api.md#post-apiv1diagnoserllm-trial)
with a Space model connection. This creates no diagnosis jobs or records.

## Operation

Apply the [initial migration](../aivision-py-be/apps/core/migrations/0050_insights.py),
[outcome fields](../aivision-py-be/apps/core/migrations/0051_insight_outcomes.py),
[optional execution history](../aivision-py-be/apps/core/migrations/0052_insight_run.py),
[calendar periods](../aivision-py-be/apps/core/migrations/0053_insight_review_period.py),
[agent review](../aivision-py-be/apps/core/migrations/0054_insight_investigation.py),
[shared decisions](../aivision-py-be/apps/core/migrations/0065_insighttrace_decision_key.py),
[node model settings](../aivision-py-be/apps/core/migrations/0066_insight_node_model_connections.py),
[pending window](../aivision-py-be/apps/core/migrations/0067_insight_pending_end_ms.py)
and [pending decisions](../aivision-py-be/apps/core/migrations/0068_insight_pending_decisions.py)
before starting the API and worker. Stop old workers before upgrading. The
two new nullable fields require no backfill. A previously failed continuous
job without a saved boundary freezes its window on the first new claim.
Existing native summaries need [reprojection](../aivision-py-be/apps/core/trace_query/NATIVE_QUERY.md)
under the new visibility rules. Allow time for managed maintenance to
rebuild them. The standard backend entry point runs
`serve_with_projector`, which starts a dedicated `run_insights` child. For
source development, run these commands from `ai-vision/aivision-py-be` in
addition to the [API server](../aivision-py-be/README.md).

```sh
uv sync --frozen --python 3.12
.venv/bin/python manage.py migrate
.venv/bin/python manage.py run_insights
```

Use `run_insights --once` to process at most one due item. Running the worker
can incur charges for queued analyses. An idle worker checks every five
seconds. The worker claims one job at a time for five minutes, renews before
model I/O, and checks ownership before publishing. A crashed worker can cause
a repeated model call after expiry. Only the current claim can publish.
Pausing or deleting a job invalidates its claim. A request already sent to
the provider can still incur charges.

## Data and access

- Session authentication and CSRF protection use the platform defaults.
  All operations require the requesting user's active Agent binding, diagnosis
  execution, sensitive Trace read and model connection read permissions in
  the same Space. Reports are private to the creator. The worker rechecks
  access before sampling, model use and publication.
- The worker requests the newest matching Trace previews from the existing
  [query service](../aivision-py-be/apps/core/services/insight_source.py).
  The unit is a Trace. Multiple Traces in a Session can each contribute.
  The optional error filter uses root status code 2. A failed source read
  leaves the last successful cursor and results intact.
- Task assessment sends the selected Space model only numbered input and
  output excerpts (up to 240 characters each) and their truncation flags.
  Topic inference receives the question, target previews, any observations
  and saved labels. Only problem and usage grouping receive root error
  indicators. The worker reads visible message bodies before excerpting
  and excludes internal reasoning, tool arguments
  and unrecognized structured blocks. A message attributed to the wrong
  speaker cannot establish a request or an answer. Omitted media on the
  selected turn makes a preview ineligible for exact comparisons. A masked
  request or reply with no
  visible content yields an unknown outcome and no inferred explanation.
  Common secrets and identifiers are
  masked heuristically. Text can still contain sensitive data. Only choose
  a provider approved for that data. Changing the assessor's model name or
  endpoint invalidates both published and pending judgments for that route.
  The connection service does not expose a credential revision. Use a new
  connection for changes that keep both fields identical but switch the
  served model, such as changing the provider account behind a model alias.
- The [analysis service](../aivision-py-be/apps/core/services/insight_analysis.py)
  validates one assignment per target. The first batch with targets builds
  up to ten topics and thirty subtopics. Later batches reuse the saved labels
  and actions. Later windows of a continuous outcome report can append
  new rules within the same limits. Uncertain or unrepresentable patterns
  use a reserved `__unmatched__` bucket. A new
  analysis can discover a different set of topics while preserving the old
  report. A single model batch can supply a summary. For a larger window
  the UI computes the overview from classified evidence across batches.
- The [tables](../aivision-py-be/apps/core/models/insight.py) retain the
  question, configuration, derived text, counters and per-Trace identifiers,
  timestamps, metrics and labels until deletion. Input and output excerpts,
  model credentials and the full trial response are excluded.
  Deleting an analysis removes its evidence and preserves the source Traces.
  Native Trace deletion withdraws any batch report that used the Trace.
  It clears derived results and pauses affected continuous analyses. Resuming
  starts a fresh discovery window.

## LangGraph execution and optional review

The worker invokes one compiled graph for each batch or continuous window.
The [graph state](https://docs.langchain.com/oss/python/langgraph/graph-api)
contains a batch cursor and route. A fresh runtime context holds the working
set for that invocation. The graph has no persistent checkpointer. Django
renews the claim and checks permissions before each model or evidence call.
It publishes the cursor, classified cohort and review in one transaction
after the graph completes. A failed read or invalid decision aborts the
window. A retry samples the same time range again and checks each source
snapshot before reusing a decision. Topic discovery and assignment run again
when required. A failure never publishes partial labels or advances the cursor.

```mermaid
flowchart TD
  __start__([Start]) --> sample[Sample and deduplicate]
  sample -.->|Empty| __end__([End])
  sample -.->|Usage| stratify[Select representative targets]
  sample -.->|Positive or negative| reuse[Load published and job-local judgments]
  reuse -.->|Missing rows| assess[Judge a batch without direction]
  reuse -.->|All found| focus[Select the requested outcome]
  assess -.->|More missing rows| assess
  assess -.->|Done| focus
  focus -.->|No targets| aggregate
  focus -.->|Targets| stratify
  stratify -.->|No labels| discover[Save new judgments and discover topics]
  stratify -.->|Saved labels| classify[Save new judgments and assign topics]
  discover -.->|More batches and labels ready| classify
  classify -.->|More batches| classify
  discover -.->|Last batch| aggregate[Check eligible practices and audit assignments]
  classify -.->|Last batch| aggregate
  aggregate --> pair[Link opposite outcomes]
  pair -.->|Off or no candidate| __end__
  pair -.->|Review enabled| plan[Select one case]
  plan --> inspect[Read authorized span excerpts]
  inspect --> review[Review evidence]
  review -.->|Read opposite case once| inspect
  review -.->|Conclude| __end__
```

### One main model and an optional judgment model

One Space model connection runs the whole analysis by default. For positive
or negative reports, the [creation form](../vfe/src/features/insights/AnalysisDialog.tsx)
also lets the user choose a judgment model. The `assess` connection handles
task decisions and, for eligible positive reports, checks whether provisional
groups describe the same practice. The latter can run even when all task
decisions were reused. Selecting a second model never enables investigation
or execution recording. Usage reports need only the main model.

| Selection | LangGraph calls | Example |
| --- | --- | --- |
| Main model | Discover topics, assign labels and select a case for review. Also handle judgment model calls by default. | GPT-4.1 mini |
| Optional judgment model | Judge task completion, compare eligible practices and review evidence when requested. | GPT-4.1 |

Model names are examples. The API accepts Space connection IDs only.
The form omits `node_model_connections` for a single model. With a
separate judgment model it sets `assess`, adding `review` with the same
ID only when the user requests investigation. For example, the model
fields of a negative report with investigation enabled are as follows.

```json
{
  "direction": "negative",
  "investigate": true,
  "model_connection_uuid": "main-connection",
  "node_model_connections": {
    "assess": "judgment-connection",
    "review": "judgment-connection"
  }
}
```

The API still accepts sparse node assignments for existing clients. Usage
reports accept only `discover` and `classify`. Assignments for `plan` or
`review` require investigation. When copying a report, the form asks the
user to reset any custom routing it cannot represent. If re-enabling
investigation changes the effective review model, including a default
inherited from the main model, the copy requires explicit confirmation.
The original report keeps its configuration. Copies require fresh consent for investigation and
execution recording.

Use connections approved for the data each model receives. An unavailable
connection fails a required step. The worker never silently switches providers.
Recorded model spans identify the connection used for each call. Changing
only the main model preserves shared judgments when the separate judgment
connection stays the same.

The platform's model connection references include an aggregate
`insight_count` for the Space. Each dependent report counts once across
the main connection and all node assignments. The response omits personal
report titles, owners and evidence. Deletion returns HTTP 409 while a
queued, running, scheduled, paused or retryable report still depends on
the connection. To switch connections, the owner can pause a schedule,
copy the report with a replacement, verify the new report and delete the
old one. Deleting a report also deletes its evidence and execution history.
Completed one-time reports can remain. If access to the Space or Agent has
been revoked, the owner needs access restored before managing their reports.
The dependency check cannot coordinate with direct changes outside the
platform or with a new submission arriving during deletion.

### One decision per task

The [decision lookup](../aivision-py-be/apps/core/services/insight_decisions.py)
uses the same owner, Space, Agent, effective assessment connection UUID and Trace ID.
Before reuse, the worker reads the scoped connection and includes a keyed
digest of its endpoint and model name. It checks the route again after
each assessment batch. Unavailable metadata or a changed route stops the
window before those judgments can be checkpointed. These metadata reads
do not invoke the model. Renaming or revalidating a connection preserves
the judgment identity.
The keyed digest also covers the preview input, output, error flag,
truncation flag and judgment version. It omits the report question,
direction, schedule and recording preference. Change the version when the
judgment rules change. Existing rows without a key remain readable and
never supply decisions. The worker does not persist preview columns.
Treat saved observations as sensitive. A model may repeat
a short source reply verbatim despite the summarization instruction, and
pattern-based masking cannot remove all identifying details.
Deleting the last report with a decision removes it from lookup.

Only published outcomes and reasons may be shared between jobs. Concurrent
cold starts may both call the model. The worker serializes publication
per Agent, reads existing decisions under lock, keeps the first reason for
an identical outcome, and rejects a conflicting outcome without advancing
the cursor. An explicit retry can then reuse the published decision.
If OceanBase aborts a lock waiter with serialization error 6235, the worker
retries the publication transaction once with the original claim and a
fresh snapshot. This does not rerun the graph. Detail reads hold the report
lock while loading the evidence so the counters, topics and evidence refer
to the same publication.

Before the first topic call, the worker saves validated new decisions for
this window on the job under the current claim and source deletion fence.
This private snapshot contains only keyed digests, outcomes and short
observations. It stays out of report responses and execution spans. If
discovery fails, retrying the same job reuses matching decisions and
assesses only new or changed inputs. A published decision takes precedence.
Failure during assessment itself can still require repeated work.

Publication clears the snapshot in the same transaction as the cursor
update. Deleting the job removes it. Pending snapshots have no reverse Trace
index, so native Trace deletion invalidates **all pending snapshots for the
affected Agent**, including jobs with no published evidence. Unrelated
published reports remain intact.

The [cohort functions](../aivision-py-be/apps/core/services/insight_cohort.py)
spread repeated requests across assessment batches where possible. For each
preview, the model returns an ordered row containing the index, delivery
state, expected result, observed result and boolean defect indicator.
All batches use the same assessment prompt. Only the input rows, row count
and final index vary. Valid decisions are never sent back for reassessment.

The model derives an expected value or acceptance condition from the request
before comparing it with the supplied answer. It checks eligibility, units,
boundaries and every required component. For example, two packages of 750 g
may be reported as 1.5 kg. If a request requires certified items, counting
provisional items as certified violates that constraint even when the total
is arithmetically correct. Matching strings alone cannot establish correctness.

The worker validates both evidence phrases, masks them individually and
combines them as `expected → observed` in the existing short observation.
Each phrase is limited to 76 characters. The model decides semantic
equivalence and arithmetic correctness. The worker enforces the delivery
and defect rules below, without a business-specific parser.

| Delivery state | Defect | Task outcome |
| --- | --- | --- |
| Any valid state | `true` | Problem |
| `blocked`, `partial` | `false` | Problem |
| `clarify`, `pending`, `unverified`, `conflict` | `false` | Unknown |
| `provided`, `recovered` | `false` | Success |

For example, a completed availability check finding no seats answers the
question. A rejected reservation leaves the requested booking unfulfilled,
even if the reply correctly explains why. A successful alternative booking
can fulfill the request. If the user prohibited booking, the action violates
that instruction even if it succeeds.

The judge uses the final answer without requiring a description of retries.
A complete reply can qualify as `provided` when recovery is invisible in
the preview. A pending operation or an unsupported claim of an external
effect leaves the result open. The worker never infers delivery from the
root error flag or from keywords in the reply. A preview cannot establish
facts that require unseen tool receipts.

Only the resulting outcome and short observation are stored. The v8
decision key excludes judgments made with the previous contract from reuse.
Existing reports remain readable. Changing direction or grouping still
reuses matching v8 decisions.

The local `focus` step selects only targets. Discovery and classification
receive the selected samples and their short observations. They can assign
topics and describe hypotheses, but cannot revise the outcomes or reasons.
Usage analysis skips judgment and includes every usable sample. The model
returns an index and label per selected sample. Only classification
permits label 0 for an unmatched target. The worker joins labels by index,
then joins target membership to the full population by Trace ID.
Validation covers order, membership, uniqueness and coverage, including
non-targets. A failed validation aborts publication. Factual errors still
require review.

For problem reports the discovery model first lists each observable
discrepancy in input order. It gives two cases the same subtopic when the
same specific correction would address both. A broad symptom can have
several subtopics. The question sets the emphasis, but every selected
problem needs a label. Above 30 distinct discrepancies the prompt asks
for the most specific shared check and an unverified cause. The worker
still rejects oversized taxonomies and missing indices.

For successful results, the model identifies a specific observable
practice or satisfied constraint before choosing a label. The root error
flag is omitted from this step so that an error followed by a successful
recovery does not suggest a failure category. Source status remains
available in the report. The model must not infer unseen internal steps.

Both directional model responses use `factors` rows of
`[index, discrepancy or practice, label]`. Discovery also requires `labels`.
Classification compares the rule with the existing subtopic scopes and can
abstain. The worker validates each short rule as nonempty
text of at most 80 characters, then discards it. The report and decision
cache keep the original task observation. Existing two-column `rows` and
validated legacy partitions remain supported. Mixing formats is invalid.
Usage analysis keeps the two-column format.

### Comparing successful practices

Before publication, `aggregate` can [compare provisional practices](../aivision-py-be/apps/core/services/insight_practices.py)
when a positive report discovers a new taxonomy, has at least two target
batches and two subtopics, and has room for two more requests. This check
runs automatically within the window budget, independently of `investigate`.
The effective `assess` model receives only numbered, heuristically masked
subtopic scopes and suggested verification actions. The payload excludes
the report question, Trace excerpts, group membership and task decisions.

If the first pass proposes a merge, the worker repeats the check in
reverse order. Both passes must pair the same two groups. Within each pass,
the two groups must have identical method descriptions. IDs and names
can differ between passes. Confirmed pairs receive a shared label and action.
Siblings keep their parent. The merged scope includes the original checks.
The worker skips a merge if these checks would be truncated, and rejects
a proposal that would increase the number of parents.
An unusable response or failed optional model request leaves the original
groups intact. Claim and permission checks remain mandatory before each call.

### Incremental topic assignment

Only a continuous problem or success report with a previously published
taxonomy can append subtopics. The model compares the underlying rule
across different examples, including rare cases, in the existing
`classify` call. The report question provides context. Each excerpt's
own request defines what was required. The first window still discovers
once and classifies any remaining batches against that snapshot.

In a batch of three or more targets, each `factors` row contains
`[index, short rule, match]`. A match can be an
existing integer ID, an inline object with `topic`, `description`, `subtopic`
and `action` for a distinct new rule, or 0 for ambiguity or lack of capacity.
Identical definitions share a label. A full set of ten parent topics can
still accept new subtopics under existing parents until the total reaches 30.

When the model echoes the selected group's entire scope verbatim, the worker
uses that group's validated name for the transient cue. Other cues keep the
80-character limit. No new text is accepted as a scope by this substitution.

Single targets and pairs keep the `factors` plus `additions` contract.
They cannot interleave a repeated new rule with a saved one. The worker
also accepts this format on larger updates for backwards compatibility.
New IDs must follow the saved IDs consecutively and each must be used.
IDs belong to one request. The worker binds them to the original groups
before appending new siblings. The next batch receives a freshly numbered
list. Existing names, descriptions, actions and historical Trace assignments
remain unchanged. The worker publishes the
extended taxonomy with the new evidence and cursor in one transaction.
Invalid additions abort the window. The unmatched bucket is never saved
as a label. Existing unmatched rows are not reclassified.

### Optional case investigation

For positive and negative reports, `investigate` enables one case review per
nonempty window. It is independent of execution recording and defaults to
false. The agent considers a representative from each of the eight most
frequent labeled factors, preferring an exact pair and then the newest
example per factor. It chooses one index, inspects that example and decides
whether to read its precomputed opposite. No model action accepts a Trace
ID, arbitrary query, provider selection or free-form tool name.

The [evidence reader](../aivision-py-be/apps/core/services/insight_evidence.py)
checks the current binding, authorization, scope and completeness. It
selects up to eight spans per Trace and restores their order. The chosen
model can receive operation, status, duration, tool or model name, and
masked output excerpts of up to 180 characters. The limit is 3,072
characters per selected Trace before replacing span IDs with ordinals.
The tool excludes raw arguments and unrecognized structured output. Text
may still contain sensitive information. Each review adds at most two
detail reads and three worker requests to the model service, including the
initial choice. Provider retries can add charges.

The worker resolves at most four distinct citations against the spans it
actually read. A supported or contradicted conclusion must cite every
inspected case with a visible output or an observed operation failure.
An agent root alone is insufficient. The verdict concerns the proposed
factor, so an observed mistake can support a failure hypothesis.
When the available results are all masked and no failed operation provides
evidence, the worker records an inconclusive review without calling the
review model. An inconclusive result may have no citations. The report
stores the factor, verdict, finding, next check and resolved references.
The verdict applies to the selected examples only. It does not change
outcome counts or establish causation. An empty check keeps the previous
review. A new nonempty window without a labeled target clears it.

## Optional analysis traces

Recording is off by default, including for reports created before migration
0052. Select **Record analysis traces** when creating an analysis to enable
it for that report, including retries and subsequent continuous checks.
Running another analysis from the report opens a new form with recording
off again. To change the choice for a continuous analysis, pause it and
create a new one. Earlier checks cannot be reconstructed.

On an enabled report, open **Analysis traces** and select a run to inspect
its call tree or timeline. The [Insights worker](../aivision-py-be/apps/core/services/insight_execution.py)
creates a private trace per claim. The call tree shows sampling, reuse,
assessment, target selection, stratification, discovery or classification,
outbound requests, validation, aggregation and publication. Reuse and focus
show how many decisions were reused and how many targets were selected.
Stratification gives the topic batch count and the number of distinct-reply
contrasts in the sampled population. Aggregation records the analyzed, unknown
and unmatched counts and the number of approved practice merges
(`insight.merged_count`). Pairing links opposite outcomes after judgment.
With review enabled, pairing, planning, evidence reads and review rounds
are also visible. Empty checks skip the model. The counters in the history
apply to a single check. A paused or superseded claim leaves an interrupted
run. Its end time indicates when the interruption was recorded. A manual
retry gets a new trace ID.

The model step measures the complete request that the worker makes to
the trial service. It can include the connection ID, configured output
limit and HTTP status. A successful HTTP response can still contain a
failed trial. Provider attempts, actual token usage, model inputs and
outputs, raw errors and credentials are excluded. An invalid partition
after a successful trial fails the validation step.

Execution traces use the report's access checks and stay out of the
Agent's source data and subsequent sampling. Only opted-in reports have
a history endpoint. Deleting the report or withdrawing its derived data
after source deletion also removes its history. There is no separate
retention timer.

The private spans use parent IDs, nanosecond timestamps, `langgraph.node`
and the AI Vision GenAI operation names `invoke_agent`, `execute_tool`
and `chat`. A future exporter can consume the filtered spans. The graph
disables ambient LangSmith tracing and automatic instrumentation during
invocation. No exporter, model credentials or source Agent key is required
for private history.

## Analysis focus

The focus applies to both execution modes. New reports in the UI default to
problem analysis. Existing jobs and clients that omit `direction` keep topic
analysis.

| Direction | Which samples contribute to topics | Topic → subtopic → action |
| --- | --- | --- |
| `negative` | Observable problems | Unmet request → possible cause → how to check it |
| `positive` | Successful results | Delivered outcome → useful practice → how to repeat it |
| `usage` | All usable samples | General topic → subtopic |

Both directions use the same task decision and short reason for
every usable Trace. Execution status is independent of the task outcome. An
incorrect quote can be a problem despite a clean execution. A recovered
timeout can still lead to success. An unconfirmed external action, incomplete
excerpt or ambiguous request can leave the outcome unknown. The UI retains
these examples for review, with an empty category outside the target. A batch
with no targets still reports its observations. The worker will try discovery
again in the next window if there is no taxonomy.

The worker pairs a target with the newest opposite outcome in the same analysis
window, including across model batches. Both inputs must be identical.
Replies must differ after trimming whitespace. All four previews must be
nonempty, untruncated and free of detected redactions. A media omission
excludes a pair even if two captions are identical.
Matching is in memory. Only the comparison Trace ID is stored. Both samples
must still be in the display window to appear together. Inputs can have
different conversation histories, so a pair suggests a check and cannot
establish a cause. Inspect the original Trace before acting. New links use
`source_system=native` and the current Space, Agent and time bounds. The
[source resolver](../vfe/src/agents/traces/sourceSelection.ts) handles legacy
bookmarks and rejects unavailable explicit sources.

### Design references and limits

- [LangSmith Insights](https://docs.langchain.com/langsmith/insights) uses
  attributes to restrict categorization and separates initial topic discovery
  from subsequent assignments. The [batch report](https://docs.langchain.com/langsmith/insights-batch-reports)
  offers sample references and breakdowns. Here both modes run per Trace.
  A new report is required to replace the taxonomy. Thread completion and
  in-place category refresh would need explicit window and version semantics.
- [Langfuse Topics](https://langfuse.com/docs/observability/features/topics)
  examines outcomes separately from issues. Our focused analyses share a
  three-way outcome contract, with a different target for each direction.
  The [issue rubric](https://github.com/langfuse/langfuse/blob/9daae4bb4893b22f439e56bfd6fcc8858b2c077c/packages/shared/src/topics/default-facets.ts#L282-L310)
  informed the distinction between an existing user problem, a recovered
  error and a failure to deliver. The [classifier](https://github.com/langfuse/langfuse/blob/9daae4bb4893b22f439e56bfd6fcc8858b2c077c/worker/src/features/topics/classifier.ts#L98-L182)
  can reject weak matches. Here the model can explicitly decline a match
  against the available labels. A contrasting reply helps test a proposed
  factor during review. Classification sees only the authorized previews.
- [BERTopic representative selection](https://github.com/MaartenGr/BERTopic/blob/9036123c97aaa9a6cc4bec4a6db1a7caf9209df6/bertopic/_bertopic.py#L4266-L4308)
  informed diversity sampling. [HDBSCAN prediction](https://github.com/scikit-learn-contrib/hdbscan/blob/a70b7b7728159baa37a1200be5fb1ac8289cc284/hdbscan/prediction.py#L463-L493)
  illustrates the tradeoff of holding groups fixed for new points. AI Vision
  uses character trigrams and explicit label IDs. It has no embedding store,
  density clustering, distance threshold or automatic taxonomy retraining.
- LangSmith documents build progress and links to source traces. Langfuse
  documents run cost estimates in Topics history. Its [Topics worker](https://github.com/langfuse/langfuse/blob/370bd76bf28d92c9b7140832dc3c3f97a812aa39/worker/src/features/topics/README.md#L22)
  also has optional text-call tracing behind project and organization controls.
  AI Vision scopes the choice and read access to one personal report.
- [Opik evaluation rules](https://www.comet.com/docs/opik/production/online-evaluation/rules)
  distinguish item selection from scoring and allow spending limits for some
  evaluators. This implementation bounds samples per window. The limit cannot
  cap total spend over a long-running schedule.

## Analysis modes and denominators

A batch defaults to a rolling 1, 7, 14 or 30 days ending at creation.
Two additional presets use the browser's IANA time zone. Yesterday is the
previous complete local day. Last week runs from the previous Monday at
midnight to the current Monday at midnight, excluding the upper bound.
The API freezes both boundaries when the user submits the request. A retry
keeps those dates even after midnight or a daylight saving change. Running
again creates a separate analysis. Continuous mode uses the rolling initial
lookback ending two minutes before the worker claims the job. The claim
freezes this end time. Retry, resume and lease takeover keep the pending
window until publication. New arrivals within that window can still change
the newest samples when the worker rereads the source. Each successful check
advances the exclusive upper bound and schedules the next check 15, 60 or
1,440 minutes later. The next window begins at the previous upper bound,
including after a pause. The cursor uses Trace start time. Later arrivals
can be missed. The UI offers an immediate check and pause/resume controls.
Failures require explicit retry.

The matching count covers all matching Trace starts in successful windows.
Each window samples at most 500 of the latest matches. UI defaults are 20
for rolling windows, 100 for yesterday and 500 for last week. Older
matches in a window above the cap are skipped. Empty input and output pairs
and previously analyzed Trace IDs are excluded from the analyzed count.
The worker reads pages of up to 100 records. A changed total or repeated
Trace ID during paging fails the run before any excerpts go to the model.

Each request covers at most 40 samples. For M missing decisions and T targets,
the usual cost is `ceil(M/40) + ceil(T/40)` trial requests for judgment and
grouping. Full reuse eliminates the first term. Empty windows skip inference.

An isolated invalid field can be rechecked only after the worker verifies
the exact count, row widths and ordered indices. The window holds valid
decisions in memory and collects only unresolved inputs. At least 40 known
non-targets must free one grouping request. The graph can then schedule one
additional assessment batch of at most 40 unresolved inputs with the same
model and prompt. It renews the claim and authorization, and maps results
back to the original traces. No invalid decision is reused or published.
An invalid envelope, a completely invalid batch, insufficient budget,
overflow or another invalid response fails the window without advancing the
cursor. With recording enabled, validation reports the unresolved count and
the extra assessment span is marked `insight.recheck`.

For N eligible samples, the worker checks for two spare requests before
comparing practices. Subtract the actual number of topic batches and any
extra assessment batch from `ceil(N/40)`. A comparison consumes one request
if it yields no proposals and two if it requires a reverse pass.
The bound remains `ceil(M/40) + ceil(N/40)` for judgment and grouping.
At 500 samples the maximum is 26, or 29 with optional review. Usage requires
at most 13. These are per-attempt limits. Provider retries can add charges.
For topic grouping the worker keeps same-request, distinct-reply contrasts
in two-row units when both replies qualify. For discovery above 40 targets
it reserves one unit from each time slice. The slice count is half the
first batch capacity. Within each slice, and when filling spare slots, it
favors previously unseen character trigrams after normalizing numbers.
A singleton fills an odd gap when available.

For a new directional taxonomy, the worker moves up to 20 rows from discovery
to spare capacity in the later batches. The first batch capacity stays
even to keep pairs intact. For example, 90 targets need three calls of
20, 40 and 30 rows. A full 80 targets still require two calls of 40.
For positive discovery the worker discounts repeated templates using the
sum of squared Jaccard similarities to already selected units. It uses
only masked excerpt trigrams and keeps the time slices and paired units.
Ties favor novelty and then larger units and earlier positions. A single
batch still includes all targets.

Within each directional classification batch the worker places related
visible excerpts next to one another by trigram similarity. Numeric
normalization only affects selection and ordering. It never determines
the label or changes the values sent to the model. Every row receives
an independent assignment, and report order is unchanged.

The worker classifies every selected target once per attempt,
reusing the discovered labels for later batches. Rare patterns can land
in the unmatched group. A failed batch leaves the prior published result and
cursor unchanged. Retrying repeats the window and can incur additional charges.

The result filters cover the latest 1,000 analyzed Traces. Problems without
errors and successes with errors are subsets of those outcomes and exclude
missing status. Topic and subtopic shares use the selected target subset.
Paired examples never increase those counts. Yesterday shows hourly counts
and last week shows daily counts. Both use the saved time zone and include
empty buckets. Repeated hours carry an offset. Rolling reports show only
sampled dates in UTC, switching to hours for samples on a single date.
Error rate excludes unknown statuses. Duration
and total Token P50 use nearest rank over known values, including zero.
A category represents the sampled traffic and can overrepresent recent
activity. Follow the scoped Trace link to check original evidence.

The [report](../vfe/src/features/insights/Breakdown.tsx) computes counts from
the saved samples in the browser. It loads the [AntV G2 charts](../vfe/src/features/insights/TopicPlot.tsx)
on demand. Selecting a ring segment, a bar segment, a legend entry or a
topic row highlights the same group across both charts and opens the
corresponding breakdown. Select it again to restore all groups. The report
header opens optional agent review and execution history in separate panels.

## Internal API

All [routes](../aivision-py-be/apps/core/urls/api/insights.py) use
`/api/v1/spaces/{space_id}/insights` with the required `agent_uuid` query
parameter. Responses use the standard platform envelope.

| Method | Relative path | Behavior |
| --- | --- | --- |
| GET | collection | Newest first, 20 items per page, one-based `page` |
| POST | collection | Enqueue `direction`, `question`, `model_connection_uuid`, `days`, `sample_size` (1–500), `errors_only` and `interval_minutes`. A null interval selects batch mode. Optional `node_model_connections` selects per-step overrides. Optional `record_execution` and `investigate` accept JSON booleans and default to false. Only positive or negative analyses can enable `investigate`. |
| GET | `/{uuid}` | Read status, coverage, categories with subtopic actions, summary and evidence including `outcome`, `reason` and `comparison_id`. The latest `investigation` is empty or includes `category`, `subcategory`, `verdict`, `finding`, `next_step` and a list of `evidence` references with `trace_id`, `span_id` and `operation`. |
| GET | `/{uuid}/runs` | Private execution history with spans, newest first, 10 per one-based `page`. Returns 404 when recording is off. |
| PATCH | `/{uuid}` | Send `action` with `update`, `pause`, `resume` or `retry` |
| DELETE | `/{uuid}` | Stop scheduling and remove this analysis |

Omit `period` or send `rolling` for the original behavior. Batch reports can
also send `yesterday` with `days=1` or `previous_week` with `days=7`, both
requiring `time_zone` such as `Asia/Shanghai`. Calendar reports include
`window_start_ms` and `window_end_ms` as Unix milliseconds.

## Verification

The [twelve synthetic trace packs](fixtures/insight-packs/README.md) provide
14 complete business days with at least 50 traces per Agent per day. A smaller
paired set exercises incremental assignment in continuous mode.
The guide describes how to generate OTLP requests, replay the API and worker,
open saved responses in the browser tests and prepare a live trial.

The [synthetic sales assistant fixture](fixtures/insight-scenarios.json) is
shared by the [API and worker tests](../aivision-py-be/apps/core/tests/test_insight_scenarios.py)
and [browser scenarios](../vfe/tests/e2e/insights.spec.ts). The initial 18
examples include eight problems (five without execution errors), seven
successes (two with errors), three inconclusive results and five pairs. The
four later examples include one known and one new pattern in each direction.
The API tests simulate sampling and the model transport. Browser tests use
API fixtures. Neither test sends data to an external provider or measures
model quality.

The [publication regression tests](../aivision-py-be/apps/core/tests/test_insight_publication.py)
run in the database CI jobs. Two separate sessions use `REPEATABLE READ`
to exercise contradictory outcomes and matching outcomes with different
reasons. A third test races a detail read against publication. Only graph
output is simulated in the publication races. SQLite skips these row-lock
tests. To run them against an isolated OceanBase CE instance from the
repository root with the backend environment installed, run

```sh
python=ai-vision/aivision-py-be/.venv/bin/python
export AIVISION_E2E_DB_IMAGES_JSON="$(PYTHONPATH=scripts/ci "$python" -c 'import json, release_assets; print(json.dumps(release_assets.DATABASES))')"
"$python" ai-vision/agent-plugins/tests/framework_e2e/docker_database.py \
  --backend oceanbase --out "$(mktemp -d)/results" --backend-tests . \
  --python "$python" \
  --backend-test-label apps.core.tests.test_insight_publication
```

The [offline benchmark](../aivision-py-be/apps/core/tests/insight_benchmark.py)
provides 49 deterministic cases from twelve domains and a 16-row
[constraint challenge](../aivision-py-be/apps/core/tests/insight_benchmark_constraints.json).
The daily, weekly, initial and incremental slices contain 748, 5,044,
170 and 48 rows respectively. The challenge covers strict bounds, approval,
recovery and missing evidence. Keep the answer key out of model inputs.
To score a saved report for the full commerce day of 2026-12-12 in Shanghai,
run the following from the backend directory.

```python
import json
from pathlib import Path
from apps.core.tests.insight_benchmark import benchmark_case, evaluate

case = benchmark_case("commerce", "yesterday")
report = json.loads(Path("report.json").read_text())["data"]
scores = evaluate(case.expected, report["traces"], direction=report["direction"])
print(scores["confusion"], scores["per_class"], scores["pairs"])
```

Use `previous_week` for 2026-11-30 through 2026-12-06. For cumulative
demo reports combine the initial and incremental keys. Compare rows by
Trace ID, count both false alarms and misses, and check both members of
each contrast. The benchmark rejects partial or duplicate coverage.
Usage analysis has no outcome score. Evaluate coverage and inspect topic
names separately. Synthetic fixture replay tests integration and invariants.
Real model calls are needed to measure prediction quality.

The [seven-day fixture](../aivision-py-be/apps/core/tests/insight_multiday.py)
selects 112 Traces in 56 success/problem pairs from the existing weekly exports
for release, operations, creator and research. Replay `multiday_cases()`
oldest first, preserving the previous day's labels and assignments.
Each direction has seven reference rules on day one, two new rules on day
two and one on day five. One rule returns on day seven after four absent
days. Each direction has 156 same-rule pairs across the week. Check that
prior rows remain unchanged and score both recurring and new rules. Keep
the schedule and answer key out of the model inputs.

From the backend directory, run the worker, API, source and deletion checks.

```sh
export AIVISION_INSIGHT_AGENT="$(mktemp -d)"
.venv/bin/python manage.py test apps.core.tests.test_insight_agent apps.core.tests.test_insight_evidence apps.core.tests.test_insight_pipeline apps.core.tests.test_insight_decisions apps.core.tests.test_insight_node_models apps.core.tests.test_insight_history
.venv/bin/python manage.py test apps.core.tests.test_insight_benchmark apps.core.tests.test_insight_packs
.venv/bin/python manage.py test apps.core.tests.test_insight_multiday apps.core.tests.test_insight_incremental apps.core.tests.test_insight_practices
.venv/bin/python manage.py test apps.core.tests.test_insights apps.core.tests.test_insight_runs apps.core.tests.test_insight_scenarios apps.core.tests.test_insight_analysis apps.core.tests.test_insight_source apps.core.tests.test_insight_windows apps.core.tests.test_insight_visible_evidence apps.core.tests.test_run_insights apps.core.tests.test_serve_with_projector apps.core.tests.test_native_trace_deletion
```

The optional directory receives `agent.json` with the report and run history
for a simulated refund comparison. The agent tests run the graph with
annotated model responses and a synthetic Trace source. From `ai-vision/vfe`
in the same shell, run the browser scenarios to replay the saved responses.

```sh
npm run test:e2e -- tests/e2e/insights.spec.ts tests/e2e/sidebarTraceInstance.spec.ts
```

For live acceptance, use a dedicated Space and approved model with synthetic
Trace content. Verify first discovery, a later incremental window, pause and
resume, model failure recovery, source links, and deletion. Compare labels
against the source conversations before assessing their quality.

For a grouping-only comparison, freeze the Trace IDs, observations and
outcomes. Count pairs within each scenario. A reference match shares a
known factor and a predicted match shares both topic and subtopic.
Unmatched and missed targets form no predicted pairs. Report pair
precision, recall and F1 alongside unmatched target counts. Inspect
merged and split factors separately. For the same reports, break down
requests and tokens by discovery, assignment and practice comparison.
List retries and failed attempts separately. More detailed responses can use more tokens
even when the request count stays constant.

Repeat positive discovery on identical decisions. Compare co-assigned
Trace pairs across runs so a label rename alone cannot change agreement.
Check a continuous update twice, once after new discovery and once with
a saved taxonomy. Measure how many recurring rules return to their old
groups and how many novel rules receive distinct groups. The historical
`novel_unmatched` statistic only counts abstentions. It cannot distinguish
a useful addition from a forced assignment to an unrelated rule.
