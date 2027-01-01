---
object_key: task
topic: live-progress
title: Live Task progress
---

# Live Task progress

## task-live-progress@20261231-1820

**Observe one running attempt from any API instance**

```yaml
record_id: task/live-progress@20261231-1820
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:20+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - task/attempt-ownership@20261009-1945
  - task-stats/persistence@20260823-0234
  - task-runner/execution-pipeline@20261009-1800
  - task-runner/execution-result@20261231-2225
affected_objects:
  - task-runner
  - http-api
canonical_doc: docs/api.md
```

### Background

Execution details show the Task status throughout a long evaluation. Operators need to
distinguish delayed Trace reads from a slow judge, including while either call is blocked.
After rescue an old worker may still be running, and the next read may reach another API instance.

### Decision

Read the claimed Task within the transaction that increments its attempt. A worker ID
can be reused after rescue, so a separate read after commit could give an older process
the next attempt's identity. Match the observed attempt when rescuing a running Task.

Keep one nullable, replaceable progress snapshot on the Task. A periodic observer samples
the Runner at most once every two seconds, in an independent transaction fenced by Task
UUID, running status, worker, attempt and increasing sequence. Preserve the Task list sort
timestamp. A failed publication costs an update only. Drop the snapshot on ownership loss
or finalization and expose it only for the matching running attempt.

Count selected Traces and resolved Trace–diagnoser pairs separately. Include skips and
failures in resolved work. Use monotonic stage wall times and measure overlapping executor
calls inside the worker pool. Expose bounded aggregate counters, recent rates, timing and
diagnoser identities through the existing authorized Task read path. The observer needs
neither Trace IDs nor model inputs, outputs or verdicts.

### Unchanged

The Task state machine, non-preemptive execution, retry policy, request budget and
source authorization retain their existing contracts. Only the winner of the terminal
compare-and-set publishes TaskStats. Progress supplies no scoring or recovery input.

### Impact and risks

The extra write can contend with request accounting. Coalescing all activity into a
single short update bounds this cost independently of sample count. Apply the additive
migration before deploying the new service. Old workers produce no snapshots. Roll back
readers and writers before dropping the column. Historical results require no backfill.

### Alternatives

An in-process cache would need worker affinity or another RPC to serve other replicas.
Persisting partial TaskStats would give incomplete results the same shape as scored data.

### Validation

Compare the same samples with delayed Trace reads and delayed judges. Check parallel
timings, bounded writes, stale data, reconnect, rescue and identical terminal statistics.

### Implementation notes

Proposed for review with [issue #674](https://github.com/antgroup/ai-vision/issues/674).
The accompanying implementation uses the existing Task table and polling endpoint.
The [Runner result proposal](../task-runner/execution-result.md#task-runner-execution-result20261231-2225)
defines which observations may be shown before terminal publication.
