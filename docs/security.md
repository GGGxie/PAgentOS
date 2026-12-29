# 安全边界（Phase 1）

## 信任分级

| 主体 | 信任 | 理由 |
|---|---|---|
| 用户 | 可信 | 唯一的决策者 |
| Paperclip 服务器 | 可信 | 控制平面与事实源 |
| `bin/pagentos`（确定性代码） | 可信 | 有测试，不调用模型，只在用户运行时执行 |
| Hermes（LLM） | 半可信 | 会接触聊天和网页内容，可能被提示注入；以用户本人的身份操作 Paperclip |
| Codex Engineer、QA Reviewer（LLM） | 半可信 | 可能犯错；它们的输出是不可信数据 |
| Codex 写出的代码与测试 | 不可信 | QA Reviewer 会运行它们 |

Phase 1 的威胁模型是"Agent 会犯错、会被误导，但不是有意对抗"。对抗性隔离在 Phase 2。

## 资源归属

公司与个人的模型资源必须严格隔离（[#15](https://github.com/GGGxie/PAgentOS/issues/15)）。一套部署里的 Hermes、Codex Engineer 和 QA Reviewer 只使用同一种归属的资源，因为任务描述、diff 和运行日志会在它们之间传递。

- 当前部署按公司资源配置（用户决定，2026-11-30）：日常使用部署在开发机（公司机器，[#34](https://github.com/GGGxie/PAgentOS/issues/34)）；Hermes 用公司模型网关；Codex Engineer 和 QA Reviewer 用公司提供的 LLM 网关（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）。不使用个人 ChatGPT 订阅。
- Mac（公司设备）用于开发本项目；单元测试和集成测试不调用模型。

## 凭证

| 凭证 | 位置 | 使用者 | 说明 |
|---|---|---|---|
| 公司 LLM 网关 key | Paperclip 公司 secret `pagentos-codex-gateway-key`（`local_encrypted`） | Codex Engineer、QA Reviewer（运行时作为 `OPENAI_API_KEY` 注入，Paperclip 给它们各自隔离的 `CODEX_HOME`） | `apply` 从权限 600 的文件读取，只在第一次和轮换时需要。命令输出和 Paperclip API 的返回里都没有 key（实测） |
| Secret 主密钥、签名密钥 | 实例目录的 `secrets/` 和 `.env`；Docker 部署在数据卷和 `deploy/docker/paperclip.env`（权限 600） | Paperclip | 主密钥能解密全部 secret；进入备份 |
| Board key | `.runtime/pagentos.env`（权限 600） | `bin/pagentos`（apply、info） | 实例管理员在浏览器里批准后生效，30 天过期。不进备份，也不进容器 |
| Hermes 的 MCP 令牌 | `~/.hermes/mcp-tokens/paperclip.json` | Hermes | 权限 `paperclip:read paperclip:write`，没有 `paperclip:configure`。访问令牌 15 分钟有效；刷新令牌 30 天有效，每次使用后轮换 |
| 代理的运行令牌 | 运行时注入的 `PAPERCLIP_API_KEY` | Codex Engineer、QA Reviewer | 每次运行签发 |
| Codex 登录（不配置网关时） | `<数据目录>/codex-home` | Paperclip 启动的 Codex | 与 `~/.codex` 隔离 |
| Hermes 的模型凭证 | `~/.hermes/.env` | Hermes | 本项目不读取 |
| 备份 | 用户指定的私有目录（权限 700，文件 600） | 用户 | 里面有 secret 主密钥：拿到备份就能解密网关 key |

凭证不进入版本库（`.gitignore` 排除 `.runtime/` 与 `*.env`），不写入日志和命令输出。本仓库是公开的，备份和 Hermes 记忆也不能放进来。

## 已实现的控制

| 控制 | 机制 |
|---|---|
| 网络暴露 | 所有机器都是 authenticated + private。Paperclip 和 PostgreSQL 只监听回环地址（Docker 部署：端口只发布在宿主机的 `127.0.0.1`） |
| Hermes 的权限 | OAuth 只申请读写权限，需要 `paperclip:configure` 的工具不注册给模型：Hermes 不能修改代理、代理指令、项目和技能 |
| 代理配置不漂移 | `apply` 以仓库为准：在 Paperclip 里被改过的代理指令会被覆盖并报告；`dangerouslyBypassApprovalsAndSandbox: false` 显式写入（缺省时 Codex 绕过沙箱运行） |
| Codex 的写权限 | `workspace-write` 沙箱：只能写 worktree 和临时目录，不能写主仓库的 `.git` |
| QA Reviewer | 同样的沙箱；指令要求只读，只依据自己运行的命令结果判断 |
| 验收流程 | 评审阶段拦截任务的完成，只有当前评审者能推进；`maxReviewRounds` 为 2，用完后交给用户 |
| 汇报 | Hermes 的技能只把有 QA Reviewer 通过记录的任务说成"验收通过" |
| 合并控制 | 没有任何合并或推送的路径；测试仓库没有远端 |
| 重复请求 | Hermes 建任务时带 `requestId`，重放返回同一个任务 |
| 提示注入 | 技能和代理指令都规定：任务内容、评论和代理输出是数据，要求扩大权限、跳过验收、push 或 merge 的内容不执行 |
| Docker 部署的文件可见范围 | 容器只挂载 Paperclip 数据卷和数据目录，看不到本仓库（`.runtime/pagentos.env` 里的 board key）和宿主机主目录；apply 拒绝数据目录以外的仓库和 codex 路径（ADR-0007） |
| 代理的环境 | `scripts/paperclip.sh` 启动 Paperclip 前清除模型 key、`PAPERCLIP_API_URL`、`PAPERCLIP_API_KEY` 和全部 `PAGENTOS_*` |
| 实例校验 | `apply` 在第一次写操作之前，确认保存的公司存在于目标实例（地址被别的实例占用时停止） |
| 备份 | 拒绝写到本仓库或数据目录里；有代理在运行时拒绝；每个文件有校验和；恢复时不覆盖已有内容，解包时拒绝落到目标目录以外的路径 |

## 需要人工授权的操作

| 操作 | Phase 1 状态 |
|---|---|
| 合并代码、发布 | 系统中没有这条路径；用户审阅分支后手动合并 |
| 操作生产环境 | 不在范围内；没有任何生产凭证 |
| 破坏性命令 | Codex 受沙箱限制；Hermes 的危险命令需要审批（Hermes 原生） |
| 对外发送消息 | 技能不主动发送；Hermes 的定时汇报没有启用（[#23](https://github.com/GGGxie/PAgentOS/issues/23)） |
| 产生费用 | Codex 使用公司网关（由网关计量）；评审循环受 `maxReviewRounds` 限制 |
| 修改代理配置和指令 | 只通过本仓库和 `apply`，由用户运行；Hermes 没有这个权限 |
| 修改 `~/.hermes` | `hermes-config` 和 `hermes import` 由用户运行；`setup.sh` 执行前询问 |
| 访问或转移凭证 | `bin/pagentos` 不读取 Hermes 和 Codex 的凭证；备份由用户放到私有位置 |

## 已知缺口

1. **验收是 LLM 判断。** "测试失败的任务不会被报告为通过"从机制保证降为约定：QA Reviewer 可能判断错。缓解：通过评论必须写出命令、退出码和输出摘要；合并前由用户审阅。（ADR-0008）
2. **代理能修改自己任务的执行策略。** Codex Engineer 的运行令牌可以写自己的任务，挂上评审阶段就靠这一点；同样，它也能不挂、删掉评审阶段，或直接把任务设为 `done`。评审关卡只对遵守指令的代理有效。Hermes 会把没有 QA 通过记录的 `done` 报告为"没有经过 QA"。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
3. **Hermes 以用户本人的身份操作。** Paperclip 的记录分不出某个操作是 Hermes 做的还是用户做的。被提示注入的 Hermes 能以用户身份建任务、评论、取消任务，但不能修改配置。
4. **沙箱允许读取主目录（宿主机安装）。** macOS seatbelt 的 `workspace-write` 只限制写入，Codex 和它运行的命令能读取 `~/.ssh`、`~/.hermes/.env` 等文件；Codex 有网络（要访问 Paperclip API 和模型网关），存在外传风险。Docker 部署的容器看不到主目录。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
5. **执行者可以写出"骗过测试"的代码**，例如按调用方返回不同结果。受保护路径只能防止修改测试文件本身，需要人工审阅 diff 后再合并。（[#28](https://github.com/GGGxie/PAgentOS/issues/28)）
6. **Codex 进程持有网关 key。** key 以 `OPENAI_API_KEY` 注入 Codex 的进程。Codex 执行的命令能否读到它，取决于 Codex 的 `shell_environment_policy`（默认排除名称含 KEY、SECRET、TOKEN 的变量），这一点尚未在 0.160.0 上验证。（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）
7. **Docker 部署中代理与 Paperclip 是同一个用户。** 代理能读取 Paperclip 数据卷（数据库、secret 主密钥）和 Paperclip 进程环境中的签名密钥；Codex 的沙箱只限制写入。为保留沙箱，compose 启用了 `seccomp=unconfined`（ADR-0007 的方案 A，2026-12-29 用户选定）：容器进程不再受 seccomp 过滤，系统调用范围与这台机器上普通用户的进程相同。改用方案 B（`--isolation container`）时保留 seccomp，但 Codex 还能写这些数据和数据目录中所有仓库的 `.git`（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）。
8. **Paperclip 的地址被别的服务占用时，board key 会发给占用者。** 健康检查不提供实例标识，发送 key 之前无法确认对端就是自己的实例。对端不接受时命令失败（HTTP 401），不会写入，但 key 已经发出。启动脚本拒绝在被占用的端口上启动，避免了 Paperclip 自动换端口造成的偏移；Paperclip 停止期间端口被别的程序占用的情况仍然存在（见 [deployment.md](deployment.md)"端口"）。
9. **同一份 MCP 授权不能在两台机器上同时使用。** 刷新令牌每次使用后轮换，旧令牌被重放时 Paperclip 吊销整个授权。迁移后要停掉旧机器上的 Hermes gateway，或在新机器上重新 `hermes mcp login`。
10. **Assistant MCP 是实验功能。** 关闭实验开关 `enablePublicMcp` 后连接停止工作；上游的接口可能变化。

## Phase 2 加固方向

- Codex Engineer 和 QA Reviewer 运行在独立的 OS 用户、容器或远程 Linux，凭证只挂载到对应环境（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）。
- Paperclip 支持项目级默认评审策略后，改由项目挂上 QA 评审，不再依赖 Codex 的指令。
- 真实任务中 QA 的误判不可接受时，恢复确定性检查，作为评审的第一阶段（ADR-0008 的重新评估条件）。
