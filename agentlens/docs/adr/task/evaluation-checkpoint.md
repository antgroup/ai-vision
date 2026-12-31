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
  - task/lifecycle@20260823-0234
  - task/attempt-ownership@20261009-1945
  - task/execution-snapshot@20261103-1505
  - task/retention@20260823-0234
  - scheduler/task-recovery@20260823-0234
  - task-runner/execution-result@20260823-0234
  - task-stats/persistence@20260823-0234
  - diagnosis-record/persistence-policy@20260823-0234
affected_objects:
  - scheduler
  - task-runner
  - task-stats
  - diagnosis-record
canonical_doc: docs/scheduling.md
```

### Background

Rescue starts another attempt of the same Task. Repeating a long Rule evaluation wastes work.
Record counts cannot locate a completed prefix because one target can produce zero, one or
several saved records. [Issue #672](https://github.com/antgroup/ai-vision/issues/672) requests
recovery at ten-sample boundaries.

### Decision

- Give a Task one private recovery checkpoint. Allow reuse only for a frozen, deterministic
  Rule-only window execution with the same ordered selection, source identities and execution
  snapshot. Verify all selected input material, including the suffix, before restoring counters.
  Reject any mismatch. Explicit selections replay in full so Trace history can keep enforcing
  exact evidence ownership by the successful attempt.
- Advance by ten completed targets, including skips and failures. Hold selected records for a
  batch in memory and verify all emitted UUIDs in the telemetry store for the current tenant,
  Task and attempt before committing the prefix. Include the cumulative
  saved count, record-version digest, metric and source counters, skip facts and bounded
  example positions. Verify the retained record versions before reusing the prefix. Rebuild
  definitions from the frozen snapshot. Keep Trace bodies, Record bodies and credentials out.
- The running Task row grants write authority. Check the worker, attempt, status, frozen
  configuration and predecessor under the existing source-writer fence. Release database locks
  during export. A replacement acquires its own attempt and can reuse an earlier committed prefix.
- Keep the checkpoint across rescue and restart within the attempt budget. Expire it on terminal
  transition or source withdrawal. Deleting the Task also removes its checkpoint.

### Unchanged

Dispatch, attempt limits, cancellation, terminal statistics ownership, API responses,
Job record selection and telemetry retention keep their existing contracts. Legacy and
non-deterministic executions restart from the beginning. Judge requests use their own ledger.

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

The accompanying branch is a review candidate. The current decisions stay in force pending
maintainer review of the checkpoint exception.
