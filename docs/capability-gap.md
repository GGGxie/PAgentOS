# Capability Gap Analysis（Phase 0）

调研日期：2026-11-27。结论以源码和本机实测为准；未能在源码或实测中确认的内容标记为 **UNVERIFIED**。

> 2026-12-01 更新：[ADR-0008](adr/0008-twin-and-work-tool.md) 去掉了集成层 `pagent`。Hermes 改用 §4.1 的方案 A（Assistant MCP），验收改由 Paperclip 里的 QA Reviewer 代理完成。第 3、4 节保留 Phase 0 的调研记录，其中提到的 `pagent` 命令已经删除；当前必须自研的部分见第 5 节。

## 1. 调研对象与版本

| 组件 | 调研版本 | 本机状态 | 许可证 | 证据 |
|---|---|---|---|---|
| Paperclip | `v2026.1117.0`（npm `paperclipai@2026.1117.0`，server 源码版本 0.3.1） | 未安装 → 本项目内安装 | MIT | `gh api repos/paperclipai/paperclip/releases`；`npm view paperclipai dist-tags` |
| Hermes Agent | 最新 `v0.23.4`；本机 `v0.17.0`（+674 commits，2026-06-25） | 已安装，default profile，gateway 运行中（飞书） | MIT | `hermes --version`；`git describe` |
| LiteLLM | 稳定版 `v1.111.0`，LTS `1.108.19` | 未安装（Phase 2） | MIT + `litellm/enterprise/` 商业许可 | GitHub releases、PyPI |
| Codex CLI | 本机 `0.162.0-alpha.17.2`（VS Code 扩展内置，不在 PATH） | ChatGPT 登录 | Apache-2.0 | `codex --version`；`codex login status` |
| Claude Code | 本机 `2.1.270`（VS Code 扩展内置） | Phase 2 | 专有 | `claude --version` |
| Node.js | 本机 `23.11.0`；项目内安装 `24.22.3` | Paperclip 要求 `>=24.11.0` | MIT | `paperclip/package.json` engines；`cli/src/commands/doctor.ts` |
| addyosmani/agent-skills | `0.6.18` | 作为研发流程参考 | MIT | GitHub releases |

参考项目（不进入 Phase 1 运行时）：openai/symphony `v0.0.3`（Apache-2.0）、openclaw/acpx `0.23.0`（MIT，Paperclip 内嵌 0.22.0）、cc-switch `v4.0.43`（MIT）、Langfuse `v4.88.0`（MIT core + ee）、vercel-labs/skills `1.9.1`（MIT）、Agent-Skills-for-Context-Engineering `v2.3.0`（MIT）。

证据引用格式：`paperclip:路径:行号` 指 `paperclipai/paperclip@v2026.1117.0`；`hermes17:` 指本机 Hermes v0.17.0；`hermes23:` 指 `v0.23.4`。

## 2. 分类说明

- **Native**：上游原生支持，直接使用。
- **Configuration**：配置即可实现。
- **Integration**：需要少量集成代码（本项目 `pagent`）。
- **Custom**：必须自研。
- **Unsupported**：当前无法可靠实现。

## 3. Phase 1 需求逐项分析

| # | 需求 | 分类 | 实现方式 | 依据 |
|---|---|---|---|---|
| 1 | Hermes 创建任务 | Integration | Hermes 用 terminal 工具调用 `pagent delegate`，后者调用 `POST /api/companies/:id/issues` | `paperclip:server/src/routes/issues.ts:12817`；`paperclip:packages/shared/src/validators/issue.ts:773-900` |
| 2 | 查询任务列表和状态 | Native + Integration | `GET /api/companies/:id/issues`、`GET /api/issues/:id`；`pagent list/status` 只做字段归一化 | `paperclip:server/src/routes/issues.ts:8754, 9770` |
| 3 | 为任务设置验收标准 | Unsupported（无一级字段）→ Integration | 顶层 issue 没有 acceptance 字段（只有 `POST /issues/:id/children` 支持 `acceptanceCriteria`）。验收标准写入 description，机器可执行部分写入 issue 文档 `acceptance` | `paperclip:server/src/services/issues.ts:2222-2236`；文档 API `PUT /api/issues/:id/documents/:key` |
| 4 | Paperclip 调度 Codex | Native + Configuration | `codex_local` 适配器；分配即唤醒（`wakeOnAssignment` 默认开启）。需配置 `runner: legacy`、`engine: cli`、`dangerouslyBypassApprovalsAndSandbox: false`、`command` 绝对路径 | `paperclip:server/src/services/issue-assignment-wakeup.ts:46-51`；`paperclip:packages/adapters/codex-local/src/index.ts:20-41`；`paperclip:server/src/services/agent-runner-selection.ts:187-262` |
| 5 | Codex 独立工作区 | Configuration | 实验开关 `enableIsolatedWorkspaces` + 项目 `executionWorkspacePolicy`（`isolated_workspace` + `git_worktree`）。默认关闭 | `paperclip:server/src/services/execution-workspace-policy.ts:159-166`；`paperclip:server/src/services/workspace-runtime.ts:3509-3534` |
| 6 | 真实运行日志 | Native | `GET /api/issues/:id/runs`、`GET /api/heartbeat-runs/:id`、`GET /api/heartbeat-runs/:id/log`（NDJSON） | `paperclip:server/src/routes/agents.ts:7088-7800`；`paperclip:server/src/services/run-log-store.ts` |
| 7 | 交付结果（代码差异、测试证据） | Custom | Paperclip 记录评论/文档/工作产物，但不会生成 diff 和独立测试结果。由验收器在工作区内计算 diff 并运行测试，写入 `verification` 文档 | `paperclip:packages/shared/src/validators/work-product.ts`；Paperclip 无 diff/测试执行能力（源码检索未发现） |
| 8 | 测试失败不能标记验收通过 | Native 机制 + Custom 验收器 | `executionPolicy.stages[type=review]` 拦截执行者的 `done`，转给评审者；评审者是 `process` 适配器运行的确定性脚本 | `paperclip:server/src/services/issue-execution-policy.ts:622-631, 802-909, 982-984`；`paperclip:docs/guides/execution-policy.md` |
| 9 | 任务失败、超时、取消 | Native + Integration | 运行状态 `failed/timed_out/cancelled` 与 `errorCode`；适配器 `timeoutSec`；`PATCH status=cancelled` 会取消活动运行。`pagent report` 归一化 | `paperclip:packages/shared/src/constants.ts:940-949`；`paperclip:server/src/routes/issues.ts:14793-14817` |
| 10 | 重启后恢复任务状态 | Native | 状态在内嵌 PostgreSQL；启动时 `recoverActiveExecutions` 把无进程的运行标记为 `process_lost` 并最多重试一次；终态 issue 上排队的运行会被取消 | `paperclip:server/src/services/heartbeat/recovery.ts:2664-2730`；`paperclip:server/src/services/run-dispatch/domain/policy.ts:623-636` |
| 11 | 重复事件不重复建任务 | Native + Integration | `idempotencyKey`（唯一索引，保留 7 天，重放返回 `deduplicated: true` 且不再唤醒）；`pagent` 负责确定性生成 key | `paperclip:packages/db/src/schema/issue_create_idempotency_keys.ts`；`paperclip:server/src/services/issues.ts:10283-10373` |
| 12 | 关联任务与 Agent Run | Native | `heartbeat_runs.issue_id` + `issues.executionRunId`；`/issues/:id/runs` 聚合 | `paperclip:packages/db/src/schema/heartbeat_runs.ts`；`paperclip:server/src/services/activity.ts:446-515` |
| 13 | 未经授权不合并代码 | Native + Configuration | Paperclip 源码有禁止 push 的检查脚本，无 merge 路由；Codex 沙箱为 `workspace-write`；测试仓库无远端 | `paperclip:scripts/check-no-git-push.mjs:8-10`；`paperclip:packages/adapters/codex-local/src/server/codex-args.ts:47-51` |
| 14 | Hermes 获知任务完成/失败 | Integration（轮询） | Phase 1 由 Hermes 按需调用 `pagent report`；可选 Hermes cron 定时轮询。推送见 §4.4 | `hermes17:cron/scheduler.py`；Paperclip 无通用出站 webhook |
| 15 | Hermes 基于真实证据汇报 | Integration | `pagent report` 输出结构化证据并标注 `unavailable`；Skill 规定只能依据证据汇报 | 本项目实现 |
| 16 | 使用 Paperclip 原生界面 | Native | `http://127.0.0.1:3100` | Paperclip README |

## 4. 重点问题结论

### 4.1 Hermes 如何操作 Paperclip API

| 方案 | 分类 | 结论 | 依据 |
|---|---|---|---|
| A. Paperclip 内置 Assistant MCP（`/mcp/paperclip`，OAuth） | Configuration | 不适合 Phase 1：需要 `authenticated` 部署模式、实验开关 `enablePublicMcp`、`PAPERCLIP_PUBLIC_URL`；没有运行日志工具。**2026-12-01 改为选用**：所有机器改为 authenticated 模式，实验开关由 `apply` 打开（ADR-0008） | `paperclip:server/src/routes/public-mcp.ts:84-96`；`paperclip:doc/public-mcp.md:10-37` |
| B. `@paperclipai/mcp-server`（stdio） | Configuration | 可用但不选：需要 Node ≥24.11；没有运行/日志/取消专用工具，只能用 `paperclipApiRequest` 通配接口（等同把任意 `/api` 写权限交给 LLM）；验收、证据、幂等 key 都要靠 LLM 拼 JSON | `paperclip:packages/mcp-server/src/tools.ts:515-520, 678-688`；`npm view @paperclipai/mcp-server@2026.1117.0 engines` |
| C. Paperclip 官方 `paperclip-task-bridge` Skill（Node 脚本 + `task_bridge` key） | Native | 模式可借鉴，功能不足：`task_bridge` key 不能读运行记录，无法满足"真实运行日志" | `paperclip:packages/adapters/hermes/skills/paperclip-task-bridge/SKILL.md`；`paperclip:server/src/services/authorization.ts:1504-1572` |
| D. Hermes Skill + `pagent` CLI（terminal 工具调用） | Integration | Phase 0 选用，2026-12-01 被 ADR-0008 取代。沿用方案 C 的模式，但把幂等、验收规格、证据汇总放进有测试的确定性代码；使用独立的 Paperclip 代理身份（standard key） | ADR-0002 |

Hermes v0.17.0 已具备所需机制：Skills（agentskills.io 格式）、`skills.external_dirs`、Profile 隔离（`hermes -p`）、`chat -q` 非交互模式、cron。无需升级（`hermes17:tools/skills_tool.py:28-42`；`hermes17:hermes_cli/profiles.py:39-66`；`hermes17:cli.py:15422`）。

### 4.2 Paperclip 外部 Agent Adapters

原生适配器：`codex_local`、`claude_local`、`hermes_local`、`hermes_gateway`、`cursor_local`、`cursor_cloud`、`gemini_local`、`grok_local`、`kimi_local`、`opencode_local`、`pi_local`、`openclaw_gateway`、`process`、`http`（`paperclip:packages/adapters/*`、`paperclip:docs/adapters/`）。

需要注意的默认行为：

- **macOS 上新建 Codex 代理会被自动转换为 `paperclip_runner`**（Rust runner + `codex app-server`），该路径忽略 `command`，并拒绝 `dangerouslyBypassApprovalsAndSandbox: false`。创建时必须传 `runner: "legacy"`（`paperclip:server/src/services/agent-runner-selection.ts:342-345`）。
- **CLI 引擎默认 `--dangerously-bypass-approvals-and-sandbox`**（`DEFAULT_CODEX_LOCAL_BYPASS_APPROVALS_AND_SANDBOX = true`），必须显式关闭（`paperclip:packages/adapters/codex-local/src/index.ts:20`）。
- **默认 ACP 引擎在运行时要求 Node ≥24.11**（`paperclip:packages/adapters/codex-local/src/server/acp.ts:55, 508`）。本项目显式使用 `engine: "cli"`。
- Kiro 没有 Paperclip 适配器。Phase 2 可评估 `process` 适配器包装 `kiro-cli`；Kiro 的计费 FAQ 限制通过第三方 harness 使用订阅（来源：[Kiro billing FAQ](https://kiro.dev/docs/billing/related-questions)），需单独确认。

### 4.3 任务、执行、审批、事件接口

- 任务：`POST/GET /api/companies/:id/issues`、`GET/PATCH /api/issues/:id`、评论 `/api/issues/:id/comments`（`clientRequestId` 去重）、文档 `PUT /api/issues/:id/documents/:key`（带修订历史与作者）、工作产物 `/api/issues/:id/work-products`。
- 状态：`backlog, todo, in_progress, in_review, done, blocked, cancelled`。没有转移矩阵，只有条件守卫（`paperclip:server/src/services/issues.ts:380-401`）。
- 执行：`/api/issues/:id/runs`、`/api/heartbeat-runs/:id`、`/log`、`/events`、`POST /api/heartbeat-runs/:id/cancel`（仅 board）。运行状态：`queued, scheduled_retry, running, succeeded, interrupted, failed, cancelled, timed_out`。
- 审批：`/api/companies/:id/approvals`，类型只覆盖雇佣、CEO 战略、预算超额、board 审批等治理对象，不覆盖任务完成。任务完成的人工/代理把关用 `executionPolicy.stages`（review/approval）或 `requiredQualityReview`（仅人工）。
- 事件：WebSocket `GET /api/companies/:id/events/ws`（进程内事件，无重放）；插件事件总线（需要自写插件）；内置 MCP Events（仅 HTTPS 公网回调，最长 24 小时订阅）。**没有通用出站 webhook**（`paperclip:server/src/realtime/live-events-ws.ts`；`paperclip:server/src/services/public-mcp/event-webhooks.ts:7-18`）。

### 4.4 Hermes 如何获知完成与失败

| 方式 | 分类 | Phase | 说明 |
|---|---|---|---|
| 用户询问时调用 `pagent report` | Integration | 1 | 以 Paperclip 为唯一事实源，按需读取 |
| Hermes cron 定时调用 `pagent report`，无变化时回复 `[SILENT]` | Configuration | 1.x | v0.17.0 支持；cron 由 default profile 的 gateway 驱动，会改动用户主 profile，需用户确认 |
| Paperclip WebSocket → 本地转发器 → Hermes webhook | Custom | 2 | WebSocket 无重放，只能作为"提前检查"的提示 |
| Paperclip 插件订阅 `issue.updated` → 签名 POST 到 Hermes webhook | Custom | 2 | 需要自写 TypeScript 插件 |
| 内置 MCP Events | Unsupported（本地） | — | 回调必须是公网 HTTPS，且 Hermes ≥0.23 才能校验 Standard Webhooks 签名 |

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
| Codex（ChatGPT 登录） | 原生 OAuth，`$CODEX_HOME/auth.json` | 可得（`turn.completed.usage`） | **unavailable**（适配器固定 `costUsd: null`；订阅不产生美元成本） | `paperclip:packages/adapters/codex-local/src/server/parse.ts:58-70`；`execute.ts:1391` |
| Codex（API key） | `OPENAI_API_KEY` | 可得 | Paperclip 只对 5 个模型估价 | `paperclip:server/src/services/codex-pricing.ts:18-33` |
| Claude Code | 订阅 OAuth / API key / `ANTHROPIC_AUTH_TOKEN` | 可得 | `total_cost_usd` 是按标价估算，订阅下不是账单 | [Claude Code headless 文档](https://code.claude.com/docs/en/headless) |
| Hermes | 用户自配 provider（本机为 `custom:oneapi`） | Hermes insights | 依 provider | `hermes insights --help` |

Paperclip 的 Codex 适配器把 `auth.json` 以**符号链接**方式放入受管 CODEX_HOME，并可能把缓存中的新 token 覆盖回源文件（`PAPERCLIP_CODEX_AUTH_CACHE=false` 可关闭）。与 VS Code 扩展共用 `~/.codex` 会共享同一条 refresh token 链，存在 `refresh_token_reused` 风险（`paperclip:packages/adapters/codex-local/src/server/codex-home.ts:784`；`codex-auth-cache.ts:555`）。因此本项目使用独立的 `CODEX_HOME`。

### 4.7 持久化、网络、部署要求

| 组件 | 持久化 | 网络 | 部署 |
|---|---|---|---|
| Paperclip | 内嵌 PostgreSQL 18.1（`<PAPERCLIP_HOME>/instances/<id>/db`，端口 54329）；运行日志为本地 NDJSON；每小时自动备份 | `local_trusted` 只允许回环地址，`127.0.0.1:3100` | Node ≥24.11；`paperclipai run`；无需 Docker |
| Hermes | `~/.hermes`（SQLite、记忆、技能、cron） | gateway webhook 默认 `0.0.0.0:8644`（未启用） | 已安装 |
| Codex | `$CODEX_HOME`（会话、登录） | 访问 OpenAI | 使用 Paperclip 依赖中固定的 0.160.0（ADR-0004 修订记录） |
| LiteLLM（Phase 2） | PostgreSQL（预算/key 必需） | 默认 `0.0.0.0:4000` | `uv tool install 'litellm[proxy]==<pinned>'` |
| Langfuse（Phase 4） | PostgreSQL + ClickHouse + Redis + S3 | — | Docker Compose / Helm |

`local_trusted` 模式下，任何不带 token 的本机请求都被视为实例管理员（`paperclip:server/src/middleware/auth.ts:217-232`）。这意味着同一 OS 用户下的 Codex 可以绕过评审关卡。见 [security.md](security.md)。

### 4.8 可进一步减少自研代码的现成功能

- 任务状态机、评审回路、轮次上限与升级：直接使用 `executionPolicy`，不自建状态机。
- 幂等创建：使用 `idempotencyKey`，不自建去重数据库。
- 运行日志、重试、重启恢复：全部由 Paperclip 负责，`pagent` 不持久化任何任务状态。
- 防篡改：使用文档修订记录中的作者字段（`createdByAgentId/createdByUserId`），不自建签名机制（`paperclip:packages/db/src/schema/document_revisions.ts:18-20`）。
- 工作区隔离与清理：使用 Paperclip git worktree 策略；清理默认非强制，脏工作区会保留（`paperclip:server/src/services/execution-workspaces.ts:2659-2680`）。
- Hermes 侧不写插件和 MCP 服务，只提供 Skill；定时汇报复用 Hermes cron。
- 前端：使用 Paperclip UI，不开发看板。

## 5. 必须自研的部分及理由

2026-12-01（ADR-0008）起，运行时只有 Hermes 和 Paperclip。委派、汇报、验收分别由 Assistant MCP、Hermes 的技能和 QA Reviewer 代理完成，`pagent` 的运行时代码全部删除。剩下的自研部分只在部署、修改配置和迁移时运行：

| 模块 | 职责 | 为什么现有能力不能替代 |
|---|---|---|
| `pagentos apply` | 把 `paperclip/` 和数据目录的 `pagentos.yaml` 幂等地同步到 Paperclip：实验开关、公司、代理、托管指令、项目和 worktree 策略、网关 key 的 secret；报告指令被人改过的情况 | Paperclip 的公司导出/导入不适合维护配置：导出时删掉值为 false 的字段（包括 `dangerouslyBypassApprovalsAndSandbox: false`，缺省时 Codex 绕过沙箱）；重复导入不更新已有对象；命令行导入不绑定 secret；实验开关和本地仓库路径不在导出包里（ADR-0008 的事实 4） |
| `pagentos hermes-config` | 把 MCP 连接（OAuth 范围、设备码登录、排除的工具）和技能目录合并进 Hermes 的 `config.yaml`，保留备份，可以重复运行 | `hermes mcp add` 没有设置 OAuth 范围、登录方式和排除工具的参数，而且添加时就要连接服务器 |
| `pagentos board-login` | 获取实例管理员的 board key，供 `apply` 在 authenticated 模式下使用 | Paperclip CLI 的 `auth login` 需要 Node 24，开发机的宿主机运行不了（ADR-0007） |
| `pagentos backup / restore / drill` 与 `scripts/paperclip-db.mjs` | 把 Paperclip 数据库、实例文件、仓库、`pagentos.yaml` 和 `hermes backup` 合成一份带校验和的备份；恢复到新数据目录；演练 | Paperclip 没有恢复命令（只有 `@paperclipai/db` 的 `runDatabaseRestore` 函数）；`db:backup` 命令在数据库端口偏移时会备份另一个实例；需要把两个项目的备份编排成一次迁移 |
| `scripts/setup.sh` | 新机器上按顺序部署和配置，只在需要人确认的地方停下 | 两个项目各有安装方式，要按依赖顺序串起来 |
| Hermes 技能 `paperclip-work`、代理指令 `paperclip/agents/*/AGENTS.md` | 规定 Hermes 怎么写任务、怎么依据记录汇报；Codex 怎么交付并挂上评审阶段；QA Reviewer 怎么验收 | 是两个系统原生的扩展机制（技能、托管指令），本身不是代码 |

这些模块都不保存业务状态：任务、运行、评审决定在 Paperclip；对话和记忆在 Hermes；代理配置以本仓库为准。

## 6. 当前无法可靠实现（Phase 1 已知限制）

| 限制 | 影响 | 处理 |
|---|---|---|
| `local_trusted` 下本机进程可隐式获得 board 权限，执行者可修改 `executionPolicy` 绕过评审 | 评审关卡只对"遵守指令"的 Agent 有效，不是安全边界 | 2026-12-01 起所有机器用 `authenticated` 模式，隐式 board 权限不再存在；执行者仍能修改自己任务的执行策略（[security.md](security.md) 已知缺口 2）；硬隔离（独立 OS 用户/容器/远程 Linux）放到 Phase 2 |
| Codex 订阅模式没有美元成本 | 成本指标只能标记 `unavailable` | 记录 token 与运行时长 |
| 推送通知 | Hermes 不能被动收到完成事件 | Phase 1 轮询；Phase 2 评估插件或 WebSocket 转发 |
| `idempotencyKey` 只保留 7 天 | 7 天后同一请求可能重复建任务 | Hermes 只在超时重试时沿用同一个 `requestId`，重试发生在几分钟内；文档说明（[#30](https://github.com/GGGxie/PAgentOS/issues/30)） |
| 服务器在 Agent 完成后、上报前崩溃 | 至少一次（at-least-once）执行，任务可能被重跑一次 | Paperclip 原生行为；验收器幂等 |
| ~~Codex CLI 版本号 `0.162.0-alpha.17.2` 无法被适配器解析~~ | 已规避：改用 Paperclip 固定的 0.160.0（[#26](https://github.com/GGGxie/PAgentOS/issues/26)） | — |

## 7. 实测补充（2026-11-27，本机 Paperclip 2026.1117.0）

源码调研之外，以下行为在真实服务器上确认，并据此调整了实现：

| 发现 | 影响 | 处理 |
|---|---|---|
| 新建代理先进入 `paused / verifying`，Paperclip 运行 harness 检查（Codex 会实际调用一次）；检查失败（未登录）后自动验证暂停，代理不可分配任务 | Codex 登录前无法委派 | 登录后重新运行 `bin/pagentos apply`（当时是 `pagent bootstrap`），它会调用 `POST /api/agents/:id/lifecycle/retry` |
| 代理 key 在心跳运行之外可以创建任务、写文档、读取运行记录，但不能 `PATCH` 任务或评论（403 "Cross-issue writes need a run"） | 不能采用 backlog → todo 两步委派；代理 key 不能取消任务 | `delegate` 直接以 `todo` 创建；`cancel` 使用 board key |
| 代理 key 不能设置 `responsibleUserId`（422），但 Paperclip 会从 key 的创建者推导（`local-board`） | 评审轮次用尽后的人工升级可用 | 不再发送该字段 |
| `GET /api/issues/:id/runs` 的条目字段为 `runId`（不是 `id`），并带 `logBytes` | 报告需要兼容 | `report.py` 已处理 |
| 执行者提交 `done` 后，Paperclip 以 `issue_reassigned` 取消执行者自己的运行 | 运行记录显示 `cancelled`，属正常交接 | 报告中加 `note` 说明 |
| `GET /api/cli-auth/me` 返回 board 用户 `local-board` | bootstrap 用于确定负责人 | — |
| npm 11 默认跳过依赖安装脚本，内嵌 PostgreSQL 需要 `hydrate-symlinks.js` | 未执行时数据库无法启动（已审阅脚本：只在包内建相对符号链接） | `scripts/paperclip.sh install` 显式执行该脚本 |
