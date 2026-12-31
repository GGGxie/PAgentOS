# Implementation Plan: Personal Agent OS Phase 1

Source spec: [docs/product-spec.md](../docs/product-spec.md)

任务追踪：[GitHub Issues](https://github.com/GGGxie/PAgentOS/issues)，按[里程碑](https://github.com/GGGxie/PAgentOS/milestones)分组。2026-11-27 起不再维护 Markdown 任务清单；本文件只保留计划、依赖、风险和 Issue 索引。任务状态以 Issue 为准。

## Overview

Hermes 是用户的数字分身，Paperclip 是用户的工作工具，两者通过 Paperclip 内置的 Assistant MCP 连接；验收由 Paperclip 里的 QA Reviewer 代理完成。本仓库只保存两者的配置和部署脚本：`apply` 复现配置，`backup` / `restore` 迁移数据（[ADR-0008](../docs/adr/0008-twin-and-work-tool.md)）。

2026-12-01 之前的计划（集成层 `pagent`：委派、确定性验收、报告）已经完成并被 ADR-0008 取代，记录见下面"历史"。

## Architecture Decisions

- ADR-0001：Paperclip 是任务唯一事实源。
- ADR-0004：Codex 使用 legacy runner、CLI 引擎、workspace-write 沙箱、独立 CODEX_HOME。
- ADR-0005：项目内 Node 24 + 固定版本 npm 包（宿主机安装）；ADR-0008 起改为 authenticated 模式，状态在数据目录。
- ADR-0006：Phase 1 通过拉取获知任务结果。
- ADR-0007：开发机用官方 Docker 镜像运行 Paperclip（authenticated，数据目录同路径挂载）。
- ADR-0008：Hermes 是数字分身，Paperclip 是工作工具；配置声明化，数据可迁移。取代 ADR-0002、ADR-0003。

## Dependency Graph

```text
#35 上游源码只读副本
#36 配置声明化与 apply ─┬─ #37 Hermes 通过 Assistant MCP ─┐
                        ├─ #38 备份、恢复与迁移演练 ──────┼─ #39 一键部署 setup.sh ─┐
                        └────────────────────────────────┴─ #40 删除旧代码与文档 ──┴─ #41 架构变更（总）
#38 ─ #42 Docker 部署的备份恢复
#33 网关 key、#34 开发机部署、Hermes 升级 ─ #17 真实端到端
```

## Issue 索引

| Issue | 内容 |
|---|---|
| [#41](https://github.com/GGGxie/PAgentOS/issues/41) | 架构变更（ADR-0008）的总任务 |
| [#35](https://github.com/GGGxie/PAgentOS/issues/35) | 上游源码只读副本与多根工作区 |
| [#36](https://github.com/GGGxie/PAgentOS/issues/36) | Paperclip 配置声明化与 `pagentos apply` |
| [#37](https://github.com/GGGxie/PAgentOS/issues/37) | Hermes 通过 Assistant MCP 使用 Paperclip |
| [#38](https://github.com/GGGxie/PAgentOS/issues/38) | 备份、恢复与迁移演练 |
| [#39](https://github.com/GGGxie/PAgentOS/issues/39) | 一键部署 `scripts/setup.sh` |
| [#40](https://github.com/GGGxie/PAgentOS/issues/40) | 删除集成层运行时代码并更新文档 |
| [#42](https://github.com/GGGxie/PAgentOS/issues/42) | Docker 部署的备份与恢复，两种部署之间的迁移（开发机上完成；剩下在 Mac 上验证） |
| [#33](https://github.com/GGGxie/PAgentOS/issues/33) | Codex 使用公司 LLM 网关（需要用户提供 key 文件） |
| [#34](https://github.com/GGGxie/PAgentOS/issues/34) | 在开发机上部署（需要 sudo，由用户执行） |
| [#17](https://github.com/GGGxie/PAgentOS/issues/17) | 真实端到端验证：Hermes → Paperclip → Codex → QA → 汇报 |
| [#43](https://github.com/GGGxie/PAgentOS/issues/43) | 交给 QA 时 Paperclip 常常不唤醒 QA Reviewer（Codex 安排 monitor 兜底；上游问题待报告） |
| [#44](https://github.com/GGGxie/PAgentOS/issues/44) | 评估升级 Paperclip 到 2026.1221.0 |

Phase 1.x、Phase 2 与已知限制见对应里程碑。

## Risks and Mitigations

| 风险 | 影响 | 缓解 |
|---|---|---|
| QA Reviewer 判断错误（LLM 验收） | 高 | 通过评论必须写出命令、退出码和输出摘要；用户审阅后再合并；误判不可接受时恢复确定性检查（ADR-0008） |
| 交给 QA 时 Paperclip 不唤醒 QA Reviewer（macOS 临时实例 34 次交接中 33 次，开发机临时实例 12 次中 3 次；开发机真实运行 3 次都正常唤醒） | 高 | Codex Engineer 转到 `in_review` 时安排 10 分钟后的 monitor；集成测试用替身覆盖这条路径（[#43](https://github.com/GGGxie/PAgentOS/issues/43)） |
| Codex 漏挂评审阶段 | 中 | Hermes 把没有 QA 通过记录的 `done` 报告为"没有经过 QA" |
| Codex 在沙箱里不能提交（`.git` 只读） | 中 | 指令要求改动留在 worktree、由用户提交；QA 检查工作区的改动；backup 列出还有改动的 worktree |
| Assistant MCP 是实验功能，接口可能变化 | 中 | 固定 Paperclip 版本；升级前在临时实例上验证 |
| 同一份 MCP 刷新令牌在两台机器上使用，授权被吊销 | 低 | 迁移后停止旧机器的 Hermes gateway；重新 `hermes mcp login` |
| `deploy/paperclip/node_modules` 里的文件被外部进程删除（2026-12-01 在 Mac 上出现过） | 中 | `scripts/paperclip.sh check-install`；`setup.sh` 检测到时重装 |
| 修改用户的 Hermes 配置 | 高（用户环境） | `hermes-config` 由用户运行，先 `--dry-run`，保留备份；`setup.sh` 执行前询问 |

## Verification Checkpoints

- Checkpoint A：`apply` 在临时实例上收敛且幂等，指令被改后能覆盖并报告。完成（[#36](https://github.com/GGGxie/PAgentOS/issues/36)）。
- Checkpoint B：Assistant MCP 的 OAuth 设备码流程、建任务、权限拒绝和令牌刷新在临时实例上实测（[#37](https://github.com/GGGxie/PAgentOS/issues/37)）；backup → drill → restore → apply 实测（[#38](https://github.com/GGGxie/PAgentOS/issues/38)）；Mac 上在新克隆的仓库里用空数据目录运行 `setup.sh`，包括最新版 Hermes 的 MCP 登录（[#39](https://github.com/GGGxie/PAgentOS/issues/39)）。完成。
- Checkpoint C：真实 Hermes + Codex 端到端，成功与失败各一次（[#17](https://github.com/GGGxie/PAgentOS/issues/17)）。完成（2026-12-31，开发机正式部署）：失败场景由用户在 Codex 动手前把任务交给 QA 触发，QA 退回、Hermes 如实汇报，之后 Codex 修改、QA 通过。

## 历史

2026-11-27 到 2026-11-30 的计划实现了集成层 `pagent`（委派、确定性验收器、报告、bootstrap）和模拟执行者的流水线验证，Issue 为 [#6](https://github.com/GGGxie/PAgentOS/issues/6)–[#12](https://github.com/GGGxie/PAgentOS/issues/12)、[#16](https://github.com/GGGxie/PAgentOS/issues/16)、[#18](https://github.com/GGGxie/PAgentOS/issues/18)–[#20](https://github.com/GGGxie/PAgentOS/issues/20)、[#25](https://github.com/GGGxie/PAgentOS/issues/25)、[#26](https://github.com/GGGxie/PAgentOS/issues/26)。这部分代码在 [#40](https://github.com/GGGxie/PAgentOS/issues/40) 中删除，可以在 git 历史里查到。
