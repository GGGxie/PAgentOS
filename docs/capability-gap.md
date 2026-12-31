# Capability Gap Analysis

调研日期：2026-11-27；2026-12-01 按 [ADR-0008](adr/0008-twin-and-work-tool.md) 更新为当前架构（Hermes 是数字分身，Paperclip 是工作工具，没有集成层）。结论以源码和本机实测为准；未能在源码或实测中确认的内容标记为 **UNVERIFIED**。

## 1. 调研对象与版本

| 组件 | 版本 | 本机状态 | 许可证 | 证据 |
|---|---|---|---|---|
| Paperclip | `v2026.1117.0`（npm `paperclipai@2026.1117.0`，server 源码版本 0.3.1） | 项目内安装（`deploy/paperclip`） | MIT | `gh api repos/paperclipai/paperclip/releases`；`npm view paperclipai dist-tags` |
| Hermes Agent | 最新 `v0.23.5`（2026-11-27）；本机 `v0.17.0` | 已安装，default profile，gateway 运行中（飞书）；连接 Assistant MCP 需要升级 | MIT | `hermes --version`；`git describe` |
| Codex CLI | Paperclip 依赖中固定的 `0.160.0` | 链接为 `<数据目录>/bin/codex`；VS Code 扩展里的 `0.162.0-alpha.17.2` 不使用 | Apache-2.0 | `deploy/paperclip/package-lock.json` |
| Node.js | 项目内 `24.22.3`（本机系统 `23.11.0`） | Paperclip 要求 `>=24.11.0` | MIT | `paperclip/package.json` engines；`cli/src/commands/doctor.ts` |
| LiteLLM | 稳定版 `v1.111.0`，LTS `1.108.19` | 未安装（Phase 2） | MIT + `litellm/enterprise/` 商业许可 | GitHub releases、PyPI |
| Claude Code | 本机 `2.1.270`（VS Code 扩展内置） | Phase 2 | 专有 | `claude --version` |
| addyosmani/agent-skills | `0.6.18` | 作为研发流程参考 | MIT | GitHub releases |

参考项目（不进入运行时）：openai/symphony `v0.0.3`（Apache-2.0）、openclaw/acpx `0.23.0`（MIT，Paperclip 内嵌 0.22.0）、cc-switch `v4.0.43`（MIT）、Langfuse `v4.88.0`（MIT core + ee）、vercel-labs/skills `1.9.1`（MIT）、Agent-Skills-for-Context-Engineering `v2.3.0`（MIT）。

证据引用格式：`paperclip:路径:行号` 指 `paperclipai/paperclip@v2026.1117.0`（本机只读副本 `../upstream/paperclip`）；`hermes17:` 指本机 Hermes v0.17.0；`hermes23:` 指 `v0.23.x`；`hermes110:` 指 `v1.1.0`。

## 2. 分类说明

- **Native**：上游原生支持，直接使用。
- **Configuration**：配置即可实现（代理配置、托管指令、Hermes 技能都算配置）。
- **Integration**：需要少量部署或配置代码（本项目的 `bin/pagentos`、`scripts/`），不参与任务运行。
- **Custom**：必须自研、并且在运行时起作用。当前没有这一类。
- **Unsupported**：当前无法可靠实现。

## 3. Phase 1 需求逐项分析

| # | 需求 | 分类 | 实现方式 | 依据 |
|---|---|---|---|---|
| 1 | Hermes 创建任务 | Native + Configuration | Assistant MCP 的 `paperclip_create_task`，OAuth 设备码登录，以用户本人的身份；连接配置在 `hermes/config.yaml` | `paperclip:doc/public-mcp.md`；`paperclip:server/src/routes/public-mcp.ts:84-96`；临时实例实测（2026-12-01） |
| 2 | 查询任务列表和状态 | Native | `paperclip_read_task`、`paperclip_list_*` 等 MCP 工具；底层是 `GET /api/companies/:id/issues`、`GET /api/issues/:id` | `paperclip:server/src/routes/issues.ts:8754, 9770` |
| 3 | 为任务设置验收标准 | Unsupported（无一级字段）→ Configuration | 顶层 issue 没有 acceptance 字段（只有 `POST /issues/:id/children` 支持 `acceptanceCriteria`）。`paperclip-work` 技能规定任务描述的结构：目标、验收标准、验收命令、受保护路径、基线分支 | `paperclip:server/src/services/issues.ts:2222-2236` |
| 4 | Paperclip 调度 Codex | Native + Configuration | `codex_local` 适配器；分配即唤醒（`wakeOnAssignment` 默认开启）。需配置 `runner: legacy`、`engine: cli`、`dangerouslyBypassApprovalsAndSandbox: false`、`command` 绝对路径，由 `apply` 写入 | `paperclip:server/src/services/issue-assignment-wakeup.ts:46-51`；`paperclip:packages/adapters/codex-local/src/index.ts:20-41`；`paperclip:server/src/services/agent-runner-selection.ts:187-262` |
| 5 | Codex 独立工作区 | Configuration | 实验开关 `enableIsolatedWorkspaces` + 项目 `executionWorkspacePolicy`（`isolated_workspace` + `git_worktree`，默认关闭），由 `apply` 写入 | `paperclip:server/src/services/execution-workspace-policy.ts:159-166`；`paperclip:server/src/services/workspace-runtime.ts:3509-3534` |
| 6 | 真实运行日志 | Native | `GET /api/issues/:id/runs`、`GET /api/heartbeat-runs/:id`、`GET /api/heartbeat-runs/:id/log`（NDJSON）；Paperclip 界面 | `paperclip:server/src/routes/agents.ts:7088-7800`；`paperclip:server/src/services/run-log-store.ts` |
| 7 | 交付结果（代码差异、测试证据） | Configuration | Paperclip 不生成 diff，也不独立运行测试。Codex Engineer 的交付说明写出 worktree、改动的文件、验收命令和退出码；QA Reviewer 自己运行验收命令，把命令、退出码和输出摘要写进评论 | `paperclip:packages/shared/src/validators/work-product.ts`；`paperclip/agents/*/AGENTS.md` |
| 8 | 测试失败不能标记验收通过 | Native 机制 + Configuration | `executionPolicy.stages[type=review]` 拦截执行者的完成，只有当前评审者能推进；评审者是 QA Reviewer 代理（`codex_local`）。评审阶段由 Codex 按指令挂上；判断由 LLM 做，见 §6 | `paperclip:server/src/services/issue-execution-policy.ts:622-631, 802-909, 982-984`；`paperclip:docs/guides/execution-policy.md`；`paperclip:server/skills/paperclip/references/api-reference.md`（Cross-Agent Review Gates） |
| 9 | 任务失败、超时、取消 | Native | 运行状态 `failed/timed_out/cancelled` 与 `errorCode`；适配器 `timeoutSec`；`PATCH status=cancelled` 会取消活动运行。Hermes 读取后转述 | `paperclip:packages/shared/src/constants.ts:940-949`；`paperclip:server/src/routes/issues.ts:14793-14817` |
| 10 | 重启后恢复任务状态 | Native | 状态在内嵌 PostgreSQL；启动时 `recoverActiveExecutions` 把无进程的运行标记为 `process_lost` 并最多重试一次；终态 issue 上排队的运行会被取消 | `paperclip:server/src/services/heartbeat/recovery.ts:2664-2730`；`paperclip:server/src/services/run-dispatch/domain/policy.ts:623-636` |
| 11 | 重复事件不重复建任务 | Native | `paperclip_create_task` 的 `requestId` 映射为 `idempotencyKey`（`mcp:<用户>:<requestId>`，保留 7 天），同一个值重放返回同一个任务（临时实例实测）；另外 48 小时内同名、未完成的任务会被复用（`allowDuplicate` 默认 false） | `paperclip:server/src/services/public-mcp/capabilities.ts:115`；`paperclip:packages/db/src/schema/issue_create_idempotency_keys.ts`；`paperclip:server/src/services/issues.ts:10283-10373` |
| 12 | 关联任务与 Agent Run | Native | `heartbeat_runs.issue_id` + `issues.executionRunId`；`/issues/:id/runs` 聚合 | `paperclip:packages/db/src/schema/heartbeat_runs.ts`；`paperclip:server/src/services/activity.ts:446-515` |
| 13 | 未经授权不合并代码 | Native + Configuration | Paperclip 源码有禁止 push 的检查脚本，无 merge 路由；Codex 沙箱为 `workspace-write`，不能写 `.git`，所以也不能提交；测试仓库无远端 | `paperclip:scripts/check-no-git-push.mjs:8-10`；`paperclip:packages/adapters/codex-local/src/server/codex-args.ts:47-51`；`codex sandbox` 实测（§7） |
| 14 | Hermes 获知任务完成/失败 | Native（拉取） | 用户询问时 Hermes 用 MCP 读取；可选 Hermes cron 定时读取。推送见 §4.4 | `hermes17:cron/scheduler.py`；Paperclip 无通用出站 webhook |
| 15 | Hermes 依据真实记录汇报 | Configuration | `paperclip-work` 技能：只把有 QA Reviewer 通过记录的 `done` 说成验收通过 | `hermes/skills/paperclip-work/SKILL.md` |
| 16 | 使用 Paperclip 原生界面 | Native | `http://localhost:3100` | Paperclip README |
| 17 | 新机器复现配置（含代理） | Integration | `paperclip/` 声明 + `bin/pagentos apply`；`scripts/setup.sh` 串起部署 | §5；ADR-0008 事实 4 |
| 18 | 数据迁移 | Integration | `bin/pagentos backup / restore / drill`，编排 `runDatabaseBackup`、`runDatabaseRestore`、实例文件、仓库和 `hermes backup` | §5、§7 |

## 4. 重点问题结论

### 4.1 Hermes 如何操作 Paperclip API

| 方案 | 分类 | 结论 | 依据 |
|---|---|---|---|
| **A. Paperclip 内置 Assistant MCP（`/mcp/paperclip`，OAuth）** | Configuration | **选用**（ADR-0008）。需要 authenticated 部署、实验开关 `enablePublicMcp` 和 `PAPERCLIP_PUBLIC_URL`，都由部署脚本和 `apply` 设置。权限分 read、write、configure 三档；只申请 read + write，Hermes 不能改代理配置。没有运行日志工具，日志在 Paperclip 界面查看 | `paperclip:server/src/routes/public-mcp.ts:84-96`；`paperclip:doc/public-mcp.md:10-37`；`paperclip:server/src/services/public-mcp/oauth.ts` |
| B. `@paperclipai/mcp-server`（stdio） | Configuration | 不选：需要 Node ≥24.11；只能用 `paperclipApiRequest` 通配接口，等同把任意 `/api` 写权限交给 LLM | `paperclip:packages/mcp-server/src/tools.ts:515-520, 678-688` |
| C. Paperclip 官方 `paperclip-task-bridge` Skill（Node 脚本 + `task_bridge` key） | Native | 不选：`task_bridge` key 不能读运行记录，也看不到 Codex 的任务 | `paperclip:packages/adapters/hermes/skills/paperclip-task-bridge/SKILL.md`；`paperclip:server/src/services/authorization.ts:1504-1572` |
| D. Hermes Skill + 自研 CLI（terminal 工具调用） | Integration | Phase 0 选用（ADR-0002），2026-12-01 被 ADR-0008 取代：多了一个要维护的系统 | ADR-0002 |

Hermes 需要最新版：MCP 客户端的 OAuth 设备码登录（`hermes mcp login <名称> --flow device`）在 v0.23.5 上实测可用，本机 v0.17.0 没有。工具注册为 `mcp__<服务器>__<工具>`（v0.17.0 是 `mcp_<服务器>_<工具>`），v1.1.0 默认把 MCP 工具放在 `tool_search` / `tool_call` 后面（`hermes110:tools/mcp/schema.py:170-191`、`hermes110:hermes_cli/config_defaults.py:1931`）；`skills.external_dirs` 可以原位加载本仓库的技能目录（`hermes17:tools/skills_tool.py:28-42`）。

### 4.2 Paperclip 外部 Agent Adapters

原生适配器：`codex_local`、`claude_local`、`hermes_local`、`hermes_gateway`、`cursor_local`、`cursor_cloud`、`gemini_local`、`grok_local`、`kimi_local`、`opencode_local`、`pi_local`、`openclaw_gateway`、`process`、`http`（`paperclip:packages/adapters/*`、`paperclip:docs/adapters/`）。

需要注意的默认行为：

- **macOS 上新建 Codex 代理会被自动转换为 `paperclip_runner`**（Rust runner + `codex app-server`），该路径忽略 `command`，并拒绝 `dangerouslyBypassApprovalsAndSandbox: false`。创建时必须传 `runner: "legacy"`（`paperclip:server/src/services/agent-runner-selection.ts:342-345`）。
- **CLI 引擎默认 `--dangerously-bypass-approvals-and-sandbox`**（`DEFAULT_CODEX_LOCAL_BYPASS_APPROVALS_AND_SANDBOX = true`），必须显式关闭（`paperclip:packages/adapters/codex-local/src/index.ts:20`）。
- **默认 ACP 引擎在运行时要求 Node ≥24.11**（`paperclip:packages/adapters/codex-local/src/server/acp.ts:55, 508`）。本项目显式使用 `engine: "cli"`。
- `hermes_local` 总是带 `--yolo` 运行，默认用 `~/.hermes`，也没有飞书渠道：不适合当数字分身（ADR-0008）。
- Kiro 没有 Paperclip 适配器。Phase 2 可评估 `process` 适配器包装 `kiro-cli`；Kiro 的计费 FAQ 限制通过第三方 harness 使用订阅（来源：[Kiro billing FAQ](https://kiro.dev/docs/billing/related-questions)），需单独确认。

### 4.3 任务、执行、审批、事件接口

- 任务：`POST/GET /api/companies/:id/issues`、`GET/PATCH /api/issues/:id`、评论 `/api/issues/:id/comments`（`clientRequestId` 去重）、文档 `PUT /api/issues/:id/documents/:key`（带修订历史与作者）、工作产物 `/api/issues/:id/work-products`。
- 状态：`backlog, todo, in_progress, in_review, done, blocked, cancelled`。没有转移矩阵，只有条件守卫（`paperclip:server/src/services/issues.ts:380-401`）。
- 执行：`/api/issues/:id/runs`、`/api/heartbeat-runs/:id`、`/log`、`/events`、`POST /api/heartbeat-runs/:id/cancel`（仅 board）。运行状态：`queued, scheduled_retry, running, succeeded, interrupted, failed, cancelled, timed_out`。
- 审批：`/api/companies/:id/approvals`，类型只覆盖雇佣、CEO 战略、预算超额、board 审批等治理对象，不覆盖任务完成。任务完成的人工/代理把关用 `executionPolicy.stages`（review/approval）或 `requiredQualityReview`（仅人工）。没有项目级或公司级的默认评审策略。
- 事件：WebSocket `GET /api/companies/:id/events/ws`（进程内事件，无重放）；插件事件总线（需要自写插件）；内置 MCP Events（仅 HTTPS 公网回调，最长 24 小时订阅）。**没有通用出站 webhook**（`paperclip:server/src/realtime/live-events-ws.ts`；`paperclip:server/src/services/public-mcp/event-webhooks.ts:7-18`）。

### 4.4 Hermes 如何获知完成与失败

| 方式 | 分类 | Phase | 说明 |
|---|---|---|---|
| 用户询问时用 MCP 读取任务 | Native | 1 | 以 Paperclip 为唯一事实源，按需读取 |
| Hermes cron 定时用 MCP 读取，无变化时回复 `[SILENT]` | Configuration | 1.x | cron 由 default profile 的 gateway 驱动，会改动用户主 profile，需用户确认（[#23](https://github.com/GGGxie/PAgentOS/issues/23)） |
| Paperclip WebSocket → 本地转发器 → Hermes webhook | Custom | 2 | WebSocket 无重放，只能作为"提前检查"的提示 |
| Paperclip 插件订阅 `issue.updated` → 签名 POST 到 Hermes webhook | Custom | 2 | 需要自写 TypeScript 插件 |
| 内置 MCP Events | Unsupported（本地） | — | 回调必须是公网 HTTPS |

### 4.5 LiteLLM 与各 Agent 兼容性（Phase 2）

| Agent | 经 LiteLLM | 方式 | 依据 |
|---|---|---|---|
| Codex CLI | Configuration | `model_providers` + `wire_api="responses"` 指向 LiteLLM `/v1`；会改用 API 计费，不再使用 ChatGPT 订阅 | [LiteLLM Codex 文档](https://docs.litellm.ai/docs/proxy/client_setup/codex_cli) |
| Claude Code | Configuration | `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` 指向 LiteLLM `/v1/messages` | [LiteLLM Claude Code 文档](https://docs.litellm.ai/docs/proxy/client_setup/claude_code) |
| Hermes | Configuration | `providers:` 自定义 OpenAI 兼容端点 | `hermes23:website/docs/integrations/providers.md` |
| Kiro | Unsupported | 不支持自定义模型端点 | [Kiro 文档](https://kiro.dev/docs/billing/related-questions) |

LiteLLM 的虚拟 key、预算、花费记录都依赖 PostgreSQL；没有数据库时预算不生效（fail open）。默认监听 `0.0.0.0:4000`，本机部署需 `--host 127.0.0.1`（来源：[LiteLLM virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys)）。2026 年出现过恶意发布版本，必须固定版本并校验哈希（来源：[LiteLLM 安全公告](https://docs.litellm.ai/blog/security-changes-after-oct-21-2026)）。

### 4.6 认证方式与用量可观测性

| Agent | 认证 | Token | 成本 | 依据 |
|---|---|---|---|---|
| Codex（公司网关，当前部署） | `OPENAI_API_KEY`，来自 Paperclip secret | 可得 | 由网关计量；Paperclip 只对 5 个模型估价 | `paperclip:server/src/services/codex-pricing.ts:18-33` |
| Codex（ChatGPT 登录） | 原生 OAuth，`$CODEX_HOME/auth.json` | 可得（`turn.completed.usage`） | **unavailable**（适配器固定 `costUsd: null`） | `paperclip:packages/adapters/codex-local/src/server/parse.ts:58-70`；`execute.ts:1391` |
| Claude Code | 订阅 OAuth / API key / `ANTHROPIC_AUTH_TOKEN` | 可得 | `total_cost_usd` 是按标价估算，订阅下不是账单 | [Claude Code headless 文档](https://code.claude.com/docs/en/headless) |
| Hermes | 用户自配 provider（本机为 `custom:oneapi`） | Hermes insights | 依 provider | `hermes insights --help` |

Paperclip 的 Codex 适配器把 `auth.json` 以**符号链接**方式放入受管 CODEX_HOME，并可能把缓存中的新 token 覆盖回源文件（`PAPERCLIP_CODEX_AUTH_CACHE=false` 可关闭）。与 VS Code 扩展共用 `~/.codex` 会共享同一条 refresh token 链，存在 `refresh_token_reused` 风险（`paperclip:packages/adapters/codex-local/src/server/codex-home.ts:784`；`codex-auth-cache.ts:555`）。因此本项目使用独立的 `CODEX_HOME`；代理带自己的 `OPENAI_API_KEY` 时，Paperclip 还会给它单独的 CODEX_HOME。

### 4.7 持久化、网络、部署要求

| 组件 | 持久化 | 网络 | 部署 |
|---|---|---|---|
| Paperclip | 内嵌 PostgreSQL 18.1（`<PAPERCLIP_HOME>/instances/<id>/db`，默认端口 54329，被占用时换到下一个）；运行日志为本地 NDJSON；每小时自动备份 | authenticated + private，只监听回环地址；Assistant MCP 绑定在 `PAPERCLIP_PUBLIC_URL` | Node ≥24.11；`paperclipai run`；宿主机安装或官方 Docker 镜像 |
| Hermes | `~/.hermes`（SQLite、记忆、技能、cron、MCP 令牌） | gateway webhook 默认 `0.0.0.0:8644`（未启用） | 已安装；`hermes update` 升级 |
| Codex | `$CODEX_HOME`（会话、登录） | 访问模型网关和 Paperclip API | 使用 Paperclip 依赖中固定的 0.160.0（ADR-0004 修订记录） |
| LiteLLM（Phase 2） | PostgreSQL（预算/key 必需） | 默认 `0.0.0.0:4000` | `uv tool install 'litellm[proxy]==<pinned>'` |
| Langfuse（Phase 4） | PostgreSQL + ClickHouse + Redis + S3 | — | Docker Compose / Helm |

`local_trusted` 模式下，任何不带 token 的本机请求都被视为实例管理员（`paperclip:server/src/middleware/auth.ts:217-232`）。所以所有机器都用 authenticated 模式；`local_trusted` 只用于测试用的临时实例。

### 4.8 尽量少写代码的做法

- 任务状态机、评审回路、轮次上限与升级：直接使用 `executionPolicy`，不自建状态机。
- 幂等创建：MCP 的 `requestId`，不自建去重。
- 运行日志、重试、重启恢复：全部由 Paperclip 负责，本仓库不保存任何任务状态。
- 验收：QA Reviewer 是普通的 Paperclip 代理，行为写在托管指令里，不写验收程序。
- 工作区隔离与清理：使用 Paperclip git worktree 策略；清理默认非强制，脏工作区会保留（`paperclip:server/src/services/execution-workspaces.ts:2659-2680`）。
- Hermes 侧不写插件和 MCP 服务：连接用 Paperclip 的 Assistant MCP，行为写在技能里；定时汇报复用 Hermes cron。
- 备份：调用两个项目自带的备份能力，只做编排。
- 前端：使用 Paperclip UI，不开发看板。

## 5. 必须自研的部分及理由

运行时只有 Hermes 和 Paperclip。委派、汇报、验收分别由 Assistant MCP、Hermes 的技能和 QA Reviewer 代理完成。自研部分只在部署、修改配置和迁移时运行：

| 模块 | 职责 | 为什么现有能力不能替代 |
|---|---|---|
| `pagentos apply` | 把 `paperclip/` 和数据目录的 `pagentos.yaml` 幂等地同步到 Paperclip：实验开关、公司、代理、托管指令、项目和 worktree 策略、网关 key 的 secret；报告指令被人改过的情况 | Paperclip 的公司导出/导入不适合维护配置：导出时删掉值为 false 的字段（包括 `dangerouslyBypassApprovalsAndSandbox: false`，缺省时 Codex 绕过沙箱）；重复导入不更新已有对象；命令行导入不绑定 secret；实验开关和本地仓库路径不在导出包里（ADR-0008 的事实 4） |
| `pagentos hermes-config` | 把 MCP 连接（OAuth 范围、设备码登录、排除的工具）和技能目录合并进 Hermes 的 `config.yaml`，保留备份和注释，可以重复运行 | `hermes mcp add` 没有设置 OAuth 范围、登录方式和排除工具的参数，而且添加时就要连接服务器 |
| `pagentos board-login` | 获取实例管理员的 board key，供 `apply` 在 authenticated 模式下使用 | Paperclip CLI 的 `auth login` 需要 Node 24，开发机的宿主机运行不了（ADR-0007） |
| `pagentos backup / restore / drill` 与 `scripts/paperclip-db.mjs` | 把 Paperclip 数据库、实例文件、仓库、`pagentos.yaml` 和 `hermes backup` 合成一份带校验和的备份；恢复到新数据目录；演练 | Paperclip 没有恢复命令（只有 `@paperclipai/db` 的 `runDatabaseRestore` 函数）；`db:backup` 命令在数据库端口偏移时会备份另一个实例；需要把两个项目的备份编排成一次迁移 |
| `scripts/setup.sh`、`scripts/paperclip.sh`、`scripts/docker-setup.sh` | 新机器上按顺序部署和配置，只在需要人确认的地方停下；管理宿主机安装的 Paperclip | 两个项目各有安装方式，要按依赖顺序串起来；Paperclip 自己遇到端口被占用会悄悄换端口 |
| Hermes 技能 `paperclip-work`、代理指令 `paperclip/agents/*/AGENTS.md` | 规定 Hermes 怎么写任务、怎么依据记录汇报；Codex 怎么交付并挂上评审阶段；QA Reviewer 怎么验收 | 是两个系统原生的扩展机制（技能、托管指令），本身不是代码 |

这些模块都不保存业务状态：任务、运行、评审决定在 Paperclip；对话和记忆在 Hermes；代理配置以本仓库为准。

## 6. 当前无法可靠实现（已知限制）

| 限制 | 影响 | 处理 |
|---|---|---|
| 验收是 LLM 判断 | QA Reviewer 可能判断错 | 通过评论必须写出命令、退出码和输出摘要；用户审阅后再合并；误判不可接受时恢复确定性检查（ADR-0008） |
| 交给 QA 时 Paperclip 常常不唤醒 QA Reviewer | 任务停在 `in_review`，没有人在运行 | Codex Engineer 转到 `in_review` 时安排 10 分钟后的 monitor，到时间唤醒当前负责人；上游问题见 [#43](https://github.com/GGGxie/PAgentOS/issues/43) |
| 执行者能修改自己任务的执行策略 | Codex 可以不挂、删掉评审阶段，或直接设为 `done` | Hermes 把没有 QA 通过记录的 `done` 报告为"没有经过 QA"；硬隔离放到 Phase 2（[#27](https://github.com/GGGxie/PAgentOS/issues/27)） |
| Codex 在沙箱里不能提交 | 改动在用户提交之前只存在 worktree 里，worktree 不在备份里 | 用户审阅后自己提交；backup 列出还有改动的 worktree |
| 推送通知 | Hermes 不能被动收到完成事件 | Phase 1 拉取；Phase 2 评估插件或 WebSocket 转发（[#29](https://github.com/GGGxie/PAgentOS/issues/29)） |
| `idempotencyKey` 只保留 7 天 | 7 天后同一请求可能重复建任务 | Hermes 只在超时重试时沿用同一个 `requestId`，重试发生在几分钟内；48 小时内同名、未完成的任务另有 Paperclip 原生的去重（[#30](https://github.com/GGGxie/PAgentOS/issues/30)） |
| 服务器在 Agent 完成后、上报前崩溃 | 至少一次（at-least-once）执行，任务可能被重跑一次 | Paperclip 原生行为；QA Reviewer 只读，重复验收结果不变 |
| Codex 订阅模式没有美元成本 | 成本指标只能标记 `unavailable` | 当前用公司网关，费用由网关计量；记录 token 与运行时长 |

## 7. 实测补充

源码调研之外，在真实服务器上确认、并据此调整了实现的行为（Paperclip 2026.1117.0）：

| 日期 | 发现 | 处理 |
|---|---|---|
| 2026-11-27 | 新建代理先进入 `paused / verifying`，Paperclip 运行 harness 检查（Codex 会实际调用一次）；检查失败后自动验证暂停，代理不可分配任务 | 模型能访问后重新运行 `bin/pagentos apply`，它会调用 `POST /api/agents/:id/lifecycle/retry` |
| 2026-11-27 | npm 11 默认跳过依赖安装脚本，内嵌 PostgreSQL 需要 `hydrate-symlinks.js` | `scripts/paperclip.sh install` 显式执行该脚本（已审阅：只在包内建相对符号链接） |
| 2026-12-01 | `onboard --yes` 不带 `--bind` 时把 local_trusted 写进 `config.json`；运行时环境变量 `PAPERCLIP_DEPLOYMENT_MODE` 优先 | `scripts/paperclip.sh` 设置环境变量，并把模式、地址和端口写进实例配置 |
| 2026-12-01 | Assistant MCP：动态注册、设备码授权、浏览器同意、令牌（15 分钟，有刷新令牌，刷新后轮换）；`tools/list` 37 个工具；没有 `paperclip:configure` 时 `paperclip_update_agent` 被拒 | 连接配置见 `hermes/config.yaml`；需要 configure 的工具不注册给模型 |
| 2026-12-01 | `PATCH /agents/:id` 默认合并 `adapterConfig`，`replaceAdapterConfig: true` 才整体替换，null 不能删除字段；改适配器配置会重新触发 harness 检查 | `apply` 只在有差异时整体替换 |
| 2026-12-01 | 恢复到另一个路径后，托管指令被报告为外部模式；切回 managed 后内容从修订记录恢复 | `apply` 自动切回 managed |
| 2026-12-01 | `paperclipai db:backup` 只读配置里的数据库端口，端口偏移时备份另一个实例的数据库 | `backup` 调用 `runDatabaseBackup`，端口从 `postmaster.pid` 读取 |
| 2026-12-01 | Codex workspace-write 沙箱里，linked worktree 的 `.git` 不可写，`git add` 和 `git commit` 报 `index.lock: Operation not permitted`（macOS 上的 `codex sandbox`；Codex 0.162.0-alpha，2026-12-02 在固定的 0.160.0 上结果相同） | 代理不提交，改动留在 worktree 里 |
| 2026-12-02 | 首次 `onboard --yes` 按 quickstart 配置（local_trusted）启动，不生成 bootstrap CEO 邀请，日志里没有邀请地址；authenticated + private 下，浏览器注册后可以直接认领管理员（`POST /api/bootstrap/claim`） | `setup.sh` 只提示在浏览器里注册并认领 |
| 2026-12-24 | 用脚本化的 codex 替身（`tests/fake_codex.py`，不调用模型）按代理指令走评审流程：任务在项目仓库的 worktree 里执行（分支 `agent/<编号>-<slug>`，目录在 `worktreeParentDir` 下）；Codex Engineer 的运行令牌能给自己的任务挂上评审阶段；转到 `in_review` 后任务改派给 QA，QA 在同一个 worktree 里看到未提交的改动；QA 退回后 Codex Engineer 再次被唤醒；QA 的 `done` 让阶段通过（`executionState.lastDecisionOutcome` 为 `approved`），主分支不变。转到 `in_review` 和退回都会取消发出请求的那次运行（`issue_reassigned`）。2026.1117.0 与 2026.1221.0 结果相同 | 集成测试 `tests/test_live_flow.py` |
| 2026-12-24 | 交给 QA 时 Paperclip 几乎每次都不唤醒 QA Reviewer：QA 的唤醒在 Codex Engineer 那次被取消的运行释放环境租约之前被评估，记为 `skipped`（"The previous execution has not released its environment lease"），租约几毫秒后释放，之后没有任何机制再唤醒 QA。34 次交接中只有 1 次正常唤醒（2026.1117.0、2026.1214.0、2026.1221.0 都一样）。界面上的 Retry 返回 `stale`；人的评论能唤醒 QA；`executionPolicy.monitor` 到时间会唤醒当前负责人（`issue_monitor_due`） | Codex Engineer 转到 `in_review` 时安排 10 分钟后的 monitor（[#43](https://github.com/GGGxie/PAgentOS/issues/43)） |
| 2026-12-24 | 固定的 Codex 0.160.0 和 2026.12 版本 Paperclip 带的 0.170.0、0.177.4 在 `codex sandbox`（workspace-write）里：worktree 里写文件可以，`git add`、`git commit` 退出码 128；写 `/Users/Shared` 被拒绝，写临时目录可以 | 结论不变：代理不能提交 |
| 2026-12-29 | 官方镜像 2026.1117.0 设 `USER_UID` 为宿主机用户（开发机 1206）时启动失败：`/app/node_modules` 属于镜像里原来的 node（uid 1000），入口脚本只改 node 的 uid，不改 `/app`；服务器启动时在内嵌 PostgreSQL 的库目录里创建 `libcrypto.so.1`、`libssl.so.1`（`packages/db/src/embedded-postgres-native.ts`），报 `EACCES` 后退出。2026.1221.0 的入口脚本和这段代码相同 | `deploy/docker/pagentos-entrypoint.sh` 先以 root 创建这两个链接，再运行镜像的入口；compose 和 `scripts/it-instance.py` 共用（[#34](https://github.com/GGGxie/PAgentOS/issues/34)） |
| 2026-12-29 | 开发机上用临时克隆和临时数据目录走 `scripts/setup.sh --skip-hermes`（Docker 部署）：Docker 默认 seccomp 下容器里的 bubblewrap 报 `No permissions to create a new namespace`，检查失败；启用方案 A（`seccomp=unconfined`）后检查通过；认领管理员、board-login、apply 完成，再次运行时各步跳过，apply 只重试 harness 检查；集成测试 3 个通过 | ADR-0007 的判断成立；正式部署前由用户选方案 A 或 B |
| 2026-12-29 | 最新版 Hermes v1.1.2 装不进开发机：lockfile 只支持 Python 3.14，Pillow 13.0.0 和 pillow-heif 1.9.0 的 Linux 预编译包要求 glibc 2.28（`manylinux_2_28`），CentOS 7 是 2.17，`uv sync --frozen` 改为从源码编译，缺少头文件而失败 | 开发机上的 Hermes 怎么升级，见 [#37](https://github.com/GGGxie/PAgentOS/issues/37) |
| 2026-12-29 | 开发机（CentOS 7，Docker）上用 `tests/test_live_flow.py` 跑 6 次评审流程（2026.1117.0）：12 次交给 QA 中 3 次没有唤醒 QA，都由 monitor 唤醒（测试里 monitor 在 20 秒后到期）；macOS 上是 34 次中 33 次 | monitor 兜底不变（[#43](https://github.com/GGGxie/PAgentOS/issues/43)） |
| 2026-12-31 | 开发机正式部署上的真实运行（[#17](https://github.com/GGGxie/PAgentOS/issues/17)）：任务指派给 paused 的代理时，Paperclip 马上把它设为 `blocked`，并留系统评论 "the original assignee is not invokable … the board must choose the next action"；恢复代理不会唤醒它，人的评论会。同一个 `requestId` 重放 `paperclip_create_task` 返回原来的任务（编号和 `createdAt` 相同），返回的是第一次调用时的内容（状态 `todo`），不是当前状态。评审通过后 `executionState.changesRequestedCount` 清零。Codex Engineer 的 3 次真实交接，QA 都在交接时被唤醒 | `paperclip-work` 技能：汇报前重读任务；有过 "Changes requested:" 评论时说明退回过几次 |
| 2026-12-31 | 官方镜像 2026.1117.0 的实例目录里没有 `config.json` 和 `.env`：配置来自环境变量（`PAPERCLIP_CONFIG` 指向 `/paperclip/instances/default/config.json`，文件存在时服务器会读），签名密钥来自 compose 的 `paperclip.env`，内嵌 PostgreSQL 在 `<实例>/db`。镜像里没有 `pg_dump`，服务器的自动备份用 JavaScript 引擎，格式与 `runDatabaseBackup` 相同。镜像里的 `@paperclipai/db` 是源码（`src/*.ts`，没有 `dist`），`node --import tsx` 能加载它的 `runDatabaseBackup`、`runDatabaseRestore`。docker-compose 1.18 能接管预先用 `docker volume create` 建好的同名数据卷 | `backup` / `drill` / `restore` 在镜像里运行 `scripts/paperclip-db.mjs`；恢复时不把 `config.json` 解进数据卷（[#42](https://github.com/GGGxie/PAgentOS/issues/42)） |
| 2026-12-31 | Linux 宿主机安装（Debian 13 容器，glibc 2.41，`scripts/paperclip.sh install` / `start`）：宿主机实例的 `.env` 只有 `PAPERCLIP_AGENT_JWT_SECRET` 和 `PAPERCLIP_TOOL_ACTION_SIGNING_SECRET`，Better Auth 用 `BETTER_AUTH_SECRET ?? PAPERCLIP_AGENT_JWT_SECRET`（`server/src/auth/better-auth.ts`）。board key 存在数据库里，换部署恢复后旧 key 仍然有效。代理有网关 secret 时，Paperclip 按当前实例目录给它选 `CODEX_HOME`，apply 改写适配器配置后跟着新实例变。环境里的 `PAPERCLIP_CONFIG` 优先于 `PAPERCLIP_HOME`，`NODE_VERSION`（node 镜像设成不带 v 的 `24.22.3`）会让 `install-node.sh` 下载 404 | 两种部署之间的恢复（[#42](https://github.com/GGGxie/PAgentOS/issues/42)）；`paperclip.sh` 清掉 `PAPERCLIP_CONFIG`，`install-node.sh` 改读 `PAGENTOS_NODE_VERSION` |
