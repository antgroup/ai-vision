---
object_key: llm-judge
topic: connection-admission
title: LLM Judge Connection Admission
---

# LLM Judge Connection Admission

## llm-judge-connection-admission@20261231-2110

**Pace Judge attempts per model connection within one process**

```yaml
record_id: llm-judge/connection-admission@20261231-2110
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T21:10+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - llm-judge/request-attempt-hooks@20261021-0500
  - task/judge-request-budget@20261028-1611
affected_objects:
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

Each Judge call retries on its own, so calls sharing a throttled model connection keep
extending the throttle. All Tasks in a process also share one eight-thread diagnosis pool, where
those calls delay Rules and healthy connections.

### Decision

- Key a process-local FIFO gate by saved ModelConnection UUID. It admits up to eight attempts,
  the previous pool size, so an unthrottled connection keeps its throughput.
- Admit before `claim`. A call that is queued, refused, timed out or closed while queued reserves
  no request. A slot covers claim, dispatch intent and HTTP, and is released on every exit.
- A 429 starts the cooldown when its headers arrive. `Retry-After` accepts seconds or an HTTP date
  and is clamped to 1–300 seconds; missing or malformed values use one second. The longest
  deadline wins.
- After cooldown one attempt runs. Each window of successful responses at the current limit adds
  one slot. Responses to requests admitted before the latest 429 do not count.
- If a 429 arrives while another attempt is storing its claim, that attempt returns to the front
  of the queue with its ticket and is sent at most once after cooldown.
- One call may queue for 120 seconds in a Task or 10 seconds in a Trial, across all its attempts.
  A cooldown beyond that allowance refuses the call immediately as `JudgeUnavailable`.
- The Runner runs Judge evaluations on eight threads per connection. Rules and LLM definitions
  without a saved connection keep the shared pool. Work beyond the eight threads queues; it is
  not rejected at normal load.

### Unchanged

Retry counts and backoff, the 30/3 durable budget, observations, HTTP timeouts, connection
probes and model validation keep their contracts. A failed accounting write still ends the call
without another request. No configuration, schema or API changes.

### Impact and risks

Calls now wait through a short throttle instead of spending all attempts inside it, so a Task on
a throttled connection can run longer and keep its Worker slot. If the queue allowance ends after
an attempt was claimed but before it was sent, its reservation stays counted, as for a crash in
the same window. Processes do not share state, and a restart forgets a cooldown. Several busy
connections can now run more than eight Judge requests in total.

### Alternatives

- Reject calls beyond a small per-connection cap in the shared pool. A job with many LLM
  Diagnosers on one healthy connection would then fail evaluations that succeed today.
- One process-wide limit. It couples healthy connections to a throttled one.
- Coordinate Workers through the database. It adds writes to every attempt and is not required
  to isolate connections within a Worker.

### Validation

Two loopback HTTP mocks behind the Runner cover repeated 429, isolation and recovery. Judge-level
tests cover stalled bodies, timeouts, exceptions, abandoned waits, queue bounds, claim races and
accounting failures. They do not establish behavior against a real provider.

### Implementation notes

The gate is `infra/llm_judge/connection_gate.py`; the threads are `kernel/worker/judge_lanes.py`.
The status fields stay at their proposal values until maintainers accept this record.
