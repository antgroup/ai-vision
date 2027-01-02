---
object_key: task-runner
topic: evaluation-checkpoints
title: Deterministic rule evaluation checkpoints
---

# Deterministic rule evaluation checkpoints

## task-runner-evaluation-checkpoints@20261231-1804

**Recover the committed prefix of a fixed rule evaluation**

```yaml
record_id: task-runner/evaluation-checkpoints@20261231-1804
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:04+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - task-runner/execution-pipeline@20261009-1800
  - task/attempt-ownership@20261009-1945
  - diagnosis-record/persistence-policy@20260823-0234
affected_objects: []
canonical_doc: docs/scheduling.md
```

### Background

Worker loss currently repeats every sample. Sparse records cannot establish which samples
finished because skips, early results and successful checks may have no stored record.

### Decision

For frozen evaluations using only code-owned deterministic rules and a fixed target list,
checkpoint each ten completed samples. Bind progress to Task identity, scheduled time,
execution snapshot and all ordered inputs, including the unprocessed suffix. Revalidate the
source on takeover and fail closed on mismatches.

Flush emitted records and confirm every expected UUID in the telemetry store under the
current Task and attempt before advancing the checkpoint or reporting success. Skip
delivery checks for batches that emitted nothing. Use the Task's existing ownership
fence and a comparison with the previous checkpoint inside a short row-locked transaction.
Only a later attempt can restore the prefix. Retain progress during rescue and clear it at
terminal transition, source retirement or deletion of the Task.

### Unchanged

The terminal statistics fence, attempt limits, sparse record policy, logical record UUIDs,
review history and source retention remain in force. No model calls or arbitrary Python
programs use this path.

### Impact and risks

A preflight read trades additional source I/O for full input verification. Recovery can replay
a partial batch. The telemetry sink and the Task row do not share a distributed transaction.
Install the additive schema change before upgrading workers. Drain affected tasks before
downgrading or mixing worker versions.

### Validation

Compare an uninterrupted run with a worker loss after input 67 of 100. Verify sparse, empty
and complete record sets, totals, stale ownership, changed inputs and failed writes.
Include a failed export followed by a successful queue flush and loss before readback.

### Implementation notes

This proposal accompanies the candidate implementation for review. Its status tracks
adoption into the project.
