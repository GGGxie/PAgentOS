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

## 凭证

| 凭证 | 位置 | 使用者 | 说明 |
|---|---|---|---|
| Codex ChatGPT 登录 | `.runtime/codex-home/auth.json` | Paperclip 启动的 Codex | 独立登录，与 `~/.codex` 隔离；Paperclip 以符号链接放入受管 CODEX_HOME |
| Hermes 代理 key（standard） | `.runtime/pagent.env` | `pagent` 读写操作 | 心跳外只能创建任务、写文档、读取；不能修改任务或评论 |
| Board key | `.runtime/pagent.env` | 仅 `pagent cancel` | 以用户身份操作 |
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

## 需要人工授权的操作

| 操作 | Phase 1 状态 |
|---|---|
| 合并代码、发布 | 系统中不存在该路径；用户手动合并 |
| 操作生产环境 | 不在范围内；没有任何生产凭证 |
| 破坏性命令 | Codex 受沙箱限制；Hermes 的危险命令需审批（Hermes 原生） |
| 对外发送消息 | Skill 不发送；Hermes cron 推送未启用 |
| 产生费用 | Codex 使用订阅；循环次数受 `maxReviewRounds` 限制 |
| 修改安全策略 | Skill 禁止；技术上未强制（见已知缺口 1） |
| 访问或转移凭证 | pagent 不读取 Hermes/Codex 凭证；创建 Hermes profile 需用户确认 |

## 已知缺口

1. **`local_trusted` 隐式管理员。** 任何不带 token 的本机请求都被视为 board。Codex 沙箱开启了网络（需要访问 Paperclip API），因此 Codex 理论上可以修改执行策略、伪造 board 身份写文档。`pagent report` 能识别"验收证据不是验收器写的"和"没有已批准的评审决定"，但不能阻止。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
2. **沙箱允许读取用户主目录。** macOS seatbelt `workspace-write` 只限制写入，Codex 和验收命令都能读取 `~/.ssh`、`~/.hermes/.env` 等文件；Codex 有网络，存在外传风险。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
3. **执行者可以修改测试以外的行为来"通过"测试**（例如按调用方返回不同结果）。受保护路径只能防止修改测试文件本身。需要人工审阅 diff 后再合并。（[#28](https://github.com/GGGxie/PAgentOS/issues/28)）
4. **Hermes terminal 工具可读取 `.runtime/pagent.env`。** 同一 OS 用户下无法隔离。（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）
5. **Hermes Kanban dispatcher** 在 default profile 中仍开启（当前看板为空）。`pagentos` profile 由 `setup-profile.sh` 创建时会关闭它。（[#24](https://github.com/GGGxie/PAgentOS/issues/24)）

## Phase 2 加固方向

- Paperclip 切换 `authenticated` 模式；Hermes 改用 `task_bridge` key 或内置 Assistant MCP（OAuth）。
- Codex 与验收器运行在独立 OS 用户、容器或远程 Linux，凭证只挂载到对应环境。
- 受保护路径扩展为"受保护的验收脚本目录"，由验收器从可信副本运行。
