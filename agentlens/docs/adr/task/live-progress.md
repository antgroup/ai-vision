---
object_key: task
topic: live-progress
title: Task Live Progress
---

# Task Live Progress

## task-live-progress@20261231-2100

**Publish bounded progress of the running attempt in its own Task column**

```yaml
record_id: task/live-progress@20261231-2100
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T21:00+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - task/attempt-ownership@20261009-1945
  - task-stats/persistence@20260823-0234
affected_objects:
  - task-runner
  - http-api
canonical_doc: docs/scheduling.md
```

### Background

TaskStats is written once, at the terminal state. While a long evaluation runs, users cannot tell
whether it advances, or whether it waits for Trace retrieval or for one LLM judge. DiagnosisRecord
cannot answer this either: it omits skipped and filtered checks and is written asynchronously.

### Decision

- The Runner keeps counters and monotonic timers in memory. A separate thread writes the latest
  snapshot immediately and then at most every two seconds, including while a read or model call is
  blocked. There is one row per Task and no history.
- The snapshot goes to a nullable `agentlens_task.live_progress` column. The write is fenced by
  worker, attempt and RUNNING, runs as one autocommitted statement on its own session, and keeps
  `gmt_modified`, which orders the execution history. Reads return the snapshot only if its attempt
  is the attempt that is running now.
- One write at a time per process may hold a database connection. A failed write is retried with
  backoff up to 30 seconds. No outcome of a write is visible to the evaluation.
- A *sample* is one selected Trace. A *check* is one (Trace, Diagnoser) pair, whether it was
  evaluated, skipped or failed. Stage timings are elapsed time and do not overlap. Evaluator
  timings are the time spent in executor calls; they overlap, so their sum is reported separately.
- The slowest stage is derived from the last 30 seconds and is reported only if it took at least
  half of that window. A single evaluator is named only if it clearly exceeds the next one.
- Existing Task GET and List responses carry the optional `progress` field, so Task and Space
  authorization applies without a new route. The response includes the snapshot age measured by the
  service, so that readers do not compare clocks.

### Unchanged

TaskStats, its aggregation, scores and terminal CAS do not read this data. Attempts restart from the
beginning after a rescue; progress is not a checkpoint. The Runner still does not query ownership or
stop when it loses the Task; only its publisher stops.

### Impact and risks

Each running Task adds one thread and at most one small UPDATE every two seconds. The snapshot lists
at most 20 evaluators. An age is only as accurate as the clocks of the AgentLens instances, which
heartbeats and leases already rely on. A worker that hangs in a database call without a socket
timeout stops the progress of its other Tasks, which readers then see as stale.

The column is additive. Workers of an earlier version leave it empty, and an upgraded reader shows
no progress for them.

### Alternatives

Storing the snapshot in `stats` avoids a migration, but readers of an earlier version would treat it
as final statistics. A separate table avoids touching the Task row, but needs its own deletion and
retention rules. A push channel needs sticky routing across instances and still requires a stored
snapshot for reconnection.

### Validation

Unit tests hold one Trace read and one model call on the same 100 Traces and check the reported
stage, evaluator, counts and final statistics. They also cover write frequency, takeover by a second
worker, unreadable snapshots, and progress storage that fails or hangs.

### Implementation notes

The accompanying change implements this proposal for review.
