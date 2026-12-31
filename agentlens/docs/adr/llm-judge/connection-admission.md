---
object_key: llm-judge
topic: connection-admission
title: Worker-local admission for LLM Judge requests
---

# Worker-local admission for LLM Judge requests

## llm-judge-connection-admission@20261231-1757

**Coordinate attempts by saved model connection within a process**

```yaml
record_id: llm-judge/connection-admission@20261231-1757
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T17:57+08:00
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

Independent executors can retry the same throttled connection together. Blocking every thread
in the shared diagnosis pool also delays unrelated connections.

### Decision

Share a FIFO admission gate by saved connection UUID. Bound both the number of participating
calls, including those in backoff, and the wait for each attempt. Admit before claiming a
ticket. Keep all locks out of accounting, HTTP and retry sleeps. Reject overload through the
existing unavailable path. Release slots on every exit and remove interrupted or closed waiters.

A 429 pauses further admissions for the provider's Retry-After interval, with a one-second
fallback. Keep the longest outstanding deadline. Requests already admitted may finish.
Resume with one slot, then add one per successful window up to the normal limit. A response
to a request admitted before the latest throttle cannot restore capacity.

### Unchanged

The existing attempt hooks, budget, transport timeouts, retry rules and connectivity checks
retain their contracts. The gate stores no credential, endpoint, prompt or response body.
No cross-worker state or new persistence is required.

### Impact and risks

Heavy demand may fail locally before any HTTP request. A single connection cannot occupy all
eight diagnosis threads while waiting. Multiple overloaded connections can still contend for
those threads. Restarting or rolling back clears local cooldowns without changing the ledger.

### Alternatives

A process-wide semaphore couples healthy connections to a throttled one. Limiting only
in-flight requests leaves the pool vulnerable to unbounded waiters and sleeping retries.

### Validation

Use two local mock transports, distinct clients on one connection, a saturated queue, and
interrupted waiters. Check cooldowns, recovery windows, budget ordering and audit failures.

### Implementation notes

This proposal accompanies the candidate implementation for maintainer review. The status
tracks adoption into the project.
