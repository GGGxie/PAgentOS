# 任务看板（Phase 1）

状态：`[ ]` 待办 · `[~]` 进行中 · `[x]` 完成 · `[!]` 阻塞（写明原因）

## Phase 0：调研与设计

- [x] T0.1 检查工作目录、已有工具与运行环境
  - 证据：工作区为空；Hermes v0.17.0、Codex 0.162.0-alpha、Claude Code 2.1.270、Node 23.11、uv 0.9.7、无 Docker
- [x] T0.2 调研 Paperclip / Hermes / LiteLLM 与参考项目（源码 + 文档）
- [x] T0.3 Capability Gap Analysis → `docs/capability-gap.md`
- [x] T0.4 架构与状态所有权 → `docs/architecture.md`、`docs/adr/0001-0006`
- [x] T0.5 MVP 规格 → `docs/product-spec.md`；计划 → `tasks/plan.md`

## Phase 1：最小可用系统

### T1 Paperclip 本地部署 `[~]`
- 验收：Node 24 在 `.runtime/toolchain`；`paperclipai@2026.1117.0` 由 lockfile 安装；`scripts/paperclip.sh start` 后 `GET /api/health` 返回 200；数据目录在 `.runtime/paperclip`
- 验证：`./scripts/paperclip.sh status`；`curl http://127.0.0.1:3100/api/health`
- 文件：`scripts/install-node.sh`、`scripts/paperclip.sh`、`deploy/paperclip/package.json`
- [x] Node 24.22.3 安装（SHA256 校验通过）
- [ ] npm 安装 + lockfile
- [ ] 启动与健康检查

### T2 pagent 骨架与 Paperclip 客户端 `[ ]`
- 验收：`uv run pytest -q` 通过；客户端区分 4xx/5xx/网络错误；读请求有限重试，写请求不重试
- 文件：`pyproject.toml`、`src/pagent/{config,paperclip}.py`、`tests/test_paperclip_client.py`

### T3 bootstrap 与测试仓库 `[ ]`
- 验收：`bin/pagent bootstrap` 连续执行两次，ID 不变；生成 Hermes/Codex/Verifier 三个代理、项目工作区与 worktree 策略；`.runtime/pagent.env` 权限 600
- 文件：`src/pagent/bootstrap.py`、`scripts/make-sample-repo.sh`、`evals/fixtures/sample-app/`

### T4 delegate（幂等委派） `[ ]`
- 验收：同参数调用两次返回同一 issue 且第二次 `deduplicated=true`；任务先 backlog → 写 `acceptance` 文档 → todo；带评审阶段与 `responsibleUserId`
- 文件：`src/pagent/{acceptance,delegate}.py`、`tests/test_delegate.py`

### T5 verifier（确定性验收） `[ ]`
- 验收：受保护路径被改动 → 退回；检查失败 → 退回；全部通过 → `done`；先写 `verification` 文档再决定；检查命令在 `codex sandbox` 中运行且不带 `PAPERCLIP_*` 变量
- 文件：`src/pagent/{verifier,gitutil,sandbox}.py`、`tests/test_verifier.py`

### Checkpoint A/B `[ ]`
- [ ] 真实 Paperclip 中：模拟执行者 → 验收器退回一次、通过一次
- [ ] 全部单元测试通过

### T6 report / status / list / cancel `[ ]`
- 验收：`outcome` 规则与 `docs/architecture.md` 一致；缺失数据为 `unavailable`；`cancel` 后状态为 `cancelled`
- 文件：`src/pagent/report.py`、`src/pagent/cli.py`、`tests/test_report.py`

### T7 Hermes Skill 与 profile `[ ]`
- 验收：`hermes -p pagentos chat -Q -q ...` 能调用 pagent 创建任务并汇报
- 文件：`integrations/hermes/skills/pagent-delegate/SKILL.md`、`integrations/hermes/setup-profile.sh`
- 需要用户确认：创建 profile、Hermes 模型资源归属

### T8 端到端验证 `[ ]`
- 验收：spec 中 Success Criteria 全部有证据；成功、失败、重复、取消、重启各至少一次
- 文件：`evals/mvp/RESULTS.md`
- 需要用户操作：`scripts/codex-login.sh`（独立 CODEX_HOME 登录）

### T9 文档与收尾 `[ ]`
- 验收：`README.md`、`AGENTS.md`、`docs/deployment.md`、`docs/security.md`、`docs/roadmap.md` 与实际行为一致；已知问题与后续任务列出

## 阻塞项

（暂无）

## 后续迭代（Phase 1.x / 2，未排期）

- Hermes cron 定时汇报（需改动 default profile）
- 关闭 Hermes Kanban dispatcher（需改动 default profile）
- `authenticated` 模式 + OS 级隔离
- 推送通知（Paperclip 插件或 WebSocket 转发）
