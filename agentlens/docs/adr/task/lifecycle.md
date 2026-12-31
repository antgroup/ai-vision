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

## task-lifecycle@20261231-2120

**Cancel a running Task cooperatively**

```yaml
record_id: task/lifecycle@20261231-2120
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T21:20+08:00
decided_at: null
implemented_at: null
supersedes:
  - task/lifecycle@20260823-0234
related_records:
  - scheduler/task-recovery@20261231-2120
affected_objects:
  - scheduler
  - task-runner
  - llm-judge
  - task-stats
  - http-api
canonical_doc: docs/scheduling.md
```

### Background

A long evaluation cannot be stopped once a Worker has started it. It keeps sending model requests
until every sample is finished, and the only way out is to stop the Worker.

### Decision

- Task status flows through PENDING, DISPATCHED and RUNNING to SUCCEEDED, FAILED or CANCELED.
  CANCELING sits between RUNNING and CANCELED: the request is accepted, and the Worker is finishing
  what it already started. Every transition stays a CAS on the expected status, and
  `DISPATCHED -> RUNNING` still increases `attempt`.
- PENDING and DISPATCHED cancel directly to CANCELED. RUNNING cancels to CANCELING. CANCELING leads
  only to CANCELED. Repeated requests return the current state without changing it.
- The cancel request and every model attempt lock the same Task row, so the commit of the cancel
  request separates attempts that may finish from attempts that never start. Retries are attempts.
  Sample and batch boundaries read the status without a lock.
- Started work is not interrupted. A request already sent returns or times out and is not retried. The
  sample in progress is saved only if all its checks completed. The Worker closes its executors and
  clients before it writes CANCELED and `finished_at`.
- A canceled Task has no TaskStats. Known token usage and the number of attempts are kept on the Task,
  and an attempt without usage makes the aggregate null rather than zero.
- A Worker marks each attempt it can stop in `cancelable_attempt`. A RUNNING Task whose current attempt
  is not marked belongs to an older Worker, and canceling it is refused.
- FAILED is not retried. A new execution needs a new trigger.

### Unchanged

A Task keeps its frozen execution definition and does not resume from a checkpoint. Worker, attempt and
status fence the terminal write. An attempt replaced by recovery may still finish on its own while the
Task is not canceled. End-user permissions stay with the platform.

### Impact and risks

Each model attempt of a Task without a request budget now takes one short row lock before and after
the request. If the database is unavailable at dispatch, the request is not sent and the check fails.
Draining lasts as long as the slowest check in progress. API processes that predate CANCELING cannot
parse it, so all API processes must be upgraded before running Tasks are canceled, and canceling Tasks
must drain before a rollback.

### Alternatives

- Keep RUNNING and add a request timestamp. A Master that predates the column would still queue or
  complete a Task whose cancellation was accepted, because its statements match RUNNING.
- Interrupt the evaluation thread or close its connections. Python threads cannot be stopped safely, and
  a dropped connection loses usage that the provider still bills.
- Check only between samples. Retries and parallel checks of the current sample would still start.

### Validation

Run 100 synthetic samples against a slow loopback model through the real Runner, model client and
cancel route. Race cancellation against completion, recovery and itself on a real database. Cover an
attempt started by an older Worker, a lost and a restarted Worker, retries, partial usage and TaskStats.

### Implementation notes

The change that adds this record contains the implementation. Acceptance moves this record to `accepted`
and `implemented`, and its predecessor to `superseded` and `retired`.
