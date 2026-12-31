---
object_key: task
topic: live-progress
title: Task Live Progress
---

# Task Live Progress

## task-live-progress@20261231-1806

**Publish bounded execution progress for the owning Task attempt**

```yaml
record_id: task/live-progress@20261231-1806
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-31T18:06+08:00
decided_at: 2026-12-31T18:06+08:00
implemented_at: 2026-12-31T18:06+08:00
supersedes: []
related_records:
  - task/attempt-ownership@20261009-1945
  - task-runner/execution-pipeline@20261009-1800
affected_objects:
  - task-runner
  - http-api
canonical_doc: docs/scheduling.md
```

### Background

TaskStats are published at completion. Long-running executions need to expose advancement
and identify whether source reads or a particular evaluator are consuming time.

### Decision

- Keep one bounded snapshot on the Task row. Reset it in the start CAS and capture the new
  attempt before that transaction releases the row. Publish with the existing worker, attempt,
  and RUNNING ownership fence. Keep progress writes independent of task-list ordering.
- Expose an optional structured snapshot for the current running attempt through Task GET/List.
  Distinguish samples from checks, source I/O from evaluator calls, and evaluator work from
  elapsed time. Retain bounded summaries and a rolling throughput window. Use polling for reads.
- Space ordinary writes by a configurable minimum interval and flush stage transitions and
  finalizing. Treat telemetry storage errors as recoverable independent of task execution.

### Unchanged

The existing terminal CAS, TaskStats, diagnosis records, scoring, and recovery decisions remain
authoritative for their respective results. Progress has no effect on those decisions.

### Impact and risks

Migration adds a nullable column without backfilling older tasks. Apply the migration before
running new code. Old clients can ignore progress and the frontend can display tasks that have
no snapshot. Running worker telemetry can temporarily lag through database or source outages.

### Validation

Run identical synthetic Trace inputs with injected source and evaluator delays. Check fencing
with a reused worker UUID, write throttling, parallel timings, terminal statistics, and
polling and stale snapshot handling in the UI.

### Implementation notes

Apply migration 015 and use the snapshot fields documented in
[Live Task progress](../../api.md#live-task-progress).
