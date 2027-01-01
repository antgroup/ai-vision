---
object_key: task
topic: lifecycle
title: Task 生命周期
---

# Task 生命周期

## task-lifecycle@20260823-0234

**Task 使用明确状态机和非抢占式执行**

```yaml
record_id: task/lifecycle@20260823-0234
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - scheduler
  - task-runner
  - http-api
canonical_doc: docs/scheduling.md
```

### 背景

Task 在 Master 与 Worker 间异步流转，需要状态 CAS 防止重复派发和非法终态覆盖。

### 决策

- Task 状态按 PENDING、DISPATCHED、RUNNING 和 SUCCEEDED/FAILED/CANCELED 终态流转。
- 关键迁移使用期望状态 CAS；`DISPATCHED -> RUNNING` 时增加 attempt。
- PENDING 或 DISPATCHED 可取消，RUNNING 不接受取消且 Runner 不轮询控制状态。
- FAILED 不自动重试；再次执行由手动触发创建新 Task。

### 保持不变

Task 不保存 Job 配置快照，不支持断点续跑；Runner 启动时读取到的配置用于该 attempt。

### 影响与风险

RUNNING 非抢占保证执行路径简单，但 Rescue 后旧 attempt 可能继续自然运行。

### 验证

由 Task 路由、Store CAS、Runner 终态和并发状态测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/scheduling.md` 核对为已实施行为。

## task-lifecycle@20261231-1838

**Cancel running Tasks cooperatively through an explicit CANCELING state**

```yaml
record_id: task/lifecycle@20261231-1838
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:38+08:00
decided_at: null
implemented_at: null
supersedes:
  - task/lifecycle@20260823-0234
related_records:
  - scheduler/task-recovery@20261231-1838
affected_objects:
  - scheduler
  - task-runner
  - task-stats
  - llm-judge
  - http-api
canonical_doc: docs/scheduling.md
```

### Background

Users can cancel PENDING and DISPATCHED Tasks, but a RUNNING Task with a wrong scope or model keeps
calling the model until it ends. Cancellation needs a visible difference between "request accepted"
and "stopped", and must not race normal completion or Worker loss into two terminal states.

### Decision

- Task states are PENDING, DISPATCHED, RUNNING, CANCELING and the terminal SUCCEEDED, FAILED and
  CANCELED. Key transitions use expected-state CAS; `DISPATCHED -> RUNNING` increments attempt.
- `POST /api/v1/task/{uuid}/cancel` decides under a row lock: PENDING/DISPATCHED become CANCELED
  (HTTP 200); RUNNING becomes CANCELING with `cancel_requested_at`, keeping worker and attempt
  (HTTP 202). Repeated requests on CANCELING/CANCELED write nothing and return the current state;
  SUCCEEDED/FAILED return 409. The response `status` is authoritative.
- The database is the only cancellation channel. The owning Runner polls through fresh short
  sessions, throttled by `CANCEL_POLL_INTERVAL_SEC`, at least once per sample, before every model
  attempt and during retry backoff. On its own CANCELING row it records `cancel_acknowledged_at` and
  the known usage, then starts no new sample, model attempt, retry or attribution call. Active Tasks
  cannot be deleted. Team-space managers can request cancellation from execution history.
- Each dispatch checks RUNNING, worker and attempt in a short transaction, even between polls.
  Dispatch holds the acknowledgment lock through proxy CONNECT and the model POST body. A transport
  without send events holds the lock until return. An in-flight request finishes or times out.
  Results of the sample in flight at acknowledgment are discarded.
- `CANCELING -> CANCELED` is fenced by uuid, worker, attempt and status. RUNNING-fenced terminal
  writes fail once cancellation is accepted, so the Runner converges to CANCELED; a terminal write
  that commits first makes the cancel request return 409. A canceled run publishes only a
  `canceled` TaskStats snapshot and never counts as a successful batch.
- `usage_summary` counts requests across all attempts of a Task. A token total is available only
  when every request reported it. A null summary means unknown. Record each dispatch under the
  Task row lock and settle its usage on response or error. The summary stays provisional while
  any request is outstanding.
- A revoked trace writer closes its own RUNNING attempt as FAILED or an accepted cancellation as
  CANCELED. Both paths release capacity and retain usage without publishing trace statistics.
- FAILED is not retried automatically; CANCELED never restarts.

### Unchanged

No checkpoint or resume; recovery of RUNNING Tasks restarts from the beginning. The bounded request
ledger and `judge_request_summary` contract are unchanged. Quick Run cancellation remains blocked.

### Impact and risks

A long query, hydration or HTTP send can delay acknowledgment. Two additional Task updates per HTTP
attempt preserve known usage on Worker loss. An admitted request does not prove provider receipt.
Apply migration 015 and upgrade API, scheduler and Workers together. Drain CANCELING before rollback.

### Alternatives

A push RPC to the Worker would lower latency but adds an internal endpoint and is best-effort anyway;
it can be added later on top of the database signal.

### Validation

Task table fence tests, cancel route status tests, offline Runner tests with 100 samples and a slow
fake model, Judge gate tests, and usage summary tests.

### Implementation notes

The implementation is on the branch for issue #673 and awaits review of this record; update the
status fields when it is accepted and merged.
