# ADR-0008：Hermes 是数字分身，Paperclip 是工作工具；配置可复现，数据可迁移

- 状态：Accepted
- 日期：2026-12-01
- 取代：ADR-0002、ADR-0003
- Issue：[#41](https://github.com/GGGxie/PAgentOS/issues/41)

## 决策背景

用户确定的原则：系统尽量简约、职责单一。Hermes 是数字分身，负责记忆、偏好和对话；Paperclip 是工作工具，负责任务、执行和验收。两者之间不需要第三个系统。

用户的要求：

- 新机器拉取本仓库后，一条命令复现整套配置，包括 Paperclip 里的代理。
- 换机器时，任务历史、代理指令、代码分支和 Hermes 记忆能一起迁移。

2026-12-01 调研的事实（Paperclip v2026.1117.0，Hermes v0.23.5）：

1. **Paperclip 内置 Assistant MCP。** 端点 `/mcp/paperclip`，直连时提供 37 个工具（建任务、读任务、评论、读文档等），用 OAuth 授权（动态注册、PKCE、设备码），以用户本人的身份操作。前提是 authenticated 模式、实验开关 `enablePublicMcp`（存在数据库里，可以用 `PATCH /api/instance/settings/experimental` 设置）和 `PAPERCLIP_PUBLIC_URL`（本机回环地址允许用 HTTP）。权限分 `paperclip:read`、`paperclip:write`、`paperclip:configure` 三档，加上 `offline_access` 才发刷新令牌；访问令牌 15 分钟有效，刷新令牌 30 天有效、每次使用后轮换，旧令牌被重放时整个授权被吊销（`doc/public-mcp.md`、`server/src/services/public-mcp/oauth.ts`）。这些工具都不能设置任务的评审策略。
2. **Hermes v0.23.5 的 MCP 客户端支持 OAuth。** `mcp_servers.<名称>` 下可以写 `auth: oauth`、`oauth.flow: device`、`oauth.scope`；令牌保存在 profile 的 `mcp-tokens/` 里并自动刷新。工具注册为 `mcp__<服务器>__<工具>`，由模型在推理中自行选择（v1.1.0 默认通过 `tool_search` / `tool_call` 使用）。`skills.external_dirs` 可以原位加载仓库里的技能目录。
3. **评审阶段的参与者可以是任意代理。** Paperclip 运维 Skill 规定，跨代理评审写在被审任务的 `executionPolicy.stages[]` 上，由执行者写入后把任务转到 `in_review`（`server/skills/paperclip/references/api-reference.md` 的 "Cross-Agent Review Gates"）。Paperclip 没有项目级或公司级的默认评审策略。
4. **公司导出/导入不适合维护配置**（`server/src/services/company-portability.ts`）：
   - 导出时删掉所有值为 false 的字段，其中包括 `dangerouslyBypassApprovalsAndSandbox: false`；这个字段缺省时 Codex 按 true 运行，也就是绕过沙箱。
   - 重复导入不会更新：默认策略复制出带后缀的新代理；`replace` 每次多建一份工作区，指令改过之后也写不进去。
   - 命令行导入不绑定 secret；实验开关和项目绑定的本地仓库路径不在导出包里。
5. **宿主机安装也能用 authenticated 模式。** 服务器运行时优先使用环境变量 `PAPERCLIP_DEPLOYMENT_MODE`、`HOST`、`PAPERCLIP_PUBLIC_URL`。2026-12-01 在本机实测：只监听 127.0.0.1，等待第一个管理员认领。
6. 开发机的宿主机跑不了 Node 24（ADR-0007），宿主机上的脚本只能用 Python 或 shell。

## 最终选择

1. **去掉集成层的运行时代码。** 删除 `pagent delegate/list/status/report/cancel/verify`、Hermes 在 Paperclip 里的代理身份和 key、`pagent-delegate` Skill。
2. **Hermes 直接通过 Assistant MCP 使用 Paperclip。** 连接配置和 Skill 放在 `hermes/`，由 `pagentos hermes-config` 合并进用户的 default profile，这一步由用户运行。只申请 `paperclip:read paperclip:write offline_access`，不申请 `paperclip:configure`，所以分身不能修改代理的配置和指令。
3. **验收由 Paperclip 里的 QA Reviewer 代理完成。** 它和 Codex Engineer 一样是 `codex_local`、`runner: legacy`、不绕过沙箱。Codex Engineer 的托管指令要求：做完后在自己的任务上写入评审阶段（参与者是 QA Reviewer，`maxReviewRounds` 为 2），再把任务转到 `in_review`。QA Reviewer 在同一个 worktree 里运行验收命令、检查受保护路径，通过就把任务转到 `done`，否则转回 `in_progress` 并写明原因；它不修改代码。
4. **配置声明化。** `paperclip/` 下的声明文件由 `pagentos apply` 同步到 Paperclip：实验开关、公司、代理、托管指令、项目和网关 key 的 secret。同步是幂等的，仓库是配置的唯一依据：指令在 Paperclip 里被改过时覆盖回仓库版本，并在输出中报告。不把 Paperclip 导出的内容写回仓库。
5. **数据可迁移。** `pagentos backup`、`restore`、`drill` 编排两个项目自带的备份能力：`paperclipai db:backup`、实例目录里的文件（含 secret 主密钥和托管指令）、数据目录里的仓库、`hermes backup`。恢复之后运行一次 `apply`，把路径改成新机器的。
6. **统一部署形态。** 所有机器都用 authenticated 模式，状态都放在数据目录 `~/pagentos-data`（Paperclip 实例、仓库、worktree、Codex）。可以重建的安装产物（Node、npm 缓存）和本机凭证（board key）放在仓库的 `.runtime/`，不进备份。
7. **一键入口** `scripts/setup.sh`：部署 Paperclip、认领管理员、`apply`、Hermes 配置和 MCP 登录，只在必须由人确认的地方停下。

## 选择原因

- 符合用户的原则：运行时只有 Hermes 和 Paperclip 两个系统，仓库只保存它们的配置和部署脚本。
- 原生能力优先：连接用 Assistant MCP 和 Hermes 的 MCP 客户端，验收用评审阶段，备份用两个项目自带的命令。
- 需要自己写的代码只剩原生能力做不到的两件事：幂等地同步配置（事实 4），以及把几种备份编排成一次迁移。

## 已知限制

- **验收变成 LLM 判断。** "测试失败的任务不会被报告为通过"从机制保证降为约定：QA 可能判断错；Codex 漏挂评审时任务会直接变成 `done`，没有经过验收。缓解措施：QA 的通过评论必须写出命令、退出码和输出摘要；Hermes 的 Skill 只把有 QA 通过记录的任务说成"验收通过"；合并由用户手动完成。
- Assistant MCP 以用户本人的身份操作，Paperclip 记录的操作者是用户，不再是独立的 "Hermes" 身份。
- Assistant MCP 是实验功能；关闭开关后连接停止工作。
- 每台机器第一次部署要在浏览器里确认三次：认领管理员、批准 board key、批准 MCP 连接。
- 两台机器不能同时使用同一份 MCP 令牌，否则刷新令牌被重放，整个授权会被吊销。
- 代理不能提交：Codex 的沙箱不允许写 `.git`（见下面的实现记录），改动留在任务的 worktree 里，由用户审阅后提交和合并。worktree 不在备份里，`backup` 会列出还有改动的 worktree。

## 实现记录（2026-12-01）

实现时发现的事实，以及据此做的调整：

- `paperclipai db:backup` 只读实例配置里的数据库端口。配置的端口被占用时，服务器会把内嵌 PostgreSQL 换到下一个空闲端口，`db:backup` 就会备份另一个实例的数据库（在本机三个临时实例上实测）。所以 `backup` 改为调用它背后的 `runDatabaseBackup`（`scripts/paperclip-db.mjs`），端口从 `postmaster.pid` 读取，并确认它属于本实例。备份固定用 JavaScript 引擎，这样只用本仓库安装的 Node 就能恢复，不需要 psql。
- Codex 的 workspace-write 沙箱不允许写 `.git`：在 linked worktree 里改文件可以，`git add` 和 `git commit` 报 `index.lock: Operation not permitted`（macOS 上的 `codex sandbox`，Codex 0.162.0-alpha 和固定的 0.160.0 结果相同）。Codex Engineer 和 QA Reviewer 的指令改为不提交，QA 检查工作区里的改动。
- Docker 部署的实例在数据卷里，Node 只在容器里，`backup` / `restore` 当时不支持，移到 [#42](https://github.com/GGGxie/PAgentOS/issues/42)。2026-12-31 起支持：同一个数据库脚本在官方镜像里运行（备份用 `docker exec` 进运行中的容器，演练和恢复用一次性容器），镜像里的 `@paperclipai/db` 是源码，由镜像自带的 tsx 加载；实例文件在容器里用 tar 读写；签名密钥来自 `deploy/docker/paperclip.env`，在备份里存成实例的 `.env`。实例仍在数据卷里，没有移进数据目录（决定 6 在 Docker 部署上的例外）。两种部署之间的恢复同日也支持了：恢复到 Docker 部署时不解开 `config.json`，恢复到宿主机安装时按 onboard 的格式写一份；宿主机实例的 `.env` 没有 `BETTER_AUTH_SECRET`（Paperclip 退回用 agent JWT 密钥签登录），恢复到 Docker 部署时沿用这个值。
- drill 不启动 Paperclip 服务器：恢复出来的代理配置指向真实的仓库路径，启动后可能在这些路径上执行任务。
- 2026-12-24 用脚本化的 codex 替身实测评审流程：Codex Engineer 转到 `in_review` 后，Paperclip 几乎每次都不唤醒 QA Reviewer（QA 的唤醒在 Codex 那次被取消的运行释放环境租约之前被评估，被跳过，之后没有重试）。Codex Engineer 的指令改为在同一个请求里安排 10 分钟后的 `executionPolicy.monitor`，到时间 Paperclip 唤醒当前负责人（[#43](https://github.com/GGGxie/PAgentOS/issues/43)）。

## 重新评估的条件

- Paperclip 支持项目级的默认评审策略：改为由项目挂上 QA 评审，不再依赖 Codex 的指令。
- Paperclip 的导出/导入能保留 false 值并按名称更新已有对象：评估用它替代 `apply`。
- 真实任务中 QA 的误判不可接受：恢复确定性检查，作为评审的第一阶段。
- 开发机的 glibc 升级到 2.28 以上：脚本可以改用 Node。
