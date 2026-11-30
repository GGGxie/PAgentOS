# AGENTS.md

给在本仓库工作的编码 Agent（Codex、Claude Code、Kiro 等）的说明。

## 项目定位

本仓库是 Personal Agent OS 的 Integration Layer。原则：能用 Paperclip / Hermes / Codex 原生能力解决的，不写代码；任务状态只存在 Paperclip 中。新增模块前先阅读 `docs/capability-gap.md` 第 5 节，并在 ADR 中说明为什么现有能力不够。

## 结构

- `src/pagent/`：Integration Layer（`paperclip.py` 客户端、`delegate.py`、`verifier.py`、`report.py`、`bootstrap.py`、`cli.py`）
- `tests/`：单元测试；`tests/fakes.py` 是 Paperclip API 的最小内存替身
- `evals/simulated/`：真实 Paperclip 上的流水线验证（模拟执行者）
- `evals/fixtures/sample-app/`：MVP 测试仓库源码（包含故意保留的 Bug，不要修复）
- `deploy/docker/`：开发机的 Docker Compose 部署（`scripts/docker-setup.sh` 生成 `.env` 和 `paperclip.env`，不要提交）；`deploy/paperclip/`：宿主机安装的固定版本 Paperclip
- `integrations/hermes/`：Hermes Skill 与 profile 脚本
- `docs/`：规格、架构、安全、部署、ADR
- `tasks/plan.md`：实施计划、依赖、风险与 Issue 索引（不记录任务状态）

## 任务追踪

- 任务、进度、阻塞只记录在 GitHub Issues（`GGGxie/PAgentOS`）。不要新建或维护 Markdown 任务清单。
- 开始工作前先找到对应 Issue；没有就按 `.github/ISSUE_TEMPLATE/task.md` 新建，写清描述、验收标准、验证方式和依赖。
- 里程碑对应路线图阶段：`Phase 1: MVP`、`Phase 1.x`、`Phase 2`。
- 标签：`blocked`（被其他 Issue 阻塞）、`needs-user`（需要用户操作或决策，指派给 GGGxie）、`security`、`limitation`。
- 依赖用 Issue 的 "blocked by" 关系设置，并在正文写明。
- 提交信息引用 Issue（`Refs #N`）。验收标准全部满足并有证据后才关闭 Issue（`Closes #N` 或在 Issue 中附证据后关闭）。
- 仓库文件中引用 Issue 时用完整链接，GitHub 不会在仓库文件里自动链接 `#N`。

## 命令

```bash
uv sync
uv run pytest -q                                  # 单元测试（集成测试默认跳过）
PAGENT_IT=1 uv run pytest -q -m integration       # 真实 Paperclip 集成测试（需 Paperclip 运行并已 bootstrap）
bin/pagent --help
```

## 规则

- 每次修改后运行 `uv run pytest -q`；涉及 Paperclip 行为的改动还要运行集成测试。
- 写请求不要自动重试；依赖 Paperclip 幂等 key 重放。
- 子进程使用 argv 列表，不经过 shell。
- 验收逻辑只能基于确定性信号（退出码、文件路径），不要引入 LLM 判断。
- 报告中拿不到的数据标记 `unavailable`，不要估算。
- 不要修改 `.runtime/`、`~/.hermes`、`~/.codex`；不要提交任何凭证。
- 不要合并或推送代理分支。
- 文档与注释使用中文；代码标识符使用英文。
