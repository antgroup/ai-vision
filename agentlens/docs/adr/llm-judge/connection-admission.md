---
object_key: llm-judge
topic: connection-admission
title: Judge connection admission
---

# Judge connection admission

## llm-judge-connection-admission@20270101-0611

**Admit each attempt before reserving a request**

```yaml
record_id: llm-judge/connection-admission@20270101-0611
decision_status: proposed
implementation_status: not_started
proposed_at: 2027-01-01T06:11+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - llm-judge/request-attempt-hooks@20261021-0500
  - task-runner/judge-dispatch@20270101-0611
affected_objects:
  - task-runner
canonical_doc: docs/scheduling.md
```

### Background

A 429 applies to the connection shared by multiple Judges. Independent retry delays let new
calls arrive before the provider is ready. A queued request must not reserve a Task ticket.

### Decision

- Admit each Worker Judge HTTP attempt separately, including retries and attribution. Use
  FIFO order, a monotonic wait deadline, and a cancellation signal. Drop expired or abandoned
  waiters. Queueing occurs before claim and dispatch. Keep ledger sessions out of the wait.
- Allow four concurrent attempts per connection initially. On the first sight of HTTP 429
  headers, close admission until Retry-After (seconds or HTTP date). Use a one-second fallback
  for a malformed or absent value. Overlapping limits can extend but never shorten a pause.
  HTTP already in flight may finish. A blocked response body must not delay this signal.
- Restart at one concurrent attempt. After a successful window of the current size, add one
  slot up to four. Successes admitted before a new 429 cannot reopen capacity.
- Release capacity on all exits. Preserve ordinary attempt limits, dispatch accounting,
  observations and backoff. A failure to persist a claim, dispatch or observation ends the
  call without any extra HTTP attempt. Never expose credentials or provider response bodies.

### Unchanged

Connection identity and scheduling belong to the Runner. No Task schema, ledger format,
sampling option, Trial, connection probe or validation policy changes.

### Impact and risks

A long pause can outlast the local queue deadline and fail a check without sending it.
Independent Workers may observe different limits. This is local overload control.

### Alternatives

A single shared semaphore would allow a busy connection to delay unrelated providers.
Sleeping inside the retry loop alone cannot prevent new calls from other Judges.

### Validation

Use two loopback providers and capture request times. Exercise both Retry-After formats,
blocked response bodies, stale completions, bounded waits, exceptions and ledger faults.

### Implementation notes

This proposal accompanies the local implementation draft and awaits maintainer review.
