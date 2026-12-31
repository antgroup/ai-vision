---
object_key: task-runner
topic: evaluation-checkpoint
title: Task Runner Evaluation Checkpoint
---

# Task Runner Evaluation Checkpoint

## task-runner-evaluation-checkpoint@20261231-2100

**Commit deterministic progress every ten samples in the fenced Task row**

```yaml
record_id: task-runner/evaluation-checkpoint@20261231-2100
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T21:00+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - scheduler/task-recovery@20261231-2100
affected_objects:
  - task
  - diagnosis-record
  - task-stats
canonical_doc: docs/scheduling.md
```

### Background

Statistics exist only in Runner memory until the terminal CAS, and records are saved sparsely. A record
count therefore cannot tell a replacement Worker which inputs are complete.

### Decision

- Eligible Tasks have a frozen execution snapshot, no bounded execution policy, and only Rule
  Diagnosers that run inside the Worker. Any LLM Diagnoser or remote sandbox keeps the full-run path.
- Progress is counted in completed inputs and committed at every multiple of ten, independent of saved
  records. The checkpoint contains the accumulator state needed to continue: counters, bounded examples,
  observed IDs, and circuit-breaker counts.
- Progress is stored in one nullable JSON column of the Task row. The writing statement matches UUID,
  Worker, attempt, and RUNNING, which makes ownership and progress one atomic decision. A Worker that
  fails this fence stops.
- A commit requires every record the attempt wrote since the previous commit to be readable from the
  telemetry store. Unconfirmed progress is not committed. Checkpoint failures never fail the Task.
- The Task UUID, snapshot digest, and ordered-input digest must match on resume. Otherwise the checkpoint is
  deleted and the evaluation starts from the first input.
- The statement that ends a Task clears its checkpoint. Source-data deletion clears it too.

### Unchanged

Record UUIDs, record selection, attempt limits, Task and telemetry retention, terminal statistics
publication, and model request accounting. This does not provide exactly-once external calls.

### Impact and risks

Each batch that saved records adds a telemetry flush and readback. The wait is bounded, and three
consecutive unconfirmed commits disable checkpoints for the attempt. Records in a reused prefix carry an
earlier attempt than the final Task, so any future reader that requires the final attempt must account
for resumed Tasks. Explicit selections already have such a reader and at most ten inputs, and are excluded.

### Alternatives

- A separate checkpoint table needs its own ownership columns, row lock, and cleanup job. It would keep
  the Task row smaller, but the column is small and loaded only on resume.
- Failing the Task on a mismatch would turn a late-arriving Trace, which a restart handles today, into a
  permanent failure.
- Trusting a successful flush can commit progress whose records were never exported.

### Validation

A Worker process killed after sample 67 of 100, sparse and empty batches, rejected bindings, stale
Workers, lost exports, unavailable telemetry and storage, terminal expiry, and LLM Tasks.

### Implementation notes

The accompanying implementation awaits maintainer review of this record. Status changes follow that
decision.
