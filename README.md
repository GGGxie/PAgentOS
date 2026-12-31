# Personal Agent OS

以个人目标为中心的智能执行体系。Hermes 是用户的数字分身，负责对话、记忆和偏好；Paperclip 是用户的工作工具，负责任务、执行和验收。两者之间不需要第三个系统（[ADR-0008](docs/adr/0008-twin-and-work-tool.md)）。

```text
用户（飞书 / Hermes CLI）
  └─ Hermes（数字分身：理解意图、写任务、汇报）
       │  Assistant MCP（OAuth，以用户本人的身份，不能修改代理配置）
       └─ Paperclip（任务事实源、调度、评审阶段、运行记录）
            ├─ Codex Engineer（codex_local，沙箱 + git worktree）
            └─ QA Reviewer（codex_local，在同一个 worktree 里验收）
```

本仓库只保存这两个系统的配置和部署脚本：

| 目录 | 内容 |
|---|---|
| `paperclip/` | Paperclip 的期望配置：公司、代理、代理指令、项目。`bin/pagentos apply` 幂等地同步到 Paperclip |
| `hermes/` | Hermes 连接 Paperclip 的配置片段和 `paperclip-work` 技能。`bin/pagentos hermes-config` 合并进 Hermes |
| `scripts/` | 一键部署 `setup.sh`、Paperclip 启停、备份恢复用的数据库脚本 |
| `src/pagentos/` | `bin/pagentos` 的实现：apply、hermes-config、board-login、backup、restore、drill、info |

任务状态只在 Paperclip 里，记忆只在 Hermes 里。本仓库是公开的，不保存任务数据、凭证、备份或 Hermes 记忆。

## 当前状态

Phase 1 进行中，任务以 [GitHub Issues](https://github.com/GGGxie/PAgentOS/issues) 为准。

- 已完成并在临时实例上实测：配置同步 `apply`、Assistant MCP 的 OAuth 与工具调用、备份恢复与迁移演练、Mac 上从新克隆的仓库一键部署（包括最新版 Hermes 的 MCP 登录，用临时的 `HERMES_HOME`）。
- 开发机上正式运行（2026-12-29）：Paperclip 和 Hermes 都在容器里，Codex 走公司网关（[#34](https://github.com/GGGxie/PAgentOS/issues/34)、[#52](https://github.com/GGGxie/PAgentOS/issues/52)）。真实端到端（[#17](https://github.com/GGGxie/PAgentOS/issues/17)）：在 Hermes 里一句话建任务，Codex Engineer 在 worktree 里实现，QA Reviewer 验收通过，Hermes 依据记录汇报；QA 退回时 Hermes 如实说明没有通过和原因；同一个 `requestId` 重放不会多建任务。
- Docker 部署的备份、演练和恢复（2026-12-31）：开发机上临时部署之间 backup → drill → `setup.sh --restore` → apply 实测，正式部署上 backup 和 drill 通过（[#42](https://github.com/GGGxie/PAgentOS/issues/42)）。
- 两种部署之间的迁移（2026-12-31）：开发机上 Docker 部署和一套 Linux 宿主机安装之间，两个方向都实测了 恢复 → 启动 → apply（[#42](https://github.com/GGGxie/PAgentOS/issues/42)）；还没有在 Mac 上做。

## 部署

新机器上：

```bash
git clone https://github.com/GGGxie/PAgentOS.git && cd PAgentOS
scripts/setup.sh
```

`setup.sh` 可以重复运行，已完成的步骤会跳过。Mac 上是宿主机安装，Linux 开发机上是 Docker 部署，Paperclip 和 Hermes 都用官方镜像（用户不在 docker 组里时 docker 需要 sudo；Hermes 的命令行用 `bin/hermes`）；两者都是 authenticated 模式。宿主机安装的全部状态在数据目录 `~/pagentos-data`；Docker 部署的 Paperclip 实例（数据库、secret 主密钥等）在 Docker 数据卷里，仓库、worktree 和 codex 在数据目录。它只在必须由人确认的地方停下：

1. 第一次部署时，在浏览器里注册并认领 Paperclip 的管理员。
2. 批准 board key（打印的链接）。
3. 修改 `~/.hermes` 之前确认，然后批准 Hermes 的 MCP 连接（Hermes 打印的地址）。

公司模型网关：把 `paperclip/pagentos.example.yaml` 复制到 `~/pagentos-data/pagentos.yaml` 并填写地址和模型，key 写进一个权限 600 的文件，第一次运行时加 `--codex-api-key-file <文件>`。完整步骤与排错见 [docs/deployment.md](docs/deployment.md)。

## 迁移到另一台机器

```bash
bin/pagentos backup --to <私有目录> --hermes                 # 旧机器：Paperclip、仓库、pagentos.yaml、Hermes
bin/pagentos drill <私有目录>/pagentos-<时间>                 # 证明这份备份能恢复，不碰运行中的实例
scripts/setup.sh --restore <私有目录>/pagentos-<时间>         # 新机器
```

备份里有 Paperclip 的 secret 主密钥，要放在私有位置（外接硬盘、私有云盘）。任务的 worktree 不在备份里，迁移前先提交要保留的改动；迁移后停止旧机器上的 Paperclip。两种部署（Mac 的宿主机安装、开发机的 Docker 部署）都能这样迁移，两种之间也可以；两种之间的迁移在 Linux 上实测过，还没有在 Mac 上做（[#42](https://github.com/GGGxie/PAgentOS/issues/42)）。

## 使用

在 Hermes 里直接说，例如："检查测试项目，找出一个需要修复的 Bug，写好验收标准，交给 Codex，不要合并。"Hermes 用 `paperclip-work` 技能在 Paperclip 里建任务；之后问它"那个任务怎么样了"，它读取 Paperclip 的记录来回答。任务也可以直接在 Paperclip 的界面（`http://localhost:3100`）里查看。

验收通过后，改动还没有提交：它在 Codex Engineer 交付说明里写的 worktree 中，由你审阅后自己提交和合并。

接入一个新仓库：clone 到 `~/pagentos-data/repos/<名称>`，在 `pagentos.yaml` 的 `projects` 里加上它，再运行 `bin/pagentos apply`。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 组件、流程、状态归属 |
| [docs/deployment.md](docs/deployment.md) | 部署、备份恢复、升级、排错 |
| [docs/security.md](docs/security.md) | 信任边界、凭证、已知缺口 |
| [docs/product-spec.md](docs/product-spec.md) | Phase 1 规格与验收标准 |
| [docs/capability-gap.md](docs/capability-gap.md) | 上游能力调研与差距分析 |
| [docs/roadmap.md](docs/roadmap.md) | Phase 1–5 |
| [docs/adr/](docs/adr/) | 架构决策记录 |
| [tasks/plan.md](tasks/plan.md) | 实施计划与 Issue 索引 |

## 测试

```bash
uv run pytest -q                                                                     # 单元测试
PAGENTOS_IT=1 PAGENTOS_IT_URL=http://127.0.0.1:<端口> uv run pytest -q -m integration   # 对临时 Paperclip 的集成测试
```

集成测试要用一个临时的 Paperclip 实例，做法见 [docs/deployment.md](docs/deployment.md)"测试用的临时实例"；Linux 开发机上用 `scripts/it-instance.py` 在 Docker 里起。除了 `apply`，它还用脚本化的 codex 替身（不调用模型）按代理指令走一遍评审流程；在 `scripts/it-instance.py` 的实例上，还验证 Docker 部署的备份、演练、恢复和恢复后启动。
