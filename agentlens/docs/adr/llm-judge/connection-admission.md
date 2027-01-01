---
object_key: llm-judge
topic: connection-admission
title: Worker-local Judge connection admission
---

# Worker-local Judge connection admission

## llm-judge-connection-admission@20261231-1800

**Coordinate evaluation attempts by ModelConnection UUID**

```yaml
record_id: llm-judge/connection-admission@20261231-1800
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:00+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - llm-judge/request-attempt-hooks@20261021-0500
  - task/judge-request-budget@20261028-1611
affected_objects: []
canonical_doc: docs/scheduling.md
```

### Background

Executors live for one Task. Separate clients can retry the same throttled connection independently.
If all eight diagnosis threads wait for that connection, another model cannot make progress.

### Decision

Share admission by the resolved ModelConnection UUID within a Worker process. Bound the number of
callers including retry backoff below the diagnosis pool size. Give each HTTP attempt a bounded
FIFO wait before claiming a ticket. Release the attempt slot on every exit before retry backoff.
Keep locks off the ledger and network paths.

As soon as HTTP 429 headers arrive, extend the connection's monotonic cooldown using `Retry-After`,
including on the final attempt or a body read timeout. Resume with a single request.
Increase concurrency by one after a window of successful
requests, up to the normal limit. Disregard successes admitted before the latest throttle.
Keep the cooldown across Task and client lifetimes. Closing a client abandons its own waits.

### Unchanged

Task dispatch, ownership, material checks, HTTP timeouts and retry eligibility stay with their
existing owners. Each bounded POST still requires a committed claim and dispatch intent. Accounting
failures stop the call. Connectivity probes and explicit diagnostic validation have separate policies.

### Impact and risks

Overload or a wait deadline can fail an evaluation before HTTP. Different Workers and distinct
connection UUIDs have independent limits, even if they use one upstream account. Restarting a Worker
loses cooldown history. Rolling back the Worker restores independent retries without a data migration.

### Alternatives

A semaphore per client misses other Tasks. A single shared semaphore lets a throttled connection
block unrelated evaluations. A distributed limiter would add coordination outside this Worker.

### Validation

Exercise two loopback providers through the shared diagnosis pool. Check dispatch and completion
times during repeated 429s, recovery width, cancellation, expiry, queue saturation, transport failures,
and exact claim and POST counts when ledger writes fail.

### Implementation notes

The candidate for [#671](https://github.com/antgroup/ai-vision/issues/671) is submitted for review.
The proposal status tracks the upstream decision.
