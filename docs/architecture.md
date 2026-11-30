# 架构（Phase 1）

本文描述当前实现的系统。调研依据见 [capability-gap.md](capability-gap.md)，决策理由见 [adr/](adr/)。

## 1. 组件与职责

```text
用户（飞书 / Hermes CLI）
  │
  ▼
Hermes Agent（default 或 pagentos profile）
  · 理解意图、检查仓库、编写验收标准、向用户汇报
  · 扩展点：Skill `pagent-delegate` + terminal 工具
  │  调用 bin/pagent（只做确定性操作）
  ▼
Integration Layer：pagent（Python，无持久状态）
  · delegate：幂等创建任务 + 验收规格 + 评审策略
  · list / status / report / cancel：读取并归一化 Paperclip 证据
  · verify：作为 Paperclip 的 process 代理执行确定性验收
  · bootstrap：幂等配置 Paperclip 业务对象
  │  REST /api（127.0.0.1:3100）
  ▼
Paperclip（控制平面，唯一任务事实源）
  · Goal / Project / Issue / Run / Document / Comment / Activity
  · 分配即唤醒、执行锁、重试、重启恢复、评审阶段
  ├── Codex Engineer   adapter=codex_local（legacy runner，CLI 引擎，workspace-write 沙箱）
  │     在 git worktree 中修改代码
  └── Acceptance Verifier adapter=process（运行 bin/pagent-verify）
        在同一 worktree 中运行验收命令，写入证据，提交评审决定
```

Phase 1 不部署 LiteLLM、Langfuse、OpenTelemetry。Codex 通过公司提供的 LLM 网关调用模型（key 是 Paperclip secret，见 ADR-0004 修订记录），Hermes 使用用户已有的模型配置。

## 2. 主流程

```mermaid
sequenceDiagram
    actor U as 用户
    participant H as Hermes
    participant P as pagent
    participant PC as Paperclip
    participant C as Codex Engineer
    participant V as Acceptance Verifier

    U->>H: 检查项目、找 Bug、交给 Codex
    H->>H: 读代码、跑测试、写验收标准
    H->>P: pagent delegate --check ... --protect tests/
    P->>PC: POST issues（todo, assignee=C, idempotencyKey, executionPolicy=review(V)）
    P->>PC: PUT documents/acceptance（验收规格）
    PC->>C: wake（issue_assigned），创建 git worktree
    C->>C: 修改代码、运行测试
    C->>PC: PATCH status=done + 评论
    PC->>PC: 评审阶段拦截：in_review，转给 V
    PC->>V: wake（execution_review_requested）
    V->>PC: GET acceptance 文档、heartbeat-context（worktree 路径）
    V->>V: 受保护路径检查、计算 diff、沙箱内运行验收命令
    V->>PC: PUT documents/verification（证据）
    alt 验收通过
        V->>PC: PATCH status=done + 评论 → done
    else 验收失败
        V->>PC: PATCH status=in_progress + 失败原因 → 回到 C
        Note over PC: 达到 maxReviewRounds 后转给负责人（人工）
    end
    U->>H: 任务怎么样了？
    H->>P: pagent report <issue>
    P->>PC: GET issue / runs / run 详情 / 文档 / 评论
    P-->>H: 结构化证据 + outcome（缺失字段标记 unavailable）
    H-->>U: 依据证据汇报（diff、测试结果、失败原因）
```

## 3. 状态所有权

| 对象 | 权威系统 | pagent 的角色 |
|---|---|---|
| 个人记忆、偏好、对话 | Hermes | 不读取、不写入 |
| 目标、项目、任务状态、依赖 | Paperclip | 只通过 API 读写，不缓存；项目按名称实时解析，本地只记录默认项目 |
| Agent 注册、运行记录、日志 | Paperclip | 只读 |
| 验收规格 | Paperclip 文档 `acceptance` | 创建时写入一次；验收器校验作者 |
| 验收证据与结论 | Paperclip 文档 `verification` + 评审决定 | 验收器写入 |
| Codex 会话 | Codex（`$CODEX_HOME`），Paperclip 记录会话 ID | 不接触 |
| 代码与分支 | Git（测试仓库 + Paperclip worktree） | 只读（diff） |
| 部署配置与凭证 | `.runtime/`（不进版本库） | bootstrap 写入 |

pagent 没有数据库。重复请求依靠 Paperclip 的 `idempotencyKey`。

## 4. 关键设计点

**幂等委派。** key = `pagent:v1:` + SHA-256（项目 ID、规范化标题、规范化验收规格）。调用方也可以传 `--request-id`（例如飞书消息 ID）。重复调用返回同一任务，Paperclip 不会重复唤醒（`deduplicated: true`）。

**创建即执行，规格紧随其后。** 任务直接以 `todo` 创建并唤醒执行者，随后写入 `acceptance` 文档。没有采用"先 backlog、写完规格再改 todo"：代理 key 在心跳运行之外不能修改任务（实测 403）。执行者只需要任务描述；验收器在执行者提交后才读取规格，规格缺失时判定不通过。重放同一委派会补写缺失的规格，不会重复唤醒。

**凭证分工。** `pagent` 的日常操作使用 Hermes 代理 key（创建任务、写文档、读取运行记录），任务创建者因此可追溯为 "Hermes"；只有 `pagent cancel` 使用 board key（以用户身份取消）。

**验收在 Paperclip 内部完成。** 执行策略的评审阶段会拦截 Codex 的 `done`，只有验收器能把任务推进到 `done`。验收器只依据验收命令的退出码和受保护路径检查做决定，不使用 LLM。

**验收命令在沙箱中运行。** 被测代码由 Codex 编写，属于不可信代码。验收器通过 `codex sandbox`（macOS seatbelt，`workspace-write`，禁用网络）运行检查，并清除 `PAPERCLIP_*` 环境变量，避免测试代码拿到验收器的运行令牌。

**汇报只用证据。** `pagent report` 计算确定性的 `outcome`：

| outcome | 条件 |
|---|---|
| `accepted` | `done`，执行状态 `completed` 且最后决定为 `approved`，`verification` 文档由验收器写入且结论为 pass |
| `done_unverified` | `done` 但不满足上一条（例如评审策略被删除）；不算验收通过 |
| `verifying` | `in_review` 且当前评审者是验收器 |
| `needs_human` | `in_review` 且当前评审者是人（轮次耗尽后的升级） |
| `changes_requested` | 验收失败，已退回 Codex |
| `running` / `queued` | 有活动运行 / 等待调度 |
| `failed` | 最近一次运行失败或超时，且没有活动运行 |
| `blocked` / `cancelled` | 对应 issue 状态 |

**合并控制。** 系统中没有任何合并或推送代码的路径：Paperclip 不推送，Codex 沙箱不能写主仓库 `.git`，测试仓库没有远端，验收器只读 Git。合并由用户手动完成。

## 5. 失败处理

| 场景 | 处理方 | 行为 |
|---|---|---|
| Codex 运行失败、超时 | Paperclip | 运行标记 `failed`/`timed_out`；瞬时错误自动重试（最多 2 次）；`pagent report` 给出 `errorCode` 和错误信息 |
| 用户取消 | pagent → Paperclip | board key `PATCH status=cancelled`，Paperclip 取消活动运行 |
| 验收失败 | 验收器 → Paperclip | 退回 Codex；超过 `maxReviewRounds` 后交给负责人 |
| 验收器异常退出 | Paperclip | 缺少评论会触发一次重试；仍失败时任务进入 `blocked` |
| Paperclip 重启 | Paperclip | 无进程的运行标记 `process_lost` 并最多重试一次；终态任务不会再执行 |
| 重复委派 | Paperclip | `idempotencyKey` 重放原任务 |
| Paperclip 不可用 | pagent | 读请求有限重试；写请求不盲目重试，返回错误并提示用同一参数重放（幂等） |

## 6. 部署拓扑（Phase 1）

单台机器。开发机用 Docker Compose 部署：Paperclip 在官方镜像里，数据在 Docker 数据卷；仓库、worktree 和 Codex 在宿主机的数据目录，按相同路径挂进容器（[ADR-0007](adr/0007-container-deployment.md)、[#34](https://github.com/GGGxie/PAgentOS/issues/34)）。Mac（开发本项目）用宿主机安装，全部状态在项目 `.runtime/` 下：

| 路径 | 内容 |
|---|---|
| `.runtime/toolchain/node` | Node 24.22.3（项目内） |
| `deploy/paperclip/node_modules` | `paperclipai@2026.1117.0` |
| `.runtime/paperclip` | `PAPERCLIP_HOME`：配置、内嵌 PostgreSQL、运行日志、备份 |
| `.runtime/codex-home` | Paperclip 专用的 Codex 登录（与 `~/.codex` 隔离） |
| `.runtime/repos/sample-app` | MVP 测试仓库 |
| `.runtime/worktrees` | 每个任务的 git worktree |
| `.runtime/pagent.env` | pagent 使用的 Paperclip 地址、ID、API key（权限 600） |

Paperclip 监听 `127.0.0.1:3100`，内嵌 PostgreSQL 监听回环地址 `54329`。所有组件在同一台机器上运行：bootstrap 写入的是本机路径，验收器在本机的 worktree 里跑测试。部署步骤见 [deployment.md](deployment.md)。
