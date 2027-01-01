---
object_key: scheduler
topic: task-recovery
title: Scheduler 任务恢复
---

# Scheduler 任务恢复

## scheduler-task-recovery@20260823-0234

**按超时、心跳和 attempt 上限恢复异常 Task**

```yaml
record_id: scheduler/task-recovery@20260823-0234
decision_status: accepted
implementation_status: implemented
proposed_at: 2026-08-23T02:34+08:00
decided_at: 2026-08-23T02:34+08:00
implemented_at: 2026-08-23T02:34+08:00
supersedes: []
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### 背景

派发请求丢失、Worker 崩溃或进程重启会留下 DISPATCHED/RUNNING Task，需要有限恢复而不能无限重跑。

### 决策

- DISPATCHED 超时和死 Worker 的 RUNNING Task由 RescueLoop 检测；Worker 启动时也恢复属于自己的遗留任务。
- attempt 未达上限时保留 `scheduled_at`、清理 worker 与旧 OB Stats并回退 PENDING。
- 达到 `MAX_TASK_ATTEMPTS` 时清理旧 Stats并直接 FAILED；默认最多开始两次实际执行。
- Runner 主动写出的 FAILED 不进入自动恢复。

### 保持不变

恢复从头执行，不保存检查点，也不主动终止可能仍存活的旧 attempt。

### 影响与风险

有限 attempt 防止永久重试；非抢占会产生短期并行物理写入，由终态和读取 fence 收口。

### 验证

由 Dispatch timeout、dead worker、startup recovery、attempt 边界和 stale Runner 测试验证。

### 实施说明

本记录已按当前代码、测试和 `docs/scheduling.md` 核对为已实施行为。


## scheduler-task-recovery@20261231-1829

**按超时、心跳和 attempt 上限恢复异常 Task，回退 PENDING 保留确定性检查点**

```yaml
record_id: scheduler/task-recovery@20261231-1829
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:29+08:00
decided_at: null
implemented_at: null
supersedes:
  - scheduler/task-recovery@20260823-0234
related_records:
  - task/checkpoint@20261231-1829
affected_objects:
  - task
  - task-runner
canonical_doc: docs/scheduling.md
```

### 背景

派发请求丢失、Worker 崩溃或进程重启会留下 DISPATCHED/RUNNING Task，需要有限恢复而不能无限重跑。
原记录写明"恢复从头执行，不保存检查点"，与 `task/checkpoint` 冲突。

### 决策

- DISPATCHED 超时和死 Worker 的 RUNNING Task 由 RescueLoop 检测；Worker 启动时也恢复属于自己的遗留任务。
- 对死 Worker 的 RUNNING Task，更新时匹配扫描到的 worker 和 attempt，避免误救援同一 Worker 的新 attempt。
- attempt 未达上限时保留 `scheduled_at`、清理 worker 与旧 OB Stats 并回退 PENDING；保留 `task_checkpoint`，
  新 attempt 按 `task/checkpoint` 校验后复用或拒绝。
- 达到 `MAX_TASK_ATTEMPTS` 时清理旧 Stats 与 `task_checkpoint` 并直接 FAILED；默认最多开始两次实际执行。
- Runner 主动写出的 FAILED 不进入自动恢复。

### 保持不变

attempt 上限与计数不变，检查点不提供额外 attempt；恢复不主动终止可能仍存活的旧 attempt。

### 影响与风险

有限 attempt 防止永久重试；非抢占会产生短期并行物理写入，由终态 fence、检查点提交 fence 和读取去重收口。

### 备选方案

恢复时清空检查点：每次救援都从头执行，失去检查点价值。

### 验证

由 Dispatch timeout、dead worker、startup recovery、attempt 边界、stale Runner 和检查点保留/清空测试验证。

### 实施说明

实现随 #672 提交，等待评审。
