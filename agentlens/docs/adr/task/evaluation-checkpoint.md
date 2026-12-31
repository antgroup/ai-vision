---
object_key: task
topic: evaluation-checkpoint
title: Deterministic Rule evaluation checkpoints
---

# Deterministic Rule evaluation checkpoints

## task-evaluation-checkpoint@20261231-1826

**Retain one attempt-fenced prefix of a fixed Rule evaluation**

```yaml
record_id: task/evaluation-checkpoint@20261231-1826
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:26+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - task/lifecycle@20261231-2225
  - task/attempt-ownership@20261231-2225
  - task/execution-snapshot@20261103-1505
  - task/retention@20260823-0234
  - scheduler/task-recovery@20261231-2225
  - task-runner/execution-pipeline@20261231-2225
  - task-runner/execution-result@20261231-2225
  - task-stats/persistence@20261231-2225
  - trace-retrieval/candidate-hydration@20261231-2225
  - diagnosis-record/persistence-policy@20260823-0234
affected_objects:
  - scheduler
  - task-runner
  - task-stats
  - trace-retrieval
  - diagnosis-record
canonical_doc: docs/scheduling.md#deterministic-rule-checkpoints
```

### Background

Rescue starts another attempt of the same Task. Repeating a long Rule evaluation wastes work.
Record counts cannot locate a completed prefix because one target can produce zero, one or
several saved records. [Issue #672](https://github.com/antgroup/ai-vision/issues/672) requests
recovery at ten-sample boundaries. The [review of explicit Trace history](https://github.com/antgroup/ai-vision/pull/698#pullrequestreview-6573025390)
describes why replaying that selection in full preserves record links.

### Decision

- Give a Task one private recovery checkpoint. Require a frozen window execution, at least
  ten selected targets, distinct bindings to deterministic code-owned Rules and a record
  store that can confirm writes. This includes managed Rule copies and Rule-mode Specialists.
  Legacy Tasks, dry runs, Python Rules, unknown extensions and mixed or LLM runs replay in full.
- Explicit selections of 1–10 Traces always replay in full, even at exactly ten.
  [Trace history](../../api.md#resolve-a-page-of-explicit-trace-history) matches record
  evidence to the successful Task attempt. Reusing an earlier attempt's records could
  leave checks with an unknown outcome and no record link.
- Bind the checkpoint to the Task, Job, schedule, frozen snapshot, organization, ordered
  targets, lightweight rows, Selector facts and native source identities. Verify all
  required spans, including the suffix, before restoring counters. Reject a mismatched,
  corrupt or ineligible checkpoint before evaluating the suffix. Require a supported
  format, a valid checksum and a checkpoint written by an earlier attempt.
- Advance by ten completed targets, including skips and failures. Hold selected records for a
  batch in memory and verify all emitted UUIDs in the telemetry store for the current tenant,
  Space, Job, Task and attempt before committing the prefix. Include the cumulative
  saved count, record-version digest, metric and source counters, skip facts, lightweight-only
  positions and bounded example positions. Verify retained record versions on reuse. Rebuild
  definitions from the frozen snapshot. Keep Trace bodies, Record bodies and credentials out.
- The running Task row grants write authority. Check the worker, attempt, status, frozen
  configuration and predecessor under the existing source-writer fence. Release database locks
  during export. A replacement acquires its own attempt and can reuse an earlier committed prefix.
- Keep the checkpoint across rescue and restart within the attempt budget, with no separate
  wall-clock expiry. Clear it on success, failure, cancellation, attempt exhaustion or
  source withdrawal. Deleting the Task also removes its checkpoint. Reject reuse when
  committed record versions have expired or changed.

### Unchanged

Dispatch, attempt limits, cancellation, terminal statistics ownership, API responses,
Job record selection and telemetry retention keep their existing contracts. Judge
requests use their own ledger.

### Impact and risks

This proposes a narrow exception to full replay and memory-only accumulation. Reading the
source again detects drift and costs I/O. A crash between export and commit may still leave
physical versions. Record identity and the existing attempt ordering resolve them on read.
Install the additive column before upgrading workers. Drain active evaluations before rollback.

### Alternatives

Reconstructing progress from sparse records loses skips and filtered results. Storing full
Trace or Record payloads in the control database would duplicate sensitive telemetry and
require a second retention policy.

### Validation

Interrupt after target 67 of 100. Restart at 61 and compare records and statistics against
an uninterrupted execution. Exercise empty batches, changed inputs and snapshots, stale
writers, partial or failed export, explicit history links, terminal cleanup, exhausted
attempts and an upgrade with existing Tasks.

### Implementation notes

The current decisions stay in force pending maintainer review. The coordinated proposals
cover the following contracts.

- [Task lifecycle](lifecycle.md#task-lifecycle20261231-2225),
  [attempt ownership](attempt-ownership.md#task-attempt-ownership20261231-2225) and
  [scheduler recovery](../scheduler/task-recovery.md#scheduler-task-recovery20261231-2225)
  govern which attempt can retain, reuse and clear a prefix.
- [Candidate hydration](../trace-retrieval/candidate-hydration.md#trace-retrieval-candidate-hydration20261231-2225)
  and the [execution pipeline](../task-runner/execution-pipeline.md#task-runner-execution-pipeline20261231-2225)
  govern input verification and which targets run.
- [Execution results](../task-runner/execution-result.md#task-runner-execution-result20261231-2225)
  and [TaskStats persistence](../task-stats/persistence.md#task-stats-persistence20261231-2225)
  govern batch confirmation and terminal publication.
