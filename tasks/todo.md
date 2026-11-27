# 任务看板（Phase 1）

状态：`[ ]` 待办 · `[~]` 进行中 · `[x]` 完成 · `[!]` 阻塞（写明原因）

## Phase 0：调研与设计

- [x] T0.1 检查工作目录、已有工具与运行环境
  - 证据：工作区为空；Hermes v0.17.0、Codex 0.162.0-alpha、Claude Code 2.1.270、Node 23.11、uv 0.9.7、无 Docker
- [x] T0.2 调研 Paperclip / Hermes / LiteLLM 与参考项目（源码 + 文档）
- [x] T0.3 Capability Gap Analysis → `docs/capability-gap.md`（含 §7 实测补充）
- [x] T0.4 架构与状态所有权 → `docs/architecture.md`、`docs/adr/0001-0006`
- [x] T0.5 MVP 规格 → `docs/product-spec.md`；计划 → `tasks/plan.md`

## Phase 1：最小可用系统

### T1 Paperclip 本地部署 `[x]`
- [x] Node 24.22.3 安装到 `.runtime/toolchain`（SHA256 校验）
- [x] `paperclipai@2026.1117.0` 由 lockfile 安装；内嵌 PostgreSQL 符号链接脚本已审阅并执行
- [x] `scripts/paperclip.sh run` 启动；`/api/health` = ok，`local_trusted`，只监听 127.0.0.1:3100 / 54329
- 证据：`scripts/paperclip.sh status`

### T2 pagent 骨架与 Paperclip 客户端 `[x]`
- [x] 读请求有限重试、写请求不重试、错误归一化（`tests/test_paperclip_client.py`）

### T3 bootstrap 与测试仓库 `[x]`
- [x] `bin/pagent bootstrap` 连续执行无变更、ID 不变；`.runtime/pagent.env` 权限 600
- [x] 测试仓库：默认套件 13 项中 2 项失败（分页 Bug）；`contracts/` 合约测试必然 1 项失败（失败场景）
- [x] Codex 代理 harness 验证失败时，重跑 bootstrap 会触发重新验证

### T4 delegate（幂等委派） `[x]`
- [x] 以 `todo` 创建（附评审阶段、轮次上限），随后写 `acceptance` 文档；重放不新建、不重复唤醒
- 变更说明：原计划"backlog → 写文档 → todo"不可行（代理 key 在运行外不能 PATCH，实测 403）

### T5 verifier（确定性验收） `[x]`
- [x] 受保护路径、无改动、检查失败 → 退回；全部通过 → done；先写 `verification` 再决定
- [x] 检查在 `codex sandbox` 中运行：无 `PAPERCLIP_*`、不能写用户主目录、禁网（单元测试 + 实测）

### T6 report / status / list / cancel / info `[x]`
- [x] `outcome` 规则表驱动测试；缺失数据标记 `unavailable`；`cancel` 用 board key，重放安全

### Checkpoint A/B `[x]`
- [x] 单元测试 49 项通过
- [x] 真实 Paperclip + 模拟执行者：通过、退回（无改动）、退回（篡改测试）、重复委派、取消、重启恢复 → `evals/simulated/README.md`

### T7 Hermes Skill 与 profile `[!]`
- [x] Skill `integrations/hermes/skills/pagent-delegate/SKILL.md`（Hermes v0.17.0 解析器校验通过）
- [x] `integrations/hermes/setup-profile.sh`（默认 dry run，`--apply` 才执行）
- [!] 执行 `--apply`：需要用户确认（会在 `~/.hermes/profiles/pagentos` 复制 default profile 的配置、`.env`、记忆）

### T8 端到端验证 `[!]`
- [x] 验证脚本 `evals/mvp/run.py`（preflight / success / failure / restart-before / restart-after）
- [!] 需要用户：`./scripts/paperclip.sh codex-login`（浏览器登录）
- [!] 需要用户确认：Hermes 模型资源 `custom:oneapi` 可用于本项目
- [ ] success（含重复通知）
- [ ] failure
- [ ] 重启检查（真实 Codex 任务）

### T9 文档与收尾 `[~]`
- [x] `README.md`、`AGENTS.md`、`docs/deployment.md`、`docs/security.md`、`docs/roadmap.md`
- [ ] 端到端结果写入 `evals/mvp/README.md`，更新 roadmap 与本看板

## 阻塞项

| 阻塞 | 需要的操作 | 影响 |
|---|---|---|
| Codex 未为 Paperclip 登录 | 用户在终端运行 `./scripts/paperclip.sh codex-login`，再运行 `bin/pagent bootstrap` | Codex Engineer 保持 `paused/verifying`，无法分配任务 |
| Hermes profile 未创建 | 用户确认后运行 `integrations/hermes/setup-profile.sh --apply` | Hermes 无法使用 pagent Skill |
| 模型资源归属未确认 | 用户确认 `custom:oneapi` 是个人资源 | 端到端验证会消耗该资源 |

## 已知问题

- 见 `docs/security.md`「已知缺口」：`local_trusted` 隐式管理员、沙箱可读主目录、测试可被行为层面绕过。
- Codex 二进制路径随 VS Code 扩展版本变化（`scripts/paperclip.sh link-codex` 重新链接）。
- Paperclip 幂等 key 保留 7 天。

## 后续迭代（未排期）

- Hermes cron 定时汇报（需改动 default profile）
- 在 default profile 关闭 Kanban dispatcher
- `authenticated` 模式 + OS 级隔离；推送通知
- `code-simplification`：pagent 共 1817 行，复查 `report.py`、`verifier.py` 是否可精简
