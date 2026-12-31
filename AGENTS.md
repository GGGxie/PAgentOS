# AGENTS.md

给在本仓库工作的编码 Agent（Codex、Claude Code、Kiro 等）的说明。

## 项目定位

本仓库是 Personal Agent OS 的配置仓库：Hermes 是用户的数字分身，Paperclip 是用户的工作工具，本仓库保存这两个系统的配置和部署脚本（ADR-0008）。原则：能用 Paperclip / Hermes / Codex 原生能力解决的，不写代码；任务状态只存在 Paperclip 中；代理的配置和指令以本仓库为准。新增模块前先阅读 `docs/capability-gap.md` 第 5 节，并在 ADR 中说明为什么现有能力不够。

## 结构

- `paperclip/`：Paperclip 的期望配置。`company.yaml`（公司、实验开关、代理列表、公开项目）、`agents/<名称>/agent.yaml` 和 `AGENTS.md`（代理配置和托管指令）、`pagentos.example.yaml`（数据目录里私有配置的示例）
- `hermes/`：合并进 Hermes 的连接配置片段 `config.yaml` 和技能 `skills/paperclip-work`
- `src/pagentos/`：`bin/pagentos` 的实现（`apply.py`、`spec.py`、`hermes.py`、`backup.py`、`paperclip.py` 客户端、`config.py`、`cli.py`）
- `scripts/`：`setup.sh`（一键部署）、`paperclip.sh`（宿主机安装的 Paperclip）、`paperclip-db.mjs`（数据库备份、恢复、演练）、`docker-setup.sh`、`install-node.sh`、`fetch-codex.py`、`make-sample-repo.sh`、`it-instance.py`（开发机上集成测试用的临时 Paperclip）
- `tests/`：单元测试；`tests/paperclip_fake.py` 是 Paperclip API 的内存替身；`tests/test_live_apply.py`、`tests/test_live_flow.py`、`tests/test_live_backup.py` 是对真实 Paperclip 的集成测试（最后一个只在 `scripts/it-instance.py` 的实例上运行）
- `evals/fixtures/sample-app/`：MVP 测试仓库源码（包含故意保留的 Bug，不要修复）
- `deploy/docker/`：开发机的 Docker Compose 部署（`scripts/docker-setup.sh` 生成 `.env` 和 `paperclip.env`，不要提交；`pagentos-entrypoint.sh` 是容器的入口，先补上内嵌 PostgreSQL 的库链接）；`deploy/hermes/`：开发机上在容器里运行的 Hermes（`.env` 也由 `docker-setup.sh` 生成），命令行是 `bin/hermes`；`deploy/paperclip/`：宿主机安装的固定版本 Paperclip
- `docs/`：规格、架构、安全、部署、ADR
- `tasks/plan.md`：实施计划、依赖、风险与 Issue 索引（不记录任务状态）
- `pagentos.code-workspace`：多根工作区，同时打开本仓库和 `../upstream/` 下的上游只读源码（见"上游源码"）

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
PAGENTOS_IT=1 PAGENTOS_IT_URL=http://127.0.0.1:<端口> uv run pytest -q -m integration
                                                  # 集成测试：对一个临时的 local_trusted Paperclip（docs/deployment.md"测试用的临时实例"）
uv run python scripts/it-instance.py start        # Linux 开发机：在 Docker 里起临时实例，按输出运行集成测试，最后 stop
bin/pagentos --help
```

## 上游源码（只读）

`../upstream/` 下是与部署版本一致的 Paperclip、Hermes 源码浅克隆，用 `pagentos.code-workspace` 和本仓库一起打开，只用于查阅（[#35](https://github.com/GGGxie/PAgentOS/issues/35)）。`docs/capability-gap.md` 里 `paperclip:路径:行号` 形式的引用对应 `../upstream/paperclip`。

```bash
# 在本仓库根目录执行
mkdir -p ../upstream
git clone --depth 1 --branch v2026.1117.0 https://github.com/paperclipai/paperclip ../upstream/paperclip   # 与 deploy/paperclip/package.json 同版本
git clone --depth 1 "file://$HOME/.hermes/hermes-agent" ../upstream/hermes-agent   # 与本机运行的 Hermes 同一提交；只读取 ~/.hermes
# 隐藏上游自带的 AGENTS.md、CLAUDE.md，避免被当成本工作区的规则；需要时用 git -C <目录> show HEAD:<路径> 查看
for d in ../upstream/paperclip ../upstream/hermes-agent; do git -C "$d" sparse-checkout set --no-cone '/*' '!AGENTS.md' '!CLAUDE.md'; done
```

- 部署的版本变化后，删除对应目录，重新执行上面的命令。
- 误改了副本时，用 `git -C <目录> status` 查看，`git -C <目录> restore .` 还原。
- 发现上游缺口需要改代码时，先开 Issue 说明，不要直接改副本。

## 规则

- 每次修改后运行 `uv run pytest -q`；涉及 Paperclip 行为的改动还要运行集成测试。
- 写请求不要自动重试；`apply` 下次运行时重新读取状态再收敛。
- 子进程使用 argv 列表，不经过 shell。
- 改代理的行为就改 `paperclip/agents/*/AGENTS.md` 再运行 `apply`；在 Paperclip 里直接改的指令会被覆盖回仓库版本。
- 验收由 Paperclip 里的 QA Reviewer 代理完成（ADR-0008）；它的通过评论必须写出验收命令、退出码和输出摘要。
- 输出中拿不到的数据标记 `unavailable`，不要估算。
- 不要修改 `.runtime/`、`~/.hermes`、`~/.codex` 和用户的数据目录 `~/pagentos-data`；测试只用临时目录和临时 Paperclip 实例。
- 本仓库是公开的：不要提交任何凭证、备份、任务数据或 Hermes 记忆。
- 不要修改 `../upstream/` 下的上游源码，也不要把上游代码复制进本仓库。
- 不要合并或推送代理分支。
- 文档与注释使用中文；代码标识符使用英文。
