# 路线图

## Phase 0：调研与架构（完成）

产出：[capability-gap.md](capability-gap.md)、[architecture.md](architecture.md)、[adr/](adr/)、[product-spec.md](product-spec.md)。

## Phase 1：最小可用系统（进行中）

2026-12-01 按 [ADR-0008](adr/0008-twin-and-work-tool.md) 调整架构：Hermes 是数字分身，Paperclip 是工作工具，去掉集成层（[#41](https://github.com/GGGxie/PAgentOS/issues/41)）。

| 能力 | 状态 | 证据 |
|---|---|---|
| Paperclip 配置声明化（`apply`） | 完成 | `uv run pytest -q`；临时实例上的集成测试（`PAGENTOS_IT=1 ... -m integration`）；[#36](https://github.com/GGGxie/PAgentOS/issues/36) |
| Hermes 通过 Assistant MCP 使用 Paperclip | Paperclip 一侧在临时实例上实测完成（OAuth 设备码、建任务、权限拒绝、令牌刷新）；最新版 Hermes 客户端在临时 `HERMES_HOME` 里实测完成（设备码登录、`hermes mcp test` 连上 37 个工具）；待用户升级自己的 Hermes 并登录 | [#37](https://github.com/GGGxie/PAgentOS/issues/37) |
| QA Reviewer 验收 | 代理与指令已配置；评审流程依赖的 Paperclip 行为在临时实例上用脚本化的 codex 替身实测，交接时 QA 常常不被唤醒，由 Codex 安排的 monitor 兜底（[#43](https://github.com/GGGxie/PAgentOS/issues/43)）；真实运行需要网关 key | [#33](https://github.com/GGGxie/PAgentOS/issues/33)、[#17](https://github.com/GGGxie/PAgentOS/issues/17) |
| 备份、恢复与迁移演练 | 宿主机安装完成（临时实例上 backup → drill → restore → apply）；Docker 部署待做 | [#38](https://github.com/GGGxie/PAgentOS/issues/38)、[#42](https://github.com/GGGxie/PAgentOS/issues/42) |
| 一键部署 `setup.sh` | Mac 完成：从新克隆的仓库和空数据目录实测，再次运行时跳过已完成的步骤；开发机待用户运行 | [#39](https://github.com/GGGxie/PAgentOS/issues/39)、[#34](https://github.com/GGGxie/PAgentOS/issues/34) |
| 真实端到端（Hermes → Paperclip → Codex → QA → 汇报） | 阻塞：需要网关 key 和 Hermes 升级 | [#17](https://github.com/GGGxie/PAgentOS/issues/17) |

各阶段的任务以 [GitHub 里程碑](https://github.com/GGGxie/PAgentOS/milestones)为准，本文只描述方向与进入条件。

退出条件：[product-spec.md](product-spec.md) 的 Success Criteria 全部有真实证据。

## Phase 1.x（按实际需要）

- Hermes 定时汇报已委派的任务（Hermes cron 调用 MCP 的读取工具，改动 default profile，需确认）：[#23](https://github.com/GGGxie/PAgentOS/issues/23)。
- 在 default profile 关闭 Kanban dispatcher：[#24](https://github.com/GGGxie/PAgentOS/issues/24)。
- Paperclip 升级到 2026.12 的版本：评估记录与剩下的工作见 [#44](https://github.com/GGGxie/PAgentOS/issues/44)。
- 等待用户决定：开机自启 [#21](https://github.com/GGGxie/PAgentOS/issues/21)、备份放在哪里和多久备份一次 [#22](https://github.com/GGGxie/PAgentOS/issues/22)。
- Docker 部署的备份与恢复：[#42](https://github.com/GGGxie/PAgentOS/issues/42)。
- 已完成：上游源码只读副本与多根工作区 [#35](https://github.com/GGGxie/PAgentOS/issues/35)；多项目接入（现在写在 `pagentos.yaml`）、固定版本 Codex [#26](https://github.com/GGGxie/PAgentOS/issues/26)。

## Phase 2：异构 Agent 与加固

进入条件：Phase 1 端到端稳定运行至少两周的真实任务。

- 接入 Claude Code（`claude_local`，API key 经 LiteLLM）、Hermes Worker（`hermes_local`）。新代理按 `paperclip/agents/<名称>/` 的方式声明，由 `apply` 同步。
- LiteLLM：固定版本 + 哈希、PostgreSQL、`127.0.0.1`；公司与个人资源分实例部署。
- 加固：代理运行在独立 OS 用户、容器或远程 Linux（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）；防止"骗过测试"（[#28](https://github.com/GGGxie/PAgentOS/issues/28)）；QA 误判不可接受时恢复确定性检查作为评审的第一阶段。
- 推送通知：评估 Paperclip 插件或 WebSocket 转发，见 ADR-0006 的重新评估条件（[#29](https://github.com/GGGxie/PAgentOS/issues/29)）。

## Phase 3：Agent Governance

- 以 Paperclip 的代理配置修订、预算、审批为基础，代理配置继续以本仓库为准；评估 Skills CLI（vercel-labs/skills）统一安装 Skills，避免与 cc-switch 的 Skill 同步冲突。
- 失败处理策略与人工审批策略写入 `policies/`（仅在出现第二种策略需求时创建）。

## Phase 4：Observability & Evaluation

- 指标来源：Paperclip 运行记录（时长、token、重试、退回次数）和 QA Reviewer 的评审决定（首次通过率、验收通过率）。
- 先做离线统计脚本；数据量和对照实验需求出现后再引入 Langfuse / OpenTelemetry。

## Phase 5：Continuous Improvement

- 基于 Phase 4 数据调整代理指令、路由规则与 Skills；Agent 只能提出建议，修改由用户在本仓库里审阅后 apply。
