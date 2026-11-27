# Implementation Plan: Personal Agent OS Phase 1

Source spec: [docs/product-spec.md](../docs/product-spec.md)
Task board: [tasks/todo.md](todo.md)（Markdown 看板，唯一的研发进度记录）

## Overview

用最少的自研代码打通 Hermes → Paperclip → Codex → 验收 → 汇报的闭环。Paperclip 负责全部任务状态；pagent 是无状态的集成层，提供委派、验收、报告三个确定性能力。

## Architecture Decisions

- ADR-0001：Paperclip 是任务唯一事实源，pagent 不持久化状态。
- ADR-0002：Hermes 通过 Skill + pagent CLI 操作 Paperclip。
- ADR-0003：Paperclip 评审阶段 + process 代理实现确定性验收。
- ADR-0004：Codex 使用 legacy runner、CLI 引擎、workspace-write 沙箱、独立 CODEX_HOME。
- ADR-0005：项目内 Node 24 + 固定版本 npm 包，本地 `local_trusted`。
- ADR-0006：Phase 1 通过轮询获知任务结果。

## Dependency Graph

```text
T1 Paperclip 本地部署
 └─ T3 bootstrap + 测试仓库 ─┬─ T4 delegate ─┐
T2 pagent 骨架 + 客户端 ─────┤               ├─ T6 report/status/cancel ─ T7 Hermes Skill ─ T8 端到端
                             └─ T5 verifier ─┘
```

高风险项前置：T1（Node 24 与 Paperclip 能否在本机运行）、T5（评审阶段能否被 process 代理驱动）。

## Risks and Mitigations

| 风险 | 影响 | 缓解 |
|---|---|---|
| Paperclip 在本机启动失败（原生依赖、PostgreSQL） | 高 | T1 最先验证；失败时记录阻塞项 |
| 代理 key 无权分配任务或设置 `responsibleUserId` | 中 | T3/T4 实测；必要时改用 board key 并记录 |
| `process` 代理拿不到任务 ID 或 worktree | 中 | T5 实测 `heartbeat-runs/:id` 与 `heartbeat-context` |
| Codex 默认模型在用户订阅下不可用 | 中 | T8 实测；必要时在代理配置中指定模型 |
| `codex sandbox` 行为与预期不同 | 中 | T5 实测写入与网络限制 |
| 修改用户 Hermes 配置 | 高（用户环境） | 使用独立 profile，执行前征得同意 |

## Verification Checkpoints

- Checkpoint A（T1–T3）：Paperclip 运行，bootstrap 重复执行结果一致。
- Checkpoint B（T4–T6）：在真实 Paperclip 中，模拟执行者完成后，验收器能通过和退回；报告正确。
- Checkpoint C（T7–T8）：真实 Hermes + Codex 端到端，成功与失败各一次。
