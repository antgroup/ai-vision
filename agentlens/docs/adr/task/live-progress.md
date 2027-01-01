---
object_key: task
topic: live-progress
title: Live Task evaluation progress
---

# Live Task evaluation progress

## task-live-progress@20261231-1841

**Publish a bounded operational snapshot for the current attempt**

```yaml
record_id: task/live-progress@20261231-1841
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:41+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - task-stats/persistence@20260823-0234
  - task/attempt-ownership@20261009-1945
affected_objects:
  - task-runner
  - http-api
canonical_doc: docs/scheduling.md
```

### Background

A running evaluation can spend minutes reading Traces or waiting for one judge. Saved
records omit skipped and filtered outcomes. Counting them cannot show sample progress.
An in-process counter also disappears when the reader connects to another API instance.

### Decision

Publish an attempt-local snapshot at most once every two seconds, including during
blocked reads and judge calls. Keep the latest value on the existing Task row. A short
transaction checks the source writer lease if present, locks the running Task for the
same Worker and attempt, and accepts only increasing sequences. Keep the history sort
time unchanged. The publisher has a separate session and can fail independently.

While running, the nullable JSON column for terminal statistics can hold a tagged
`_live_progress_v1` envelope with the Worker and snapshot. The Task adapter always
hides that envelope from `stats`, including on malformed or stale reads. Only the current
owner's validated snapshot can appear as `progress`. A new attempt, deferral, rescue,
retirement or terminal transition clears or replaces it. There is no progress history.

Use the existing Task detail and list routes. Django checks the parent Job and Space
and applies quick-run access rules. The UI discards older attempts and sequences,
retains the last authorized observation during transient errors and marks overdue data.
Access denial clears the view. The terminal view uses final Task statistics.

### Unchanged

The envelope contains no prompts, raw Traces, outputs or quality counters.
The statistics validator rejects it. Trace run history reads successful Task statistics
only. Aggregation consumes terminal telemetry. Recovery never uses progress to skip
samples. Existing scoring, attempt ownership and result publication rules stay in force.

### Impact and risks

Each active evaluation adds a publisher thread and at most one short database write
per interval. Bound the response to twelve active or slow evaluators, while summing
all evaluator work. Database contention can delay observations. No DDL or new network
route is required. Upgrade all Task readers before enabling updated Workers. Older
readers may expose the envelope as statistics. Drain active attempts before rollback.
Older Workers simply leave progress unavailable.

### Validation

Hold Trace retrieval and one of three judges separately on the same 100 inputs.
Compare the live counts and timings, then verify identical terminal results. Exercise
recovery, lease revocation, write faults, parallel clocks, stale reads, permissions,
rate limits and transient authentication failures.

### Implementation notes

This proposal accompanies the candidate implementation for review. Its status tracks
adoption into the project.
