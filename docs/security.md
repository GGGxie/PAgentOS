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

- 当前部署按公司资源配置（用户决定，2026-11-30）：日常使用部署在开发机（公司机器，[#34](https://github.com/GGGxie/PAgentOS/issues/34)）；Hermes 用公司模型网关（`custom:oneapi`）；Codex Engineer 用公司提供的 LLM 网关（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）。不使用个人 ChatGPT 订阅。
- Mac（公司设备）只用于开发本项目；单元测试和模拟流水线不调用模型。

## 凭证

| 凭证 | 位置 | 使用者 | 说明 |
|---|---|---|---|
| 公司 LLM 网关 key | Paperclip 公司 secret `pagent-codex-gateway-key`（`local_encrypted`，主密钥在实例目录 `secrets/`） | Codex Engineer（运行时作为 `OPENAI_API_KEY` 注入） | bootstrap 从权限 600 的文件读取，只在首次和轮换时需要；源文件、命令输出和 Paperclip API 返回中都没有 key（实测） |
| Codex ChatGPT 登录（不配置网关时） | `.runtime/codex-home/auth.json` | Paperclip 启动的 Codex | 独立登录，与 `~/.codex` 隔离；Paperclip 以符号链接放入受管 CODEX_HOME |
| Hermes 代理 key（standard） | `.runtime/pagent.env` | `pagent` 读写操作 | 心跳外只能创建任务、写文档、读取；不能修改任务或评论 |
| Board key | `.runtime/pagent.env` | `pagent cancel`；authenticated 模式下的 `pagent bootstrap` | 以用户身份操作，30 天过期。authenticated 模式下由 `pagent board-login` 获取：实例管理员在浏览器里批准后生效 |
| 验收器运行令牌 | 运行时注入的 `PAPERCLIP_API_KEY` | `pagent verify` | 每次运行签发；不会传给验收命令 |
| Paperclip JWT 密钥 | `.runtime/paperclip/instances/pagentos/.env` | Paperclip | onboard 生成 |
| Paperclip 签名密钥（Docker 部署） | `deploy/docker/paperclip.env`（权限 600） | Paperclip 容器 | `docker-setup.sh` 生成一次；容器里文件被 tmpfs 遮住，但值在 Paperclip 进程环境中 |
| Hermes 模型凭证 | `~/.hermes/.env` | Hermes | 本项目不读取；创建 profile 时由 Hermes 自身复制 |

凭证不进入版本库（`.gitignore` 排除 `.runtime/` 与 `*.env`），不写入日志；`pagent bootstrap` 的输出不包含 key。

## 已实现的控制

| 控制 | 机制 |
|---|---|
| 网络暴露 | Paperclip 与 PostgreSQL 只监听回环地址；`local_trusted` 拒绝非回环绑定。Docker 部署：端口只发布在宿主机 `127.0.0.1`，`authenticated` + `private` |
| Docker 部署的文件可见范围 | 容器只挂载 PAgentOS 代码（只读）、uv 的 Python（只读）和数据目录（可写）；`.runtime` 和 `deploy/docker` 被空的只读 tmpfs 遮住；宿主机主目录不可见。bootstrap 拒绝数据目录以外的仓库、worktree 和 Codex 路径（ADR-0007） |
| Codex 写权限 | `workspace-write` 沙箱：只能写 worktree 与临时目录（实测写用户主目录被拒绝） |
| 不可信代码执行 | 验收命令在 `codex sandbox` 中运行：禁网、只写工作区、`HOME` 为临时目录、清除 `PAPERCLIP_*`（单元测试覆盖；macOS 用 seatbelt，Linux 用 bubblewrap，开发机宿主机上实测） |
| 验收不可绕过（流程层面） | 评审阶段拦截 `done`；只有当前评审者能推进；验收器只用退出码和受保护路径决定 |
| 验收规格防篡改 | 验收器要求 `acceptance` 文档的每个修订都由任务创建者写入 |
| 证据可信 | `pagent report` 要求 `verification` 文档由验收器代理写入、执行状态为已批准，才判定 `accepted` |
| 工作区约束 | 验收器只接受 `PAGENT_WORKTREE_ROOT` 下的 git 工作区 |
| 合并控制 | 没有任何合并/推送路径；测试仓库没有远端 |
| 重复与重放 | 幂等 key；验收器检查自己是否为当前评审者 |
| 成本上限 | `maxReviewRounds`（默认 2）限制 Codex ↔ 验收器循环；用尽后转交用户 |
| 提示注入 | Skill 规定任务内容与代理输出是数据；Hermes 只能通过 pagent 的固定命令操作 |
| 实例校验 | bootstrap 在第一次写操作、发送已保存的 key 之前，确认配置中的公司存在于目标实例（地址被别的实例占用时停止） |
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
6. **Paperclip 地址被别的服务占用时，key 会发给占用者。** Paperclip 的健康检查不提供实例标识，pagent 无法在发送 key 之前确认对端就是配置的实例。对端不接受时命令失败（HTTP 401），不会写入，但 key 已经发出。启动脚本拒绝在被占用的端口上启动，避免了 Paperclip 自动换端口造成的偏移；Paperclip 停止期间端口被别的程序占用的情况仍然存在（见 [deployment.md](deployment.md)"端口"）。
7. **多人共用的机器上不能用 `local_trusted`。** 这种模式下，同一台机器上任何用户访问回环端口都等同 board。开发机用 Docker 部署，运行在 `authenticated` 模式（ADR-0007）；`scripts/paperclip.sh` 的宿主机安装仍是 `local_trusted`，只适合单人使用的机器。
8. **Codex 进程持有网关 key。** key 以 `OPENAI_API_KEY` 注入 Codex Engineer 的进程。Codex 执行的命令能否读到它，取决于 Codex 的 `shell_environment_policy`（默认排除名称含 KEY、SECRET、TOKEN 的变量），这一点尚未在 0.160.0 上验证。验收器和其他代理拿不到这个 key。（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）
9. **Docker 部署中代理与 Paperclip 是同一个用户。** 代理能读取 Paperclip 数据卷（数据库、secret 主密钥）和 Paperclip 进程环境中的签名密钥。Codex 沙箱只限制写入。容器里的沙箱启动不了、改用 `--isolation container` 时，Codex 还能写这些数据和数据目录中所有仓库的 `.git`，验收命令不在沙箱里运行、可以联网；为保留沙箱而启用 `seccomp=unconfined` 时，容器进程不再受 seccomp 过滤（ADR-0007 的方案 A、B；[#27](https://github.com/GGGxie/PAgentOS/issues/27)）。

## Phase 2 加固方向

- Paperclip 切换 `authenticated` 模式；Hermes 改用 `task_bridge` key 或内置 Assistant MCP（OAuth）。
- Codex 与验收器运行在独立 OS 用户、容器或远程 Linux，凭证只挂载到对应环境。
- 受保护路径扩展为"受保护的验收脚本目录"，由验收器从可信副本运行。
