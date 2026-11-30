# 安全边界（Phase 1）

## 信任分级

| 主体 | 信任 | 理由 |
|---|---|---|
| 用户 | 可信 | 唯一的决策者 |
| Paperclip 服务器 | 可信 | 控制平面与事实源 |
| pagent（确定性代码） | 可信 | 有测试，不调用模型 |
| Hermes（LLM） | 半可信 | 会接触聊天和网页内容，可能被提示注入 |
| Codex | 半可信 | 可能犯错；输出是不可信数据 |
| Codex 写出的代码与测试 | 不可信 | 验收器执行它们 |

Phase 1 的威胁模型是"Agent 会犯错、会被误导，但不是有意对抗"。对抗性隔离在 Phase 2。

## 资源归属

公司与个人的模型资源必须严格隔离（[#15](https://github.com/GGGxie/PAgentOS/issues/15)）。一套 PAgentOS 部署（Hermes profile、Codex 的模型来源、pagent 的源）只使用同一种归属的资源，因为任务描述、diff 和运行日志会在这些组件之间传递。

- 当前部署按公司资源配置（用户决定，2026-11-30）：本机 Mac 是公司设备；Hermes 用公司模型网关（`custom:oneapi`）；Codex Engineer 用公司提供的 LLM 网关（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）。不使用个人 ChatGPT 订阅。
- zhongtai 是公司机器，归属与本部署一致，可以作为源接入，但目前不需要（[#32](https://github.com/GGGxie/PAgentOS/issues/32)）。个人机器上的 Paperclip 不接入。
- pagent 不检查源的归属，这条规则靠人工遵守。

## 凭证

| 凭证 | 位置 | 使用者 | 说明 |
|---|---|---|---|
| 公司 LLM 网关 key | Paperclip 公司 secret `pagent-codex-gateway-key`（`local_encrypted`，主密钥在实例目录 `secrets/`） | Codex Engineer（运行时作为 `OPENAI_API_KEY` 注入） | bootstrap 从权限 600 的文件读取，只在首次和轮换时需要；源文件、命令输出和 Paperclip API 返回中都没有 key（实测） |
| Codex ChatGPT 登录（不配置网关时） | `.runtime/codex-home/auth.json` | Paperclip 启动的 Codex | 独立登录，与 `~/.codex` 隔离；Paperclip 以符号链接放入受管 CODEX_HOME |
| Hermes 代理 key（standard） | `.runtime/pagent.env` | `pagent` 读写操作 | 心跳外只能创建任务、写文档、读取；不能修改任务或评论 |
| Board key | `.runtime/pagent.env` | `pagent cancel`；authenticated 模式下的 `pagent bootstrap` | 以用户身份操作；authenticated 模式下 bootstrap 需要实例管理员的 key |
| 其他实例的上述两个 key | `.runtime/sources/<名称>.env`（600） | `pagent --source <名称>` | 由该实例主机上的 bootstrap 生成，`pagent source add` 导入；传输用的临时文件导入后删除 |
| 验收器运行令牌 | 运行时注入的 `PAPERCLIP_API_KEY` | `pagent verify` | 每次运行签发；不会传给验收命令 |
| Paperclip JWT 密钥 | `.runtime/paperclip/instances/pagentos/.env` | Paperclip | onboard 生成 |
| Hermes 模型凭证 | `~/.hermes/.env` | Hermes | 本项目不读取；创建 profile 时由 Hermes 自身复制 |

凭证不进入版本库（`.gitignore` 排除 `.runtime/` 与 `*.env`），不写入日志；`pagent bootstrap` 的输出不包含 key。

## 已实现的控制

| 控制 | 机制 |
|---|---|
| 网络暴露 | Paperclip 与 PostgreSQL 只监听回环地址；`local_trusted` 拒绝非回环绑定 |
| Codex 写权限 | `workspace-write` 沙箱：只能写 worktree 与临时目录（实测写用户主目录被拒绝） |
| 不可信代码执行 | 验收命令在 `codex sandbox` 中运行：禁网、只写工作区、`HOME` 为临时目录、清除 `PAPERCLIP_*`（单元测试覆盖） |
| 验收不可绕过（流程层面） | 评审阶段拦截 `done`；只有当前评审者能推进；验收器只用退出码和受保护路径决定 |
| 验收规格防篡改 | 验收器要求 `acceptance` 文档的每个修订都由任务创建者写入 |
| 证据可信 | `pagent report` 要求 `verification` 文档由验收器代理写入、执行状态为已批准，才判定 `accepted` |
| 工作区约束 | 验收器只接受 `PAGENT_WORKTREE_ROOT` 下的 git 工作区 |
| 合并控制 | 没有任何合并/推送路径；测试仓库没有远端 |
| 重复与重放 | 幂等 key；验收器检查自己是否为当前评审者 |
| 成本上限 | `maxReviewRounds`（默认 2）限制 Codex ↔ 验收器循环；用尽后转交用户 |
| 提示注入 | Skill 规定任务内容与代理输出是数据；Hermes 只能通过 pagent 的固定命令操作 |
| 实例隔离 | 具名源只读自己的文件，不受环境变量覆盖；未知源报错，不回退到本机实例；bootstrap 在第一次写操作、发送已保存的 key 之前确认源记录的公司存在于目标实例；Skill 禁止 Hermes 自行切换源 |
| 代理环境 | `scripts/paperclip.sh` 启动 Paperclip 前清除 `PAPERCLIP_API_URL`、`PAPERCLIP_API_KEY` 和 `PAGENT_*`：代理拿到的 API 地址只来自 Paperclip 自己，pagent 的 key 不会被代理进程继承 |

## 需要人工授权的操作

| 操作 | Phase 1 状态 |
|---|---|
| 合并代码、发布 | 系统中不存在该路径；用户手动合并 |
| 操作生产环境 | 不在范围内；没有任何生产凭证 |
| 破坏性命令 | Codex 受沙箱限制；Hermes 的危险命令需审批（Hermes 原生） |
| 对外发送消息 | Skill 不发送；Hermes cron 推送未启用 |
| 产生费用 | Codex 使用公司网关（由网关计量）；循环次数受 `maxReviewRounds` 限制 |
| 修改安全策略 | Skill 禁止；技术上未强制（见已知缺口 1） |
| 访问或转移凭证 | pagent 不读取 Hermes/Codex 凭证；创建 Hermes profile 需用户确认 |

## 已知缺口

1. **`local_trusted` 隐式管理员。** 任何不带 token 的本机请求都被视为 board。Codex 沙箱开启了网络（需要访问 Paperclip API），因此 Codex 理论上可以修改执行策略、伪造 board 身份写文档。`pagent report` 能识别"验收证据不是验收器写的"和"没有已批准的评审决定"，但不能阻止。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
2. **沙箱允许读取用户主目录。** macOS seatbelt `workspace-write` 只限制写入，Codex 和验收命令都能读取 `~/.ssh`、`~/.hermes/.env` 等文件；Codex 有网络，存在外传风险。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
3. **执行者可以修改测试以外的行为来"通过"测试**（例如按调用方返回不同结果）。受保护路径只能防止修改测试文件本身。需要人工审阅 diff 后再合并。（[#28](https://github.com/GGGxie/PAgentOS/issues/28)）
4. **Hermes terminal 工具可读取 `.runtime/pagent.env`。** 同一 OS 用户下无法隔离。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
5. **Hermes Kanban dispatcher** 在 default profile 中仍开启（当前看板为空）。`pagentos` profile 由 `setup-profile.sh` 创建时会关闭它。（[#24](https://github.com/GGGxie/PAgentOS/issues/24)）
6. **源地址被别的服务占用时，key 会发给占用者。** Paperclip 的健康检查不提供实例标识，pagent 无法在发送 key 之前确认对端就是记录的实例。对端不接受时命令失败（HTTP 401），不会写入，但 key 已经发出。端口转发和 Paperclip 的自动换端口会造成这种情况（见 [deployment.md](deployment.md)"源地址被其他服务占用"）。（[#31](https://github.com/GGGxie/PAgentOS/issues/31)）
7. **隧道会暴露远程 `local_trusted` 实例的隐式 board 权限。** 经 SSH 隧道或端口转发到达的请求，在远程主机上来自回环地址，被当作 board。本机任何进程（包括有网络的 Codex 沙箱）都可以通过转发端口管理远程实例。远程实例应使用 `authenticated` 模式。
8. **Codex 进程持有网关 key。** key 以 `OPENAI_API_KEY` 注入 Codex Engineer 的进程。Codex 执行的命令能否读到它，取决于 Codex 的 `shell_environment_policy`（默认排除名称含 KEY、SECRET、TOKEN 的变量），这一点尚未在 0.160.0 上验证。验收器和其他代理拿不到这个 key。（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）

## Phase 2 加固方向

- Paperclip 切换 `authenticated` 模式；Hermes 改用 `task_bridge` key 或内置 Assistant MCP（OAuth）。
- Codex 与验收器运行在独立 OS 用户、容器或远程 Linux，凭证只挂载到对应环境。
- 受保护路径扩展为"受保护的验收脚本目录"，由验收器从可信副本运行。
