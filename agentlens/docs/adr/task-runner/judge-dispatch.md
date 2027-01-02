---
object_key: task-runner
topic: judge-dispatch
title: Worker Judge dispatch
---

# Worker Judge dispatch

## task-runner-judge-dispatch@20270101-0611

**Bound scheduled Judge work by saved connection**

```yaml
record_id: task-runner/judge-dispatch@20270101-0611
decision_status: proposed
implementation_status: not_started
proposed_at: 2027-01-01T06:11+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - llm-judge/connection-admission@20270101-0611
  - task-runner/execution-pipeline@20261009-1800
affected_objects:
  - llm-judge
canonical_doc: docs/scheduling.md
```

### Background

Waiting in the shared diagnosis pool can occupy every thread needed by Rules or another
connection. The Runner owns the verified identities and the lifetime of scheduled work.

### Decision

- Within a Worker process, use the Space and saved model connection UUID as the admission
  key. Different credentials, URLs and model names are never keys. Share a gate across
  Runners and diagnosers for that identity. Keep the gate through consecutive tasks.
- Execute saved LLM checks in a bounded pool separate from Rules. At most 16 checks per
  connection may occupy its 64 threads, including queueing, generation and retry delays.
  Bound retained idle gate state and reject overflow immediately without a request ticket.
- Scope the connection and cancellation signal to the executing check. Abandon waits when
  the owning Runner is cancelled. Allow in-flight calls to finish accounting before closing
  the executor and its session. Release scheduled capacity even if a future is cancelled.

### Unchanged

Task dispatch slots, result ordering, execution snapshots, attempt fencing, completion
rules, scoring and Rule circuit breakers remain unchanged.

### Impact and risks

Saturating all Worker Judge slots can reject additional work. Workers coordinate locally.
An already started network operation still uses the configured transport timeout.

### Alternatives

An unbounded pool per connection creates idle threads as the number of connections grows.
A semaphore inside the existing diagnosis pool allows a single connection to starve Rules.

### Validation

Fill one connection's slots. Send a check to another connection and exercise a Rule while
the first remains paused. Test cancelled futures, Runner shutdown and successful reuse.

### Implementation notes

This proposal accompanies the local implementation draft and awaits maintainer review.
