# Spec: Personal Agent OS — V1（Phase 1 MVP）

2026-12-01 按 [ADR-0008](adr/0008-twin-and-work-tool.md) 修订：去掉集成层，Hermes 直接通过 Paperclip 的 Assistant MCP 工作，验收由 QA Reviewer 代理完成；配置可复现，数据可迁移。

## Objective

让用户通过 Hermes 把一项编码任务交给 Codex，并拿到依据 Paperclip 记录的结果：

1. 用户向 Hermes 描述目标（例如"检查测试项目，找一个 Bug，交给 Codex 修复，不要合并"）。
2. Hermes 检查仓库，写出目标、验收标准和验收命令，通过 Assistant MCP 在 Paperclip 里建任务，指派给 Codex Engineer。
3. Paperclip 唤醒 Codex Engineer，在独立的 git worktree 里执行。Codex 做完后给任务挂上 QA 评审阶段。
4. QA Reviewer 在同一个 worktree 里运行验收命令，决定通过或退回。
5. 用户询问时，Hermes 读取 Paperclip 的任务、评论和交付物，汇报状态、改动、验收结果和失败原因。

另外两个目标：

- 复现：新机器上 `git clone` 本仓库后，`scripts/setup.sh` 部署出同样的 Paperclip 配置（公司、代理、指令、项目）和 Hermes 连接。
- 迁移：任务历史、代理指令、代码分支和 Hermes 记忆能用 `bin/pagentos backup` / `restore` 搬到新机器。

成功的标志：用户不需要打开终端或 Paperclip 界面，就能得到与 Paperclip 记录一致的结果；没有 QA 通过记录的任务不会被说成验收通过。

## Assumptions

1. 单用户、单台机器。所有机器用 authenticated 模式，只监听回环地址；Mac 是宿主机安装，Linux 开发机是 Docker 部署。
2. 按公司资源部署（用户决定，2026-11-30）：Codex Engineer 和 QA Reviewer 通过公司的 LLM 网关调用模型，key 存为 Paperclip secret（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）；Hermes 使用用户现有的模型配置。
3. 测试仓库是项目生成的独立本地仓库，没有远端。
4. 执行 Agent 是"可能出错但不恶意"的；对抗性隔离属于 Phase 2。
5. 本仓库是公开的，只放能公开的配置；私有项目和网关地址在数据目录的 `pagentos.yaml`。

## Tech Stack

| 层 | 选型 | 版本 |
|---|---|---|
| 工作工具 | Paperclip（npm `paperclipai`；Docker 部署用同版本的官方镜像） | 2026.1117.0 |
| 运行时 | Node.js（项目内） | 24.22.3 |
| 数字分身 | Hermes Agent | 最新版，需要 MCP 的 OAuth 设备码登录（实测 v0.23.5） |
| 执行与验收 Agent | Codex CLI（Paperclip 依赖中固定的版本） | 0.160.0 |
| 配置与迁移工具 `bin/pagentos` | Python + httpx + Pydantic + PyYAML，uv 管理 | Python ≥3.11 |
| 测试 | pytest | — |

## Commands

```bash
scripts/setup.sh                               # 一键部署，可重复运行
uv sync
uv run pytest -q                               # 单元测试
./scripts/paperclip.sh start|stop|status       # 宿主机安装的 Paperclip
bin/pagentos apply                             # 把 paperclip/ 和 pagentos.yaml 同步到 Paperclip
bin/pagentos hermes-config                     # 把 Paperclip 连接合并进 Hermes（修改 ~/.hermes）
bin/pagentos board-login | info
bin/pagentos backup --to DIR [--hermes] | drill BACKUP | restore BACKUP
```

## Project Structure

```text
paperclip/             Paperclip 的期望配置：公司、代理、代理指令、项目
hermes/                Hermes 的连接配置片段和 paperclip-work 技能
src/pagentos/          bin/pagentos 的实现
tests/                 单元测试与集成测试
bin/                   pagentos 启动脚本
scripts/               部署、Paperclip 启停、数据库备份恢复、测试仓库
deploy/paperclip/      固定版本的 Paperclip npm 依赖
deploy/docker/         开发机的 Docker Compose 部署
evals/fixtures/        MVP 测试仓库源码
docs/                  规格、架构、调研、安全、部署、ADR
tasks/plan.md          实施计划与 Issue 索引（任务在 GitHub Issues）
.runtime/              安装产物和本机凭证（不进版本库）
```

## Code Style

- Python 3.11，类型标注；Pydantic 只用于外部输入（仓库里的声明文件、`pagentos.yaml`）。
- HTTP 只用 `httpx`；写请求不自动重试，读请求有限重试。
- 子进程一律使用 argv 列表，不经过 shell。
- CLI 输出一个 JSON；失败时输出 `{"ok": false, "error": {...}}` 并返回非零退出码。拿不到的数据标记 `unavailable`。
- `apply` 先读后写，只写有差异的部分。

## Testing Strategy

- 单元测试：`tests/paperclip_fake.py` 模拟 Paperclip API；备份恢复用临时目录、真实的压缩包和 git 仓库，数据库脚本用替身。
- 集成测试：`tests/test_live_apply.py`，对一个临时的 Paperclip 实例（`PAGENTOS_IT=1 PAGENTOS_IT_URL=... uv run pytest -q -m integration`），验证 apply 收敛且幂等、在 Paperclip 里改过的指令被覆盖并报告。`tests/test_live_flow.py` 在同一个实例上用脚本化的 codex 替身（`tests/fake_codex.py`）按代理指令走两轮评审，验证指令依赖的 Paperclip 行为：worktree、执行者挂评审阶段、交给 QA、退回、通过、交接时的 monitor。替身不能证明 Codex 和 QA Reviewer 会怎么做。`tests/test_live_backup.py` 只在 `scripts/it-instance.py` 的 Docker 实例上运行：Docker 部署的 backup → drill → restore 到新的数据卷 → `docker-compose up -d`，验证恢复出的 Paperclip 记录数与备份一致，原来的 board key 和浏览器会话仍然有效。
- 手工验证（在临时实例上）：authenticated 模式下的 board-login 与 apply；Assistant MCP 的 OAuth 设备码流程和工具调用；宿主机安装的 backup → drill → restore 到另一个数据目录 → 启动 → apply；Mac 上在新克隆的仓库里用空数据目录运行 `setup.sh`（本机已有的安装发现不了 lockfile 之类的问题）。
- 端到端：真实 Hermes + Paperclip + Codex，至少一次成功、一次失败（[#17](https://github.com/GGGxie/PAgentOS/issues/17)）。
- Mock 测试结果不作为真实集成成功的证据。

## Boundaries

- Always：凭证只放 `.runtime/`、Paperclip secret 或用户的私有目录（权限 600/700）；输出中缺失的数据标记 `unavailable`；改代理行为只改仓库里的声明再 apply。
- Ask first：修改 `~/.hermes`（`hermes-config`、`hermes import`）；升级 Hermes；启用 Hermes 的定时任务；对外发送消息。
- Never：合并或推送代码；把凭证、备份、任务数据或 Hermes 记忆写进仓库；给 Hermes `paperclip:configure` 权限；绕过厂商认证。

## Success Criteria

MVP 验收场景。证据：端到端见 [#17](https://github.com/GGGxie/PAgentOS/issues/17)（开发机正式部署，2026-12-29 至 12-31），复现见 [#39](https://github.com/GGGxie/PAgentOS/issues/39)、[#34](https://github.com/GGGxie/PAgentOS/issues/34)，迁移见 [#38](https://github.com/GGGxie/PAgentOS/issues/38)（宿主机安装；Docker 部署见 [#42](https://github.com/GGGxie/PAgentOS/issues/42)）。

- [x] Hermes 通过 Assistant MCP 成功创建 Paperclip 任务。
- [x] Paperclip 把任务分配给 Codex Engineer，Codex 在独立 git worktree 中运行。
- [ ] 用户可以通过 Hermes 查询任务的真实状态，与 Paperclip 界面一致。（Hermes 的汇报与 API 记录一致；界面待用户核对，[#34](https://github.com/GGGxie/PAgentOS/issues/34)）
- [x] 任务与运行记录可关联。
- [x] Codex 完成修改，QA Reviewer 运行验收命令；通过评论里有命令、退出码和输出摘要。
- [x] Hermes 依据 Paperclip 的记录汇报。
- [x] 测试失败的任务不会被汇报为验收通过。
- [x] 系统中没有合并代码的路径；测试仓库的主分支在 MVP 结束后未变。
- [x] 同一个请求重复执行只产生一个任务（`requestId`）。
- [x] 重启 Paperclip 后，已完成任务不会再次执行。
- [x] 至少一次成功场景、一次失败场景。
- [x] 复现：新机器上按 `setup.sh` 的提示完成部署，`apply` 第二次运行没有改动。
- [x] 迁移：`drill` 证明备份可以恢复；恢复到新数据目录后任务历史、代理指令、secret 和仓库完整。

## Out of Scope (Deferred)

- LiteLLM、Langfuse、OpenTelemetry（Phase 2/4）。
- Claude Code、Hermes Worker、Kiro 接入与路由（Phase 2）。
- 推送通知（见 ADR-0006，[#29](https://github.com/GGGxie/PAgentOS/issues/29)）。
- OS 级隔离、远程 Linux 执行（Phase 2，[#27](https://github.com/GGGxie/PAgentOS/issues/27)）。
- 在 Mac 上验证两种部署之间的迁移（Linux 上已实测，[#42](https://github.com/GGGxie/PAgentOS/issues/42)）。
- 评估指标与 Personal AI Benchmark（Phase 4）。

## Open Questions

1. （已确认）`custom:oneapi` 是公司资源，整套按公司资源部署（[#15](https://github.com/GGGxie/PAgentOS/issues/15)）。
2. （已替代）Hermes 不再需要独立的 `pagentos` profile：数字分身就是用户的 default profile，连接配置由用户运行 `hermes-config` 合并（[#14](https://github.com/GGGxie/PAgentOS/issues/14)）。
3. （已解决）公司网关的 key 文件：用户 2026-12-29 在开发机上提供，两个代理就绪（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）。
