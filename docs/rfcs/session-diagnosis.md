---
rfc: null
title: "Diagnose a Session across multiple Agent turns"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-19"
decision_record: null
---

# Diagnose a Session across multiple Agent turns

**Decision requested.** Should AgentLens treat a snapshot of one Session as one diagnostic
sample, with evidence from multiple Traces? This draft proposes a first check for Coding
Agents that asks whether a failed test passed in a later turn. It proposes manual runs
first, then opt-in online diagnosis. Both use the same evidence and verdict rules.
[Tracking issue #427](https://github.com/antgroup/ai-vision/issues/427)

## Problem and goals

Consider a developer reviewing three turns in the same workspace.

| Turn | Recorded action | What the reviewer knows |
| --- | --- | --- |
| 1 | `pytest tests/test_cart.py::test_total` reports `test_total` failed | The cart test failed. |
| 2 | The agent edits the implementation and lint passes | Lint passed. The cart test is still in question. |
| 3 | The same command runs again and reports `test_total` passed | The reviewer can now verify recovery by comparing turns 1 and 3. |

Today the [Session drawer](../../ai-vision/vfe/src/components/traces-otel/NativeSessionDetailPanel.tsx)
lets the developer inspect each turn and ask the Trace assistant about loaded data. A
[saved diagnosis](../../ai-vision/aivision-py-be/apps/core/services/QUICK_DIAGNOSIS.md)
accepts 1–10 Traces and evaluates them individually. Some [specialist checks](../../agentlens/docs/diagnoser/specialists.md)
use the message history recorded for a particular model request. None of these paths saves
a judgment that connects the original failure to a later rerun.

The developer should be able to open a report that says **“The cart test failed in turn 1
and passed on rerun in turn 3”**, inspect both source steps and flag a mistaken match.
The report should identify the time range it covers and survive later turns without changing
its meaning. Recovery alone establishes neither what fixed the failure nor completion of the
user's broader task.

## Proposal

### What the user sees

Add **Diagnose Session** and **Diagnosis history** beside the assistant on an authorized
native Session. Preview the absolute time range, turn count, available checks and any
reason the selection cannot run. A turn here is one Trace in the Session view. If search
highlights two of twelve turns, the preview says that all twelve are in scope.

Run one saved Session diagnoser. Show the result first, followed by the covered range,
any evidence gaps and an ordered list of supporting actions. Each citation opens the
corresponding Trace and, where available, the exact Span. Keep the original turn numbers
when the current view changes. Distinguish the saved result from the live Session.
**Run again** takes a fresh snapshot and uses the current saved definition.

With **Automatic diagnosis** enabled, show when the Session will next be checked and why.
If the developer resumes work, label the last report **Through turn 2** while waiting for
turn 3. History shows each evaluated snapshot, its trigger, cutoff, rule version and any
change in verdict. A pause alone cannot establish that the developer finished the task.

### What changes in the existing pipeline

| Component | Reuse | Add or change |
| --- | --- | --- |
| AI Vision frontend | Session navigation, run dialog, polling, history and feedback controls | Preview the scope, display cross-turn evidence and route results by target type. |
| Django | [Execution authorization](../../ai-vision/aivision-py-be/apps/core/services/diagnosis_authorization.py), trusted datasource selection and [request receipts](../../ai-vision/aivision-py-be/apps/core/services/diagnosis_quick_run.py) | Resolve the complete selection, own subscriptions and due times, bind receipts to snapshots and authorize history and results. |
| Native source | Canonical Session membership and Trace version checks | Expose ordered, replayable changes and a consistent read position for online diagnosis. |
| AgentLens control plane | SigNoz Dataset, managed Job, Task creation, frozen definitions, scheduling and recovery | Add a Session selection and a versioned execution policy. Each Job has one target type. |
| AgentLens worker | [Trace retrieval](../../agentlens/src/agentlens/service/datasource/signoz.py), per-Trace projection, applicability checks and result handling | Verify all source versions, assemble ordered facts and invoke a Session diagnoser once per snapshot. |
| Results | Logical record identity, OTLP transport through Antcollector, SigNoz readback and review versions | Store a Session result, track every input through deletion, and report Session counts separately. |

### Select and freeze one sample

Keep the existing Trace `runs` and `quick-runs` contracts. The following routes are proposed
under `/api/v1/spaces/{space}/diagnose` for the caller's `agent_uuid`.

| Route | Proposed contract |
| --- | --- |
| `POST session-runs/preview` | Accept an exact `session_id` and absolute `from` and `to` in epoch milliseconds. Return scope, count, eligibility, saved choices and a selection digest. No Task or model call. |
| `POST session-runs` | Accept the same selection plus `selection_digest`, `request_id` and one `diagnoser_uuid`. Reuse the provisioning and accepted responses with owned resource IDs. |
| `GET session-runs/history` | Page through the caller's authorized runs for that exact Agent and Session ID. Show the window, count, definition version, execution time and outcome for each run. |
| `PUT session-policies/{diagnoser_uuid}` | Set enabled state, idle delay, end grace period, filters and sampling rate for this Agent. Return the effective settings, revision and eligibility. Require the previous revision for edits. |

Django checks current Space membership, execution permission and the caller's own Agent
and observation subject. The server supplies the datasource and scope. A Session ID alone
cannot authorize access. Scope the history key to the organization, Space, Agent, observation
subject, datasource and case-sensitive Session ID. Reported end users and the authenticated
operator are different identities. Reject conflicting end users in the first version.

1. Resolve membership using the [canonical Session query](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/provider.py)
   with `canonical-trace-v1` and the fixed half-open interval `[from, to)`. Ignore list filters,
   pagination and UI-loaded subsets. Order members by start time in nanoseconds, then Trace ID.
   A tie-breaker gives stable numbering without establishing causality.
2. Build an ordered manifest with scope, window, selection semantics and each member's
   Trace ID, native source identity, content revision, maintenance generation and Span
   count. The digest covers these stable fields. Exclude the generated snapshot UUID and
   creation time. The browser supplies no authoritative member IDs, Spans or completeness flags.
3. For a new request, recheck the selection digest. AgentLens validates the saved definition
   in the same Space and Agent and checks its version again at acceptance. If the selection
   or prepared definition changed, return a conflict and offer a refreshed preview. Freeze
   the manifest and definition with the Task. Keep private configuration inside AgentLens.
   Store references and versions in the manifest, without copying conversations.
4. For a repeated request, check current access and the existing receipt first. The same
   request and intent recover the original accepted Task even if another turn arrived.
   A different intent under that ID conflicts. Resume an unaccepted plan only after
   revalidation. Never recreate an expired or withdrawn run on replay.

### Read the frozen members

The [Runner](../../agentlens/src/agentlens/kernel/worker/runner.py) would dispatch by
`target_type`. Existing definitions default to `trace`. Check compatibility when binding
the Job, freezing the Task and executing it. Introduce a Session input and an
`evaluate_session` entry point. Existing Trace rules, custom code and prompts retain
their current inputs.

AgentLens verifies each member's scope, origin and complete Span set against the manifest.
The current explicit reader can fetch at most ten IDs at a time and has no relative time
cutoff. A twelve-turn Session may require multiple reads within one Task. Restore manifest
order after reading and apply the check once. Reject the entire selection if any member
is missing, unauthorized, only partially readable or consists solely of internal diagnosis
outputs. For a Trace cut by the window, offer a wider range before running.

**A source ID identifies a retained Trace instance. Its content can still change.** Extend
the read path to verify the revision and maintenance generation through the read, as in
the platform's [version checks](../../ai-vision/aivision-py-be/apps/core/trace_query/signoz/selected_sources.py).
If the provider cannot make that guarantee, disable the capability. Bound member count,
Span count and bytes separately. Reject oversized selections with guidance to narrow the
range. A rescued Task must use the original manifest. A changed member that cannot be
read at its frozen version fails the run. A newly appended turn stays outside it.

### Session trajectory structure

The cart example needs three turns, two test results and one link between them. A reviewer
should be able to follow that link without losing the intervening edit or mistaking lint
for a rerun. Build one `SessionProjection` for the frozen snapshot. Manual and online
diagnosis use the same structure.

| Proposed object | Contents | Purpose |
| --- | --- | --- |
| `SessionProjection` | Snapshot UUID, projection version, ordered turns, relations and coverage | One diagnostic input. Coverage records observed facts and gaps by turn. |
| `TurnProjection` | Manifest member, display position, runtime Projection and execution nodes | Keep each Trace's request, output, actions and local call structure together. |
| `ExecutionNode` | Trace and Span IDs, local parent if known, start and end times, references to projected facts | Show nested and parallel work. Several facts can describe one invocation. |
| `ActionRelation` | Kind, source and target fact references, supporting fields and matching rule version | Explain why two actions are related. The diagnoser decides what that means for the verdict. |

#### Assemble the trajectory

1. Restore manifest order after all read batches. For each verified Trace, use its
   [runtime projector](../../agentlens/docs/projection/trace-contract.md) to extract
   the current request, final visible output, interruptions and steps. Keep the original
   Spans available for evidence checks. The [public serializer](../../agentlens/src/agentlens/service/datasource/projection/serialization.py)
   truncates content. Previews and saved report summaries cannot reconstruct this input.
2. Build each turn's execution tree from recorded parent Span IDs within that Trace.
   Keep parallel branches and their intervals. Leave orphaned nodes unattached and
   record the gap. Preserve the runtime's projection errors for invalid request roots.
   Attach [Coding facts](../../agentlens/src/agentlens/service/datasource/projection/projectors/coding/models.py)
   to the originating action. A file mutation or test result derived from a tool call
   adds no second invocation.
3. Add only the current exchange to the conversation timeline. Keep replayed history
   separately as evidence of what a model saw. Two actual calls with identical text
   remain two calls. Preserve redactions, truncation and unknown results. A successful
   read cannot establish that the agent reported everything.

Use the same nodes for conversation, execution and Coding views. A reviewer can expand
a turn or follow a finding to its supporting steps. Resolve each [source reference](../../agentlens/src/agentlens/service/datasource/projection/models.py)
against the frozen member using Trace ID, Span ID, field path and optional call ID.
The [Coding adapter](../../agentlens/src/agentlens/service/datasource/projection/projectors/coding/adapter.py)
can use a call ID or Span ID as its local action ID. Neither is unique across Traces.
Turn numbers are display positions within a snapshot.

#### Link actions across turns

Start with `recheck_of`. Index verifications by verified workspace, recorded directory,
tool, exact command and check identity. Distinguish a command from a named test. If a
single invocation reports several tests, identify each endpoint by test ID and the exact
result field or array item within its source Span. Record a gap if a result cannot be
attributed to one test.

Within each group, link a later check to its most recent unambiguous earlier execution
in a different turn. Require the earlier action to finish before the later one starts.
Keep every execution in a chain of reruns. An unresolved identity, overlapping intervals or missing
timestamps leave a gap when they prevent a unique match. Never use display order to
break such a tie. Keep unresolved candidates available to the check below.

| Turn | Observed actions | Relation and interpretation |
| --- | --- | --- |
| 1 | `T1/S7` runs the cart test and reports failure. | Preserve the named failure and its result field. |
| 2 | An edit and a passing lint run. The prompt repeats the failure. | Neither action matches the test. Replayed text adds no execution. |
| 3 | `T3/S7` runs the same test and reports a pass. | `T3/S7 recheck_of T1/S7`. The two result fields establish recovery. Which edit fixed the test remains unknown. |

The link survives a correction from pass to fail if the check identity and ordering
still match. Its evidence and verdict change. This distinction also applies to future
relations. Matching paths within one workspace can establish `modifies_same_file`.
Claiming a revert requires the relevant before and after contents. A user correction
followed by an edit needs separate semantic review.

Keep a subagent invocation in its parent's execution tree. [OpenCode](../../ai-vision/agent-plugins/opencode/observ-opencode/src/hooks/index.ts)
can put the child's conversation ID on a Span in the parent Trace. This adds no turn.
An [asynchronous Claude Code child](../../ai-vision/agent-plugins/claudecode/cchooks/src/common/otel.rs)
can have its own conversation. A future `delegates_to` link requires a unique invocation
mapping within the authorized snapshot. An external or ambiguous child stays unresolved.
Delegation alone proves neither a return nor use of the result by the parent.

#### Re-evaluate incrementally

**Reuse verified work and judge the complete new snapshot.** A full rebuild is the
reference behavior. Enable reuse only where it produces the same ordered actions,
relations, gaps, evidence and deterministic verdict. A retry always uses its original
snapshot. A new evaluation compares its manifest with the last compatible one.

1. Recheck access, membership, completeness and every source version, including cache
   hits. Reuse only immutable, successful per-Trace facts keyed by authorized scope,
   effective redaction policy, Trace and native source IDs, revision, maintenance generation,
   Span count, runtime and projector version. Create a fresh Trace for a changed member.
   [project_trace](../../agentlens/src/agentlens/service/datasource/projection/service.py)
   returns an existing projection or error unchanged. Keep cached facts in bounded
   worker memory and apply the same deletion rules as for reports.
2. Compare member identities and versions, ignoring display positions. For each added,
   changed or removed member, collect the check identities from **both** its old and
   new facts where present. Rebuild the ordered turn list and rescan each affected
   group in full, replacing its links even if the group is now empty.
   A late insertion can replace a link between two unchanged turns. Rebind retained
   references to the new manifest and recompute coverage. If dependencies are ambiguous
   or the matching rules change, rebuild all links. A cache miss falls back to verified
   source data. If the frozen version is unavailable, fail the run.
3. Run the diagnoser once on the resulting Session. If a rule changed, the next run
   can reuse compatible facts but must judge them again. For automatic deduplication, `projection_version`
   covers the projector, assembly and relation versions and the effective redaction policy
   digest. A redaction change invalidates cached facts, links and citations. Enforce the
   current policy before displaying history. Keep feedback on its original snapshot.
   Revocation or deletion blocks reuse.

| Independent change to the cart Session | Work required |
| --- | --- |
| Append turn 3 | Reuse turns 1–2, project turn 3, revisit the cart test and evaluate all three turns. |
| Correct turn 3's result without changing the Trace count | Reproject turn 3 and refresh the link's evidence. The verdict changes from GOOD to BAD. |
| Insert a delayed matching rerun between turns 1 and 3 | Rebuild the chain through the inserted action. Renumber only the new snapshot. |
| Correct the command in turn 3 to lint | Remove the stale test link and reconsider both test and lint groups. The cart failure has no observed recovery. |

### Did a failed verification pass on rerun?

Start with a deterministic `signal` for Coding Agents. It makes no model requests and
contributes no quality score. Reuse the [existing verification logic](../../agentlens/src/agentlens/diagnoser/executors/rule/builtin/coding/test_execution.py)
for identifying candidate checks and recognizing masked shell results.

Track a failure that remains unresolved at the end of a turn and has a later turn to
inspect. A same-turn recovery or a failure first seen in the last turn alone is out of scope.
Match the tool, exact command, explicitly recorded directory, verified workspace and,
for a named test, its test ID.
Require the failed action to finish before the later check starts. Keep each failed check
separate. A later failure of the same check reopens it.

Require a sourced check result or an unmasked exit status attributable to that check.
An exit status supports a command-level claim only. A named test may have been removed
or skipped, so claiming that it passed requires its explicit result.
The current [tool classifier](../../agentlens/src/agentlens/service/datasource/projection/projectors/coding/tool_actions.py)
can fall back to Span status. Preserve the origin of the result for this check so that
a successful tool invocation alone cannot count as a passing test.

| Evidence within the selected window | Result |
| --- | --- |
| Every eligible failure has a confirmed later pass and remains resolved | GOOD. Cite the failure and matching rerun for each check. |
| At least one eligible check remains conclusively unresolved at the cutoff. The last rerun failed or there was no matching rerun and no evidence gap. | BAD. Say which check had no observed recovery by the cutoff. Preserve other recoveries. |
| No eligible failure, or a decisive rerun has unknown identity, order or result | SKIP. Distinguish inapplicability from missing evidence. |
| Source read, version verification, projection or execution breaks | Fail the Task or check at the responsible layer. Keep infrastructure errors distinct from the agent's behavior. |

An established unresolved check takes precedence over unknowns for other checks. Report
those gaps separately. A plausible rerun with hidden results leaves that check uncertain.
Later edits do not turn a past recovery into proof that the current code was verified.

### Report, count and withdraw

Use `target_type=session` and `target_id=snapshot_uuid`. Keep the logical Record key
`(task_uuid, target_type, target_id, diagnoser_uuid)` across attempts. A Session Record
contains a `session_snapshot` in place of `trace_snapshot`, with the safe definition summary,
range, coverage and necessary display facts. Each metric can cite multiple verified
references with turn number, Trace ID, optional Span ID, field path and evidence role.
Never invent a missing location. Recheck current access and source identity on drill-down.
If the original version has changed, label the available data as current.

Count one Session in `source.total` for twelve member Traces. Version the
[statistics contract](../../agentlens/src/agentlens/domain/task_stats.py) and separate
Session and Trace trends, filters and examples. Keep member counts and evidence coverage
separate from verdict counts. Use the last activity in the window for report time and
the Task's persisted `scheduled_at` for manual run statistics. Preserve the manual run's
full result policy. A skip produces counters and a reason without a Record. The UI must
distinguish skips, failed runs, pending readback and withdrawn results.

The [current Record](../../agentlens/src/agentlens/domain/diagnosis_record.py) can bind
only one native source. A Session report may cite turns 1 and 3 but still depend on turn 2.
Index **every input** by full native source identity through the lifetime of derived data,
including after Task expiry. Update both [Django receipt lookup](../../ai-vision/aivision-py-be/apps/core/services/trace_deletion.py)
and [AgentLens deletion lookup](../../agentlens/src/agentlens/service/trace_deletion.py).
Verify the receipt owner, current permissions, Task, target type, snapshot and member
digest on reads and feedback. Feedback continues to require management permission.

Deleting any member withdraws the entire dependent report, feedback versions, prior attempts,
sample-bearing statistics, cached copies, pending receipts and replay paths. Prevent fallback
to an older attempt. Carry all trusted source references through publication and reject late
writes at the final sink. Keep persistent Session diagnosis disabled until deletion and
publication work together across Django, AgentLens, Antcollector and SigNoz.

### Online diagnosis

#### When does a Session become due?

Start disabled. The owner opts in for one Agent and saved Session diagnoser with
`diagnosis.execute` and the same personal binding as a manual run. This grants no
[general Job management rights](../../ai-vision/aivision-py-be/apps/core/permissions/space.py).
Use one policy per owner, Agent and diagnoser. The stable key `S` combines the owner,
full Session history scope above and diagnoser UUID. Editing a policy keeps this key.

The [personal Trace Job](../../ai-vision/aivision-py-be/apps/core/services/personal_diagnosis.py)
reads a delayed hourly window. [Session last activity](../../ai-vision/aivision-py-be/apps/core/trace_query/canonical_sessions.py)
comes from Trace timestamps. Neither tells us when an older Trace gained a missing tool
result. Use two clocks. **Server commit time** controls readiness. **Trace and Span times**
order evidence and determine the displayed range.

1. **Discover changes.** Add a durable native change cursor per source partition. Begin
   at enablement. Only new live activity selects a Session. Ignore historical imports,
   diagnosis outputs and duplicate deliveries. Resolve membership using the drawer's
   [Session ID rules](../../ai-vision/aivision-py-be/apps/core/trace_query/semantics/observations.py).
   A new Trace or a change to any member's evidence advances the Session's input
   revision, even if the last turn is unchanged. Record the
   highest applied position per partition so replay cannot restart the idle clock.
   If a Trace changes Session, invalidate both memberships and resolve each independently.
   Persist the source position, server time and affected Session updates together in
   Django before acknowledging a page. Resume after outages. If a cursor expires, suspend
   admission for that partition and reconcile against a complete source snapshot.
   A maintenance reset requires the same reconciliation. Rebuilding an index alone
   must never schedule a historical sweep.
2. **Select once per Session.** If sampling is enabled, use a stable bucket derived from
   `S` across turns and retries. A matching turn can admit the Session. Keep tracking
   subsequent activity even when the new turn does not match the filter. A failure filter
   must still let the diagnoser see a later pass.
3. **Wait for quiet.** For each `S`, persist the newest input revision, last change time,
   optional end marker, policy revision, due time and active run. Apply the following
   proposed defaults using the server clock. Persist deadlines across process restarts.

| Event | Effect on the pending check |
| --- | --- |
| New or revised evidence committed at `t` | Replace the pending revision, clear any prior end marker and set `due = t + 10 min`. Continuous activity keeps postponing the check. |
| Trusted task-end marker covering that exact revision, received at `e` | Advance the deadline to `min(due, e + 60 s)` to allow trailing writes. Ignore stale or duplicate markers. A marker alone never creates a sample. |
| Ordinary turn end, repeated delivery or unchanged scan | Keep the deadline. [OpenCode](../../ai-vision/agent-plugins/opencode/observ-opencode/src/hooks/session.ts) can emit a Session end on every idle turn. Only integrations with an explicit task-end contract qualify for the faster path. |
| Timer fires | A new Django worker scans due rows in bounded batches, initially every 30 seconds. Recheck revision, policy, deadline, authorization and source visibility before reserving work. |

At a due scan capture the source's committed position. This is the **input cutoff**.
Catch up through that position and resolve consistent membership there. Later commits
belong to the next revision even if they arrive before the reservation commits. Abandon
the plan if a newer input is already known locally. If a turn is still open, the source
is behind or the read is inconsistent, defer and recheck. Back off on transient errors
and expose overdue checks. For the recovery rule, wait for at least two turns.
Never treat a missing page as an empty Session. A superseded timer cannot claim a newer
revision. Keep automatic diagnosis unavailable on sources without these guarantees.

#### What happens when work resumes?

At each due time resolve **all** authorized turns through that source position, including
earlier turns needed for context, even if they predate policy activation. Disclose this
scope at opt-in. Freeze the absolute evidence range and ordered manifest. Reject known
truncation, mixed identities or over-limit input with a visible reason. Do not slide the
start forward to make the sample fit. Whenever new input is observed, move the previous
verdict out of current counts and show it in history. If too few turns remain, show
insufficient evidence until the Session qualifies again.

- **Before reservation**, coalesce known changes into the pending check.
- **After reservation**, leave the accepted input immutable. Allow one active automatic
  Task and one pending revision per `S`. Each change replaces the pending revision and
  resets its timer. Once the active Task terminates, run the newest revision when due,
  immediately if overdue. Delayed result delivery does not block the next Task.
- **After a verdict**, a new turn or correction reopens the same Session. Re-evaluate
  the full snapshot so a later failure can reverse an earlier recovery. Preserve feedback
  on its original report. An unchanged verdict on different evidence is still a new report.
- **On policy changes**, invalidate outstanding timers and recompute pending deadlines.
  A definition edit alone never initiates a historical sweep. Use the current definition
  at the next reservation. Pausing discards pending timers and lets authorized, reserved
  work finish. Resume from new live activity. Recheck the binding at submission and
  publication. Revocation blocks both. Deletion invalidates pending work and withdraws
  every dependent version as described above.

#### How do we prevent duplicate work and results?

The [cron scanner](../../agentlens/src/agentlens/kernel/master/schedule_scanner.py)
checks a Job and schedule time. Two timers for the same input can have different times,
and two Sessions can be due simultaneously. Give online work a separate identity.

```text
input = ordered (trace_id, native_source_id, content_revision, maintenance_generation, span_count)
run_key = digest(S, input, selection_semantics, projection_version, diagnoser_definition_digest)
```

Use a versioned canonical encoding. Include every field that changes the judgment. Exclude
timer time, trigger reason, polling window, execution attempt, random IDs and timing-only
policy edits. Keep the full selection digest for source verification. An end marker and
an idle scan of the same input must converge. Manual runs keep their own request receipts
and never replace automatic results.

1. **Reserve once.** Lock the candidate and compare the observed input and policy revisions.
   In one Django transaction insert a unique `run_key`, a monotonically increasing run
   number within `S`, the frozen plan with its cutoff, owned IDs and a durable submission
   request. Mark the slot occupied and consume the pending revision in that transaction.
   Contenders reuse the receipt. Retry delivery with the same IDs after a lost response.
   Following the [existing receipt pattern](../../agentlens/docs/adr/job/quick-request-receipt.md),
   AgentLens atomically binds the key and verified plan to one Task. Reject a conflicting
   plan. Reconcile uncertain submissions before releasing the active slot.
2. **Publish once.** Reuse Task dispatch, rescue and [attempt ownership](../../agentlens/docs/adr/task/attempt-ownership.md).
   Repeated physical writes are possible. For GOOD and BAD require the winning terminal
   attempt and its matching logical Record. Apply the outcome once per `run_key`. A repeated
   delivery cannot overwrite reviewer feedback. Persist SKIP and failure status
   on the receipt even without a Record. Keep a minimal replay guard through Task cleanup
   and withdrawal. Terminal failures do not reopen the key. A user may start a separate
   manual run. Automatic work resumes on changed evidence.
3. **Count once.** Publish through a conditional update for the current input and newest
   reserved run number in `S`. A late older result can complete history only. Pending
   readback, SKIP, failure or withdrawal cannot bring back an earlier BAD. Count at most
   one current verdict per `S`. Track historical executions separately by `run_key` and
   frozen `scheduled_at`. The [existing statistics reader](../../agentlens/src/agentlens/service/task_stats_store.py)
   keeps one successful point per period within a Job and owner. Group by logical run
   first for Sessions so simultaneous checks survive.
4. **Keep one open finding per `S`.** In the same conditional update, a current BAD opens
   a finding or refreshes its evidence. Pending, SKIP and failure leave recovery unknown
   and keep the finding open. Only a current GOOD resolves it. A subsequent BAD can then
   open a new finding. Withdrawal removes dependent findings without reviving older ones.

#### Example with a resumed Session

Times below are server times. Assume each scan runs on time and the source is caught up.

| Time | Event | Expected result |
| --- | --- | --- |
| 09:00, 09:02 | The cart test fails, then lint passes. | The 09:10 timer is stale. At 09:12 reserve run 1 for turns 1–2. |
| 09:13 | The test passes in turn 3 while run 1 is executing. | Queue a new check for 09:23. Run 1 finishes BAD at 09:13:30 for its original cutoff. |
| 09:14 | A trusted end marker covers turn 3. | At 09:15 reserve run 2. It reports GOOD for turns 1–3. |
| 09:23 | The old idle timer fires and a delayed BAD from run 1 arrives. | Two historical runs, one current GOOD, no third Task and no new finding. |
| 09:25 | A late correction to turn 3 changes the named test result to failed. | Even with three turns and the same last activity, run 3 is due at 09:35. Its BAD can open a finding. |

## Alternatives and tradeoffs

| Alternative | Benefit | Limitation |
| --- | --- | --- |
| Keep manual investigation and assistant Q&A | No new storage or execution contracts | Each reviewer must reconstruct the comparison. There is no repeatable check or saved judgment to review. |
| Summarize existing Trace verdicts | Cheap when all checks have already run | A passing lint check and a passing rerun can give the same counts. The summary loses check identity and order. |
| Flatten the Session into a synthetic Trace | Existing executors could accept the input shape | Multiple request roots, repeated prompt history and unrelated actions break the assumptions behind a single Trace projection. |
| Copy every raw Span into each run | Replay remains possible after source changes | Duplicates sensitive content and increases storage and deletion work. The proposed manifest instead sacrifices exact replay when a source version expires. |

### What online evaluators can teach us

[LangSmith](https://docs.langchain.com/langsmith/online-evaluations-multi-turn) groups
production Traces by thread and waits for inactivity after the last ingestion. Its default
is ten minutes. It can merge incremental messages and remove replayed history. A separate
trajectory view includes child model calls, tools and results. The distinction matters
for our example. The final assistant reply can claim success even when the tool ran only
lint. The [trajectory model](https://docs.langchain.com/langsmith/online-evaluations-trajectory-model#view-evidence-for-feedback)
also shows how a reviewer can move between several source passages for one judgment.

[Langfuse](https://langfuse.com/resources/engineering/evaluating-sessions-conversations)
supports custom Session scores and human annotation. Its documented online judge can
target an observation carrying the history, optionally selected by an application end
tag. The score belongs to that observation. As of 2026-12-19, its public code includes
[gated Session rules](https://github.com/langfuse/langfuse/pull/22294),
[size checks before fetching payloads](https://github.com/langfuse/langfuse/pull/22411)
and [multi-Trace assembly](https://github.com/langfuse/langfuse/pull/22406).
The [worker at this revision](https://github.com/langfuse/langfuse/blob/8c2cdc7bff426524d636f3081d38ab3bcb3bf10a/worker/src/features/evaluation/fetchEvalRules.ts#L73-L95)
still omits Session rules. We can reuse the design ideas independently. Check size before
reading content and key each action by both Trace and Span ID. An ID reused in another
Trace must never connect a test to the wrong parent.

Langfuse's [proposed ingestion filter](https://github.com/langfuse/langfuse/pull/22404)
also illustrates stable sampling by project and Session. We borrow this idea and
LangSmith's idle trigger. The revision, resumption and publication rules above are
AI Vision proposals. Running on every turn gives earlier feedback at the cost of repeatedly
reading the same history. Waiting only for explicit completion would miss integrations
without a reliable end event.

## Impact and compatibility

This RFC changes documentation only. Implementation would require coordinated changes to
the UI, Django, AgentLens and the evidence storage path. Preserve existing Trace API payloads,
history, verdicts and scoring. Read older records under their original schema. Keep one
target type per Job so a chart never silently changes its denominator. Do not send Session
targets to legacy custom executors.

Before enabling writes, deploy compatible result readers, access checks, deletion support
and workers. Version the execution snapshot, Session projection and check definition.
Reject unsupported versions. To roll back, stop new submissions, drain or cancel in-flight
work and keep compatible readers and deletion handlers until the data they serve expires.
Update the separate user guides when the feature becomes available.

## Validation and implementation scope

These are proposed checks for implementation review.

**First measure usefulness.** On authorized, redacted Coding Sessions, have reviewers label
failed checks, matching reruns and genuinely ambiguous cases. Compare the proposed check
with manual review and per-Trace verdicts. Report the proportion of eligible Sessions with
a determinate result, false matches, missed recoveries, skip reasons and the fraction of
citations a reviewer can open. Use measured workspace and exit-status coverage to decide
whether to ship this rule or improve collection first.

**First delivery.** One manual run on one native SigNoz Session owned by the caller's
Agent binding, with one saved Coding rule, history, evidence, feedback and withdrawal.
Exclude shared views and external Langfuse sources. Validate the following before rollout.

| Test | Expected observation |
| --- | --- |
| Replace turn 3 with lint or a run in a known different workspace | BAD. Neither resolves the original failure. |
| Record only a successful Span or a zero exit code without the named test result | SKIP. Neither proves that the named test passed. |
| Run the same check in three ordered turns | Fail → fail → pass gives GOOD. Fail → pass → fail gives BAD. Overlapping actions cannot prove recovery. |
| Reuse a Span ID across Traces and replay the earlier failure in a later prompt | Both actions keep their original parents. The replay adds no failure. Each citation opens the correct Trace and Span. |
| Report two named tests in one invocation, then reverse their outcomes on rerun | Separate links for each test. A pass for one cannot resolve the other. Each link opens the correct result field. |
| Compare incremental assembly with a full rebuild for each cart change above, including out-of-order reads and an empty cache | Identical order, action counts, links, gaps, source fields and verdict. Earlier snapshots retain their numbering. |
| Redact a previously visible result without changing Trace IDs | No prior unredacted fact, citation or verdict can satisfy the new run. A required missing result leaves the check uncertain. |
| Run matching tests in parallel and reference a child outside the selected Session | No inferred recovery from overlapping actions and no extra member. The report identifies the evidence gaps. |
| Search matches two of twelve turns, with a read boundary between failure and rerun | All twelve members in order, one sample, one judgment, both links open the correct steps. |
| Reuse a Session ID across Spaces, Agents or users. Revoke access before reading a result. | No cross-scope data, no mixed-user judgment and no stale cached access. |
| Append a turn after acceptance, lose the response and rescue the worker. Separately change an existing member's revision. | Retries retain the Task and original membership. Unreadable frozen evidence fails explicitly. A fresh run can include new turns. |
| Delete uncited turn 2 after Task expiry, then deliver a delayed feedback write | The entire report stays withdrawn across search, direct links, history and older attempts. Verify against the actual collector and storage service. |
| Read existing Trace runs and stats during upgrade and rollback | Identical counts, links, verdicts and retry behavior. |

**Second delivery, opt-in online diagnosis.** Start with the same deterministic check.
First replay authorized change sequences without submitting Tasks. Measure cursor lag,
delay beyond the deadline, duplicate reservations, re-evaluations per Session and cost
per distinct snapshot. Compare the proposed idle and end delays with labeled pauses.
Before enabling a limited rollout, exercise these cases with a controlled clock and
concurrent workers, then verify restart and delayed publication against real storage.

| Test | Expected observation |
| --- | --- |
| Replay the example above. Repeat with an ordinary turn-end event. | Three logical runs. The ordinary event leaves run 2 due at 09:23. |
| Send new evidence during the end grace period, then repeat the old marker. | The fast deadline is invalid. Only the latest input runs after its own quiet period. |
| Race two workers, lose the acceptance reply, restart and rescue the Task. | One reservation, one Task, one winning result and one statistical contribution. |
| Resume twice during a slow run. Deliver its BAD after the successor skips. | Only the newest pending input runs. Current status is SKIP. No stale BAD appears. |
| Move the only failing Trace from Session A to B. | Invalidate both memberships. If A no longer qualifies, it has no current verdict. Evaluate B from its own authorized evidence. |
| Observe BAD → SKIP → BAD → GOOD → BAD on distinct inputs. | The first two BAD results share one finding. GOOD resolves it. The final BAD opens another. |
| Process two Sessions in the same period. One stays BAD across two revisions. | Two current samples, three historical runs, one finding for the continuously failing Session. |
| Lose the source cursor, revoke access or delete an uncited turn during dispatch. | Suspend and reconcile the gap, reject unauthorized work or withdraw dependent results respectively. No delayed write restores a report. |

**Possible later work.** A Session LLM check could compare an explicit user correction
with subsequent actions, respecting revised instructions. Reuse model connections and
the Judge ledger, budget by Task, snapshot and frozen diagnoser across retries, and validate
cited evidence IDs. Bound input and output tokens. Skip when required context exceeds the
budget rather than silently dropping earlier turns. Other candidates include repeated work,
token efficiency and goal completion after separating distinct tasks within a Session.
Neither delivery has a release commitment.

## Open questions and related records

1. Is a visibly bounded Session window useful enough, or should certain checks require
   an explicit end-of-task signal?
2. Which collected facts can reliably identify the same workspace across turns? What
   coverage and false-match rates would justify enabling the recovery check?
3. What member, Span and byte limits can the native source and evidence sink support
   while preserving version checks and complete withdrawal?
4. Which integrations can prove a task-end marker covers the current revision? How often
   would a ten-minute pause split active work, and which sources can supply a replayable
   change cursor and consistent membership at the same position?

[Issue #427](https://github.com/antgroup/ai-vision/issues/427) tracks the proposal and
decision. Link independently scheduled work there as sub-issues. Related work includes
[interactive investigation #307](https://github.com/antgroup/ai-vision/issues/307) and
the [native Trace deletion proposal](0004-trace-deletion.md).

Implementation would need component review of the following AgentLens contracts.

- [trace/runtime-input@20260823-0234](../../agentlens/docs/adr/trace/runtime-input.md#trace-runtime-input20260823-0234)
  and [dataset/target-selection@20261009-2200](../../agentlens/docs/adr/dataset/target-selection.md#dataset-target-selection20261009-2200)
- [task/execution-snapshot@20261103-1505](../../agentlens/docs/adr/task/execution-snapshot.md#task-execution-snapshot20261103-1505)
  and [task-stats/aggregation-model@20261009-1800](../../agentlens/docs/adr/task-stats/aggregation-model.md#task-stats-aggregation-model20261009-1800)
- [diagnoser-rule/test-execution@20261009-1515](../../agentlens/docs/adr/diagnoser-rule/test-execution.md#diagnoser-rule-test-execution20261009-1515)
