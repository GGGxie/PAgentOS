# 架构（Phase 1）

本文描述当前实现的系统。决策理由见 [ADR-0008](adr/0008-twin-and-work-tool.md)，上游能力调研见 [capability-gap.md](capability-gap.md)。

## 1. 组件与职责

```text
用户（飞书 / Hermes CLI）
  │
  ▼
Hermes Agent（default profile，用户的数字分身）
  · 对话、记忆、偏好；判断哪些事交给 Paperclip；写任务、向用户汇报
  · 技能 paperclip-work（hermes/skills/），规定怎么建任务、怎么依据记录汇报
  │  Assistant MCP：/mcp/paperclip，OAuth 设备码登录，以用户本人的身份操作
  │  权限 paperclip:read + paperclip:write，没有 paperclip:configure
  ▼
Paperclip（用户的工作工具，任务的唯一事实源）
  · 公司、项目、任务、评论、文档、运行记录
  · 分配即唤醒、执行锁、重试、重启恢复、评审阶段（executionPolicy）
  ├── Codex Engineer  codex_local（legacy runner，CLI 引擎，workspace-write 沙箱）
  │     在任务的 git worktree 里改代码（不提交：沙箱不允许写 .git）；做完后给任务挂上 QA 评审阶段，转到 in_review，
  │     同时安排 10 分钟后的检查（monitor）
  └── QA Reviewer     codex_local（同样的沙箱）
        评审阶段的参与者：在同一个 worktree 里运行验收命令、检查受保护路径，通过或退回

本仓库（配置仓库，不参与运行）
  · paperclip/：期望配置，bin/pagentos apply 幂等地同步到 Paperclip
  · hermes/：连接配置片段和技能，bin/pagentos hermes-config 合并进 Hermes
  · scripts/setup.sh：一键部署；bin/pagentos backup / restore / drill：迁移
```

运行时只有 Hermes 和 Paperclip 两个系统。`bin/pagentos` 只在用户部署、修改配置或迁移时运行，不在任务流程里。

Phase 1 不部署 LiteLLM、Langfuse、OpenTelemetry。Codex Engineer 和 QA Reviewer 通过公司提供的模型网关调用模型（key 是 Paperclip secret），Hermes 使用用户自己的模型配置。

## 2. 主流程

```mermaid
sequenceDiagram
    actor U as 用户
    participant H as Hermes
    participant PC as Paperclip
    participant C as Codex Engineer
    participant Q as QA Reviewer

    U->>H: 检查项目、找 Bug、交给 Codex
    H->>H: 读代码、跑测试、写目标、验收标准和验收命令
    H->>PC: paperclip_create_task（指派给 C，requestId 去重）
    PC->>C: 唤醒（issue_assigned），创建 git worktree
    C->>C: 修改代码、运行验收命令（改动留在 worktree，不提交）
    C->>PC: PATCH executionPolicy：review 阶段，参与者 Q，maxReviewRounds 2
    C->>PC: PATCH status=in_review + 交付说明 + 10 分钟后的 monitor
    PC->>Q: 唤醒（execution_review_requested）
    Note over PC,Q: 这次唤醒常常被跳过（#43），monitor 到时间再唤醒 QA（issue_monitor_due）
    Q->>Q: 检查改动与受保护路径，运行验收命令
    alt 全部满足
        Q->>PC: PATCH status=done + "Approved: 命令、退出码、输出摘要"
    else 有不满足的
        Q->>PC: PATCH status=in_progress + "Changes requested: 原因"
        PC->>C: 唤醒，按原因修改后再交付
        Note over PC: 用完 maxReviewRounds 后交给用户决定
    end
    U->>H: 任务怎么样了？
    H->>PC: paperclip_read_task、评论、交付物
    H-->>U: 依据 Paperclip 的记录汇报；没有 QA 的通过记录就不说"验收通过"
```

## 3. 状态归属

| 内容 | 权威位置 | 怎么复现或迁移 |
|---|---|---|
| 个人记忆、偏好、对话、技能、定时任务 | Hermes（`~/.hermes`） | `hermes backup` / `hermes import`（`bin/pagentos backup --hermes` 一起打包） |
| 任务、评论、文档、运行记录、评审决定 | Paperclip 数据库 | `bin/pagentos backup` / `restore` |
| 代理的配置和指令、实验开关、公司、公开项目 | 本仓库 `paperclip/` | `bin/pagentos apply`；Paperclip 里的改动会被覆盖回仓库版本并报告 |
| 私有项目、模型网关地址（不含 key） | 数据目录的 `pagentos.yaml` | 随备份迁移 |
| 网关 key | Paperclip 公司 secret（用实例的 secret 主密钥加密） | 随备份迁移（主密钥在实例文件里） |
| 代码与分支 | 数据目录的 `repos/`；代理的改动在 `worktrees/` 下任务的 worktree 里，提交前只存在那里 | `repos/` 随备份迁移；worktree 不迁移，backup 列出还有改动的 worktree，迁移前先提交或合并要保留的改动 |
| 本机凭证：board key、Paperclip 地址 | 仓库的 `.runtime/pagentos.env`（权限 600，不进版本库） | 不迁移，新机器上重新 `board-login` |
| Hermes 的 MCP 令牌 | `~/.hermes/mcp-tokens/` | 随 `hermes backup` 迁移，或在新机器上重新 `hermes mcp login` |
| 安装产物：Node、Paperclip 依赖 | `.runtime/toolchain`、`deploy/paperclip/node_modules` | 按 lockfile 重装 |

本仓库是公开的，不保存任何任务数据、凭证、备份或 Hermes 记忆。

## 4. 关键设计点

**配置声明化。** `bin/pagentos apply` 先读取 Paperclip 的当前状态，只写有差异的部分，重复运行不产生变化：打开实验开关（`enableIsolatedWorkspaces`、`enablePublicMcp`）；创建或收敛公司、代理（`runner: legacy`、`engine: cli`、`dangerouslyBypassApprovalsAndSandbox: false`）、托管指令、项目和 worktree 策略；网关 key 只在提供 key 文件时写入或轮换。代理指令以仓库为准：上次 apply 之后在 Paperclip 里被改过的指令会被覆盖，并在输出的 `drift` 里报告。机器相关的值（codex 路径、仓库路径、worktree 目录、网关）来自数据目录，不来自仓库。没有使用 Paperclip 的公司导出/导入，原因见 ADR-0008 的事实 4。

**Hermes 以用户本人的身份操作。** Assistant MCP 的令牌属于用户，Paperclip 记录的操作者是用户。连接只申请读写权限，需要 `paperclip:configure` 的工具也不注册给模型，所以 Hermes 不能修改代理、指令、项目和技能。建任务时带 `requestId`，超时重试不会重复建任务。

**验收由 QA Reviewer 完成。** Paperclip 没有项目级的默认评审策略，评审阶段写在被审任务的 `executionPolicy` 上。Codex Engineer 的指令要求它在交付时自己挂上评审阶段（参与者 QA Reviewer，`maxReviewRounds` 为 2），再转到 `in_review`；之后只有当前评审者能推进任务。转到 `in_review` 的同一个请求里还要安排一次 10 分钟后的检查（`executionPolicy.monitor`）：Paperclip 在交接时常常不唤醒 QA Reviewer，到时间任务还没结束，monitor 会唤醒当前负责人（[#43](https://github.com/GGGxie/PAgentOS/issues/43)）。QA Reviewer 在同一个 worktree 里运行验收命令，通过评论必须写出每条命令、退出码和输出摘要。这是 LLM 判断，不是机制保证，见 [security.md](security.md)"已知缺口"。

**汇报只依据记录。** `paperclip-work` 技能规定：只有 `done` 且有 QA Reviewer 的通过记录（评审决定为 approved 或 "Approved:" 评论）才能说"验收通过"；`done` 但没有通过记录时，明确告诉用户这个任务没有经过 QA。

**没有合并路径。** Paperclip 不推送；Codex 的沙箱只能写 worktree 的文件，不能写 `.git`，所以也不能提交（在 macOS 上用 `codex sandbox` 实测，Codex 0.162.0-alpha 于 2026-12-01，固定的 0.160.0 于 2026-12-02：在 linked worktree 里改文件可以，`git add` 和 `git commit` 报 `index.lock: Operation not permitted`）；测试仓库没有远端；QA Reviewer 按指令只读。改动留在 worktree 里，由用户审阅后自己提交和合并。

**数据可迁移。** `bin/pagentos backup` 把 Paperclip 数据库、实例文件（含 secret 主密钥和托管指令）、`repos/`、`pagentos.yaml` 和可选的 `hermes backup` 写进一个权限 700 的目录，附带校验和与数据量；`drill` 把数据库恢复到临时的 PostgreSQL 并比对数据量，不碰运行中的实例；`restore` 只写入还不存在的东西，之后 `apply` 把路径绑定到新机器。

## 5. 失败处理

| 场景 | 处理方 | 行为 |
|---|---|---|
| Codex 运行失败、超时 | Paperclip | 运行标记 `failed` / `timed_out`，瞬时错误自动重试；Hermes 从任务和运行记录里转述错误 |
| 验收不通过 | QA Reviewer → Paperclip | 退回 Codex；用完 `maxReviewRounds` 后交给用户 |
| 交接时 Paperclip 没有唤醒 QA Reviewer | Codex Engineer 的指令 → Paperclip | Codex 转到 `in_review` 时安排的 monitor 在 10 分钟后唤醒 QA；任务 `done` 后 monitor 自动清除（[#43](https://github.com/GGGxie/PAgentOS/issues/43)） |
| Codex 没有挂评审阶段就把任务设为 `done` | Hermes 的技能 | 汇报为"没有经过 QA"，不说验收通过 |
| 用户取消 | Hermes → Paperclip | 用户明确要求时 `paperclip_update_task` 改为 `cancelled`，Paperclip 取消活动运行 |
| Paperclip 重启 | Paperclip | 没有进程的运行标记 `process_lost` 并最多重试一次；终态任务不会再执行 |
| Hermes 重复建任务 | Paperclip | 同一个 `requestId` 返回同一个任务 |
| MCP 令牌过期或被吊销 | Hermes | 工具调用失败；技能提示用户运行 `hermes mcp login paperclip --flow device` |
| 代理配置被人在 Paperclip 里改了 | `apply` | 下次 apply 覆盖回仓库版本，并报告 `drift` |
| `apply` 中途失败 | `apply` | 已经写入的部分保留；修正后重新运行，从当前状态继续收敛 |
| 备份期间有代理运行或任务变化 | `backup` | 有运行在排队、进行或等待自动重试时拒绝备份；写备份期间数据量变化时删除这份备份并报错 |

## 6. 部署拓扑

单台机器，所有机器都是 authenticated 模式，状态在数据目录（默认 `~/pagentos-data`）：

- Mac：宿主机安装（`scripts/paperclip.sh`），Paperclip 实例在数据目录的 `paperclip/`，只监听 `127.0.0.1`。
- Linux 开发机：Docker Compose（[ADR-0007](adr/0007-container-deployment.md)），Paperclip 在官方镜像里，数据库等在 Docker 数据卷；仓库、worktree 和 codex 在数据目录，按相同路径挂进容器。Hermes 也用官方镜像在容器里运行（`deploy/hermes`，host 网络，`~/.hermes` 挂进容器），命令行是 `bin/hermes`（[#52](https://github.com/GGGxie/PAgentOS/issues/52)）。

| 路径（宿主机安装） | 内容 |
|---|---|
| `~/pagentos-data/paperclip/instances/pagentos/` | Paperclip 实例：配置、内嵌 PostgreSQL、secret 主密钥、托管指令、附件、运行日志、自动备份 |
| `~/pagentos-data/repos/`、`worktrees/` | 项目的仓库；每个任务的 git worktree（分支 `agent/<任务编号>-<slug>`） |
| `~/pagentos-data/bin/codex`、`codex-home/` | 固定版本的 Codex；不用网关时 Codex 的独立登录 |
| `~/pagentos-data/pagentos.yaml` | 私有项目和模型网关（不含 key） |
| `.runtime/toolchain/node`、`deploy/paperclip/node_modules` | Node 24.22.3、`paperclipai@2026.1117.0` |
| `.runtime/pagentos.env` | 本机的 Paperclip 地址、board key、公司 ID、数据目录（权限 600） |

Paperclip 默认端口 3100。Assistant MCP 的地址绑定在 `PAPERCLIP_PUBLIC_URL`（`http://localhost:3100`）上，`bin/pagentos` 用 `http://127.0.0.1:3100` 访问 API。部署步骤见 [deployment.md](deployment.md)。
