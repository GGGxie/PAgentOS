# 路线图

## Phase 0：调研与架构（完成）

产出：[capability-gap.md](capability-gap.md)、[architecture.md](architecture.md)、[adr/](adr/)、[product-spec.md](product-spec.md)。

## Phase 1：最小可用系统（进行中）

| 能力 | 状态 | 证据 |
|---|---|---|
| Paperclip 本地部署（固定版本、项目内数据） | 完成 | `scripts/paperclip.sh status` |
| pagent：委派、验收、报告、取消、bootstrap、多项目 | 完成 | `uv run pytest -q`（88 项通过） |
| 真实 Paperclip 流水线（模拟执行者） | 完成 | `PAGENT_IT=1 uv run pytest -q -m integration`（6 项通过）；[evals/simulated/README.md](../evals/simulated/README.md) |
| 开发机部署（Docker Compose，authenticated） | 代码完成，等用户在开发机上执行 sudo 步骤 | [#34](https://github.com/GGGxie/PAgentOS/issues/34)、[ADR-0007](adr/0007-container-deployment.md) |
| Codex 真实执行 | 阻塞：Codex 已可改走公司网关，需要用户提供网关 key 文件（[#33](https://github.com/GGGxie/PAgentOS/issues/33)） | [#17](https://github.com/GGGxie/PAgentOS/issues/17) |
| Hermes 真实调用 | 阻塞：需要用户确认 profile 与模型资源归属（[#14](https://github.com/GGGxie/PAgentOS/issues/14)、[#15](https://github.com/GGGxie/PAgentOS/issues/15)） | [#16](https://github.com/GGGxie/PAgentOS/issues/16) |

各阶段的任务以 [GitHub 里程碑](https://github.com/GGGxie/PAgentOS/milestones)为准，本文只描述方向与进入条件。

退出条件：[product-spec.md](product-spec.md) 的 Success Criteria 全部有真实证据（`evals/mvp/`）。

## Phase 1.x（按实际需要）

- Hermes cron 定时汇报已委派任务（改动 default profile，需确认）：[#23](https://github.com/GGGxie/PAgentOS/issues/23)。
- 在 default profile 关闭 Kanban dispatcher：[#24](https://github.com/GGGxie/PAgentOS/issues/24)。
- 已完成：多项目接入 [#20](https://github.com/GGGxie/PAgentOS/issues/20)、固定版本 Codex [#26](https://github.com/GGGxie/PAgentOS/issues/26)、代码精简 [#25](https://github.com/GGGxie/PAgentOS/issues/25)、备份命令与恢复演练（[#22](https://github.com/GGGxie/PAgentOS/issues/22) 的一部分）。
- 已回退：多 Paperclip 实例（源）[#31](https://github.com/GGGxie/PAgentOS/issues/31)；改为所有组件部署在同一台机器上，日常使用放在开发机 [#34](https://github.com/GGGxie/PAgentOS/issues/34)。
- 等待用户决定：开机自启 [#21](https://github.com/GGGxie/PAgentOS/issues/21)、异地备份目录 [#22](https://github.com/GGGxie/PAgentOS/issues/22)。

## Phase 2：异构 Agent 与模型资源

进入条件：Phase 1 端到端稳定运行至少两周的真实任务。

- 接入 Claude Code（`claude_local`，API key 经 LiteLLM）、Hermes Worker（`hermes_local`）。
- LiteLLM：固定版本 + 哈希、PostgreSQL、`127.0.0.1`；公司与个人资源分实例部署。
- 规则路由：按任务标签选择执行者（`pagent delegate --executor`），记录路由理由。
- 加固：`authenticated` 模式、独立 OS 用户或远程 Linux 执行环境（[#27](https://github.com/GGGxie/PAgentOS/issues/27)、[#28](https://github.com/GGGxie/PAgentOS/issues/28)）。
- 推送通知：评估 Paperclip 插件或 WebSocket 转发，见 ADR-0006 的重新评估条件（[#29](https://github.com/GGGxie/PAgentOS/issues/29)）。

## Phase 3：Agent Governance

- 以 Paperclip 的代理配置修订、预算、审批为基础；评估 Skills CLI（vercel-labs/skills）统一安装 Skills，避免与 cc-switch 的 Skill 同步冲突。
- 失败处理策略与人工审批策略写入 `policies/`（仅在出现第二种策略需求时创建）。

## Phase 4：Observability & Evaluation

- 指标来源：Paperclip 运行记录（时长、token、重试、退回次数）+ `verification` 文档（首次通过率、验收通过率）。
- 先做离线统计脚本；数据量和对照实验需求出现后再引入 Langfuse / OpenTelemetry。

## Phase 5：Continuous Improvement

- 基于 Phase 4 数据调整路由规则与 Skills；Agent 只能提出建议，策略修改由用户批准。
