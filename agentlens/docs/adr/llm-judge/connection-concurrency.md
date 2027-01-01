---
object_key: llm-judge
topic: connection-concurrency
title: LLM Judge connection concurrency
---

# LLM Judge connection concurrency

## llm-judge-connection-concurrency@20261231-1843

**Coordinate Judge concurrency and rate-limit cooldown per model connection inside one Worker**

```yaml
record_id: llm-judge/connection-concurrency@20261231-1843
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:43+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - llm-judge/request-attempt-hooks@20261021-0500
  - task/judge-request-budget@20261028-1611
  - task-runner/execution-pipeline@20261009-1800
affected_objects:
  - task-runner
  - executor
canonical_doc: docs/configuration.md
```

### Background

Evaluations that share a model connection retried HTTP 429 independently with a fixed backoff and
ignored `Retry-After`, prolonging throttling. Diagnosis threads came from one process-wide pool of 8,
so calls waiting on a throttled connection could starve healthy connections in other Tasks (#671).

### Decision

- Each Worker shares a FIFO queue and limit across Tasks and Trials using the same ModelConnection
  UUID, normalized endpoint and model. Without a UUID the key uses endpoint and model alone.
  Credential rotation preserves the bucket. Changing the endpoint or model creates a new one.
- The Worker pauses dispatch as soon as it receives HTTP 429 headers, even if reading the body
  times out. It uses `Retry-After` (seconds or HTTP-date, capped by `LLM_JUDGE_RETRY_AFTER_MAX_SEC`,
  default 60 seconds). Missing or invalid values trigger exponential backoff from one second.
  Concurrent 429s from the same generation can extend the pause but advance backoff only once.
- After cooldown and completion of outstanding attempts, one probe may run. The limit grows from
  1 by one slot per `LLM_JUDGE_RAMP_UP_SUCCESSES` consecutive HTTP 2xx responses (default 2),
  including the probe, up to `LLM_JUDGE_CONNECTION_MAX_CONCURRENCY` (default 8). Parsing and
  retry decisions remain separate. Another 429 restarts cooldown.
- `LLM_JUDGE_QUEUE_MAX_SIZE` defaults to 64 waiters per connection. Zero disables waiting.
  Each call shares the smaller of `LLM_JUDGE_QUEUE_MAX_WAIT_SEC` (default 30) and its request
  timeout across retries. Only time spent queued counts. Queue overflow, timeout or a cooldown
  beyond the remaining budget returns `JudgeUnavailable` with earlier observations. Closing a
  client or cancelling a Runner coroutine wakes its waiters. The Runner drains in-flight work
  before returning control to the caller that owns the database session.
- Acquire before claiming a ticket and release before recording the outcome. Recheck admission
  after accounting, immediately before sending. If a cooldown starts during accounting, retain
  the durable reservation, record a request error and stop without sending. Waiting consumes no
  ticket. Accounting errors never trigger a resend.
- Each admitted Runner has its own thread and up to eight diagnosis threads. On one trace the next
  free thread goes to the connection with the fewest active evaluations. Results retain their order.
  LLM Trials release the database read transaction before waiting for admission.

### Unchanged

The per-trace barrier of `task-runner/execution-pipeline@20261009-1800`, retry counts, the three-attempt
bound, the request budget and ledger, and one claimed ticket per real HTTP attempt are unchanged.
Connectivity probes and model validation use their own injected Judge and bypass the coordinator.
Without a registered coordinator, `LLMJudge` behaves as before.

### Impact and risks

- The next trace still waits for all diagnoses of the current trace. If eight distinct connections
  block all threads, further connections in that evaluation must wait for one to return.
- Callers whose remaining wait budget is shorter than a long cooldown now fail immediately instead of
  retrying after 1 s and 2 s.
- At the default concurrency, a Worker can use ten Runner threads and 80 diagnosis threads.
- Two ModelConnection UUIDs that share one upstream quota get separate buckets. This is a known limitation.

### Alternatives

A shared DB or Redis cooldown across Workers was deferred because the issue marks it optional and it
adds polling and lock contention. Per-connection overrides of the limits need schema and API changes.

### Validation

Offline tests cover the state machine on a fake clock, `Retry-After` parsing, queue bounds, abandoned
waits, budget and accounting ordering through `LLMJudge`, and a two-mock timeline where B completes
four calls during each of A's two cooldowns. When loopback binding is denied the same handlers run
in process through HTTPX MockTransport.

### Implementation notes

`Runtime` registers the coordinator at startup and closes it after the Worker drains accepted tasks.
`LlmMetricExecutor` passes it to the Judge it builds. At 1,024 connections the registry reclaims
only idle buckets at full capacity. It can exceed this threshold to preserve cooldown, probing
and ramp-up state.
