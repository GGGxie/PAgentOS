# Implementation Plan: Personal Agent OS Phase 1

Source spec: [docs/product-spec.md](../docs/product-spec.md)

任务追踪：[GitHub Issues](https://github.com/GGGxie/PAgentOS/issues)，按[里程碑](https://github.com/GGGxie/PAgentOS/milestones)分组。2026-11-27 起不再维护 Markdown 任务清单；本文件只保留计划、依赖、风险和 Issue 索引。任务状态以 Issue 为准。

## Overview

用最少的自研代码打通 Hermes → Paperclip → Codex → 验收 → 汇报的闭环。Paperclip 负责全部任务状态；pagent 是无状态的集成层，提供委派、验收、报告三个确定性能力。

## Architecture Decisions

- ADR-0001：Paperclip 是任务唯一事实源，pagent 不持久化状态。
- ADR-0002：Hermes 通过 Skill + pagent CLI 操作 Paperclip。
- ADR-0003：Paperclip 评审阶段 + process 代理实现确定性验收。
- ADR-0004：Codex 使用 legacy runner、CLI 引擎、workspace-write 沙箱、独立 CODEX_HOME。
- ADR-0005：项目内 Node 24 + 固定版本 npm 包，本地 `local_trusted`。
- ADR-0006：Phase 1 通过轮询获知任务结果。
- ADR-0007：开发机用官方 Docker 镜像运行 Paperclip（authenticated，同路径挂载），pagent 在宿主机上。

## Dependency Graph

```text
T1 Paperclip 本地部署
 └─ T3 bootstrap + 测试仓库 ─┬─ T4 delegate ─┐
T2 pagent 骨架 + 客户端 ─────┤               ├─ T6 report/status/cancel ─ T7 Hermes Skill ─ T8 端到端
                             └─ T5 verifier ─┘
```

高风险项前置：T1（Node 24 与 Paperclip 能否在本机运行）、T5（评审阶段能否被 process 代理驱动）。

## Issue 索引

按执行顺序排列。依赖关系记录在各 Issue 的 "blocked by" 中。

| 编号 | 任务 | Issue |
|---|---|---|
| T0.1–T0.5 | Phase 0：调研、差距分析、架构、规格与计划 | [#1](https://github.com/GGGxie/PAgentOS/issues/1)–[#5](https://github.com/GGGxie/PAgentOS/issues/5) |
| T1 | Paperclip 本地部署 | [#6](https://github.com/GGGxie/PAgentOS/issues/6) |
| T2 | pagent 骨架与 Paperclip 客户端 | [#7](https://github.com/GGGxie/PAgentOS/issues/7) |
| T3 | bootstrap 与测试仓库 | [#8](https://github.com/GGGxie/PAgentOS/issues/8) |
| T4 | delegate | [#9](https://github.com/GGGxie/PAgentOS/issues/9) |
| T5 | verifier | [#10](https://github.com/GGGxie/PAgentOS/issues/10) |
| T6 | report / status / list / cancel / info | [#11](https://github.com/GGGxie/PAgentOS/issues/11) |
| 检查点 A/B | 单元测试与流水线模拟验证 | [#12](https://github.com/GGGxie/PAgentOS/issues/12) |
| 阻塞项 | Codex 模型来源（公司网关 key）、Hermes profile（需要用户）；模型资源归属已确认为公司资源 | [#33](https://github.com/GGGxie/PAgentOS/issues/33)（取代 [#13](https://github.com/GGGxie/PAgentOS/issues/13)）、[#14](https://github.com/GGGxie/PAgentOS/issues/14)、[#15](https://github.com/GGGxie/PAgentOS/issues/15) |
| — | 开发机部署（Docker Compose） | [#34](https://github.com/GGGxie/PAgentOS/issues/34) |
| T7 | Hermes Skill 与 profile | [#16](https://github.com/GGGxie/PAgentOS/issues/16) |
| T8 | 真实端到端验证（检查点 C） | [#17](https://github.com/GGGxie/PAgentOS/issues/17) |
| T9 | 结果归档与文档收尾 | [#18](https://github.com/GGGxie/PAgentOS/issues/18) |
| — | 规格中的集成测试缺口 | [#19](https://github.com/GGGxie/PAgentOS/issues/19) |

Phase 1.x、Phase 2 与已知限制见对应里程碑。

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

- Checkpoint A（T1–T3）：Paperclip 运行，bootstrap 重复执行结果一致。已完成（[#12](https://github.com/GGGxie/PAgentOS/issues/12)）。
- Checkpoint B（T4–T6）：在真实 Paperclip 中，模拟执行者完成后，验收器能通过和退回；报告正确。已完成（[#12](https://github.com/GGGxie/PAgentOS/issues/12)）。
- Checkpoint C（T7–T8）：真实 Hermes + Codex 端到端，成功与失败各一次。见 [#17](https://github.com/GGGxie/PAgentOS/issues/17)。
