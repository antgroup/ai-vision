---
object_key: task
topic: live-progress
title: Task Live Progress
---

# Task Live Progress

## task-live-progress@20261231-1000

**Bounded, attempt-fenced live progress that never feeds scoring**

```yaml
record_id: task/live-progress@20261231-1000
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-12-31T10:00+08:00
decided_at: 2026-12-31T10:00+08:00
implemented_at: 2026-12-31T10:00+08:00
supersedes: []
related_records: []
affected_objects: [task-runner, task-stats]
canonical_doc: docs/architecture.md
```

### Background

Long evaluations publish TaskStats only at the terminal fence. While a Task runs, users cannot tell whether it is advancing, or whether a delay comes from Trace retrieval or from one LLM judge. Task GET previously documented that it shows no progress.

### Decision

- Add the nullable JSON column `agentlens_task.live_progress` (additive migration 015, ORM, DDL). It holds one schema-v1 snapshot per Task: sample counts (Trace targets) and check counts (Trace × Diagnoser), 30 s throughput, a wall-time partition into nine stages, cumulative evaluator work with separate pool queue wait, per-evaluator timings, and a deterministic bottleneck verdict.
- Each attempt has one writer thread that opens a fresh short session for each write. It writes at most once per `TASK_PROGRESS_FLUSH_INTERVAL_SEC` and sends a heartbeat every `TASK_PROGRESS_HEARTBEAT_SEC`. The UPDATE is fenced on `uuid + worker + attempt + status=running` and keeps `gmt_modified` unchanged. A fence rejection stops writing for that attempt. Write errors are logged and retried, and never affect evaluation.
- `cas_start_running` clears the column. The terminal CAS writes an `is_final=true` snapshot in the same UPDATE as status and Stats. Rescue, defer and orphan reset leave the column untouched.
- Task GET exposes the snapshot, plus `age_ms`, `is_stale` and `server_time`, only for `running`, `succeeded` or `failed` Tasks whose snapshot attempt matches the Task attempt. A snapshot that fails validation is reported as `unavailable`. Task List never returns it.
- The snapshot carries no good/bad, score, verdict, Trace ID, span or prompt content. It holds at most 64 evaluators and at most 32 KiB.

### Unchanged

TaskStats, the SigNoz `task_stats` snapshot, `EXECUTOR_REVISION`, statistics services and DiagnosisRecords are unchanged. Scoring reads only terminal Stats. Rescue and the dispatch-timeout rules are unchanged. The Django proxy passes the new fields through without code changes.

### Impact and risks

A running Task issues at most one extra row UPDATE per second. Only the writer thread waits on row locks. The judge request ledger already rewrites the same row, so progress is not the only source of row churn. `age_ms` compares the worker clock with the API clock and relies on the same NTP assumption as worker liveness; negative skew is clamped to 0. A Task that rescue fails at the attempt limit keeps its last non-final snapshot, which the UI shows as interrupted. Rollback drops the nullable column; older code ignores it.

### Validation

Offline Runner tests feed identical inputs to a slow-retrieval run and a slow-judge run. They name `trace_hydration` and the slow evaluator respectively, with identical Stats. Other offline tests cover the sample and check breakdown, the wall-time partition against cumulative work and queue wait, throughput decay, heartbeat, the write-rate bound, fence stop and fail-open behaviour. API tests cover visibility, staleness and validation. DB tests cover the write fence, `gmt_modified` and the start clear; they need a disposable seekdb/OceanBase.

### Implementation notes

The canonical behaviour is described in `docs/architecture.md`, `docs/api.md` (Task section) and `docs/scheduling.md`. Migration number 015 must be renumbered if another additive migration merges first.
