---
object_key: task
topic: checkpoint
title: Task 确定性检查点
---

# Task 确定性检查点

## task-checkpoint@20261231-1829

**确定性规则 Task 从最后一个已提交的 10 样本检查点恢复**

```yaml
record_id: task/checkpoint@20261231-1829
decision_status: proposed
implementation_status: not_started
proposed_at: 2026-12-31T18:29+08:00
decided_at: null
implemented_at: null
supersedes: []
related_records:
  - task/lifecycle@20261231-1829
  - task/attempt-ownership@20261231-1829
  - scheduler/task-recovery@20261231-1829
affected_objects:
  - scheduler
  - task-runner
  - task-stats
  - diagnosis-record
canonical_doc: docs/scheduling.md
```

### 背景

Worker 丢失后救援出的新 attempt 从头执行。长时间的确定性规则评估在接近完成时失败会重复数小时工作。
确定性规则对固定输入集合的结果只取决于冻结快照与输入，可以安全复用已完成前缀。

### 决策

- 有冻结快照的窗口 Task 只使用内置规则或其副本、未配置 Selector 且至少有 10 个样本时可恢复。
  原生来源身份必须完整。quick run、LLM 和自定义 Python（本地或远程）沿用原执行路径。
- `agentlens_task.task_checkpoint` 可空 JSON 列保存绑定、所有者、已完成位置、最后样本 ID、已入队记录数、
  累加器、补拉标记与摘要。原生标识附来源引用，删除时按来源实例发现。列不含 Trace 正文，不在 API
  回显，退役镜像仅在有检查点时记摘要。
- 绑定包括 Task UUID、执行版本、快照、数据集类型、表、窗口、业务时间、有序 Trace ID、第一阶段字段、
  原生来源身份、总数和间隔。恢复还校验累加器和留存记录数，重读已补拉的原始 Span 核对摘要。
  任一不一致即从头执行。固定输入下按逻辑 UUID 去重，输入或保存策略变化不撤销既有记录。
- 每完成 10 个输入样本（含最后一个完整批次）排空记录队列并核对该 attempt 的导出结果。导出失败时
  本 attempt 不再推进检查点。加载数据库异常时从头执行，提交数据库异常只跳过本次提交。
- 加载时读取 Task，提交时按 Trace 写入授权、Task 行 `FOR UPDATE` 的顺序校验所有权和快照。
  同一所有者只能前进。丢失所有权时自行停止，不发布终态。所有权未变但快照被改写时失败。
- 所有终态转换和原生 Trace 删除退役清空检查点；回退 PENDING 保留；随 Task 行删除。没有墙钟 TTL。

### 保持不变

`MAX_TASK_ATTEMPTS` 与 attempt 计数、终态 CAS、TaskStats 唯一上报、DiagnosisRecord 确定性 UUID 与
最高 attempt 去重、记录与 TaskStats 保留策略、Task API 均不变。LLM 调用 exactly-once 不在范围内。

### 影响与风险

恢复需重读前缀原始数据，但不重复执行已完成的规则。导出成功不保证后端可见。
先执行 015 迁移再发布新 Worker，旧 Worker 忽略该列并从头执行。
已通过 seekdb 验证 `FOR UPDATE` 行锁与陈旧写入拦截；未验证多节点 OceanBase 的并发锁行为。

### 备选方案

- 独立检查点表：需要过期索引、GC 循环和所有删除路径级联；列方案随 Task 生命周期自动过期，沿用
  `judge_request_ledger` 先例。
- 绑定不一致时 FAILED：会使今天可从头成功的重试退化，因此改为拒绝复用并从头执行。
- 旧 attempt 继续跑完：会持续重复写入并与新 attempt 竞争检查点，因此在边界自行停止。

### 验证

由检查点纯函数、fence/单调性/终态清空存储测试，以及 Runner 中断后续跑与不中断运行的记录、Stats、
TaskStats 一致性测试验证（`tests/unit/kernel/worker/test_runner_checkpoints.py`）。

### 实施说明

实现与测试随 #672 提交，等待维护者评审本记录后再更新决策与实施状态。
