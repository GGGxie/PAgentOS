# Personal Agent OS

以个人目标为中心的智能执行体系。用户通过 Hermes 下达任务，Paperclip 负责任务与 Agent 治理，Codex 等 Agent 执行，确定性验收器给出可信结论。

```text
用户 → Hermes（理解、规划、汇报）
        └─ pagent（Integration Layer：幂等委派、确定性验收、证据报告）
             └─ Paperclip（任务事实源、调度、评审阶段、运行记录）
                  ├─ Codex Engineer（codex_local，沙箱 + git worktree）
                  └─ Acceptance Verifier（process，运行验收命令）
```

自研部分是 `src/pagent`（11 个模块，共 2344 行 Python，含文档字符串）、部署脚本和一个 Hermes Skill；任务状态、调度、评审流程、运行记录、重试与重启恢复都直接使用 Paperclip 原生能力。取舍依据见 [docs/capability-gap.md](docs/capability-gap.md)。

## 当前状态

Phase 1 进行中。任务与进度见 [GitHub Issues](https://github.com/GGGxie/PAgentOS/issues)，按[里程碑](https://github.com/GGGxie/PAgentOS/milestones)分组。

- 已完成：调研与架构、Paperclip 本地部署、pagent 全部命令、真实 Paperclip 上的流水线验证（模拟执行者）。
- 按公司资源部署：Hermes 和 Codex 都使用公司提供的模型网关（[#15](https://github.com/GGGxie/PAgentOS/issues/15)、[#33](https://github.com/GGGxie/PAgentOS/issues/33)）。
- 开发机部署（Docker Compose，[ADR-0007](docs/adr/0007-container-deployment.md)）：代码已完成，等用户在开发机上执行需要 sudo 的步骤（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）；还需要网关 key 文件（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）和对 Hermes profile 的确认（[#14](https://github.com/GGGxie/PAgentOS/issues/14)）。完成后进行真实端到端验证（[#17](https://github.com/GGGxie/PAgentOS/issues/17)）。

## 快速开始

开发机（Linux，Docker Compose）：

```bash
scripts/docker-setup.sh                                   # 不需要 sudo；最后打印后续步骤
(cd deploy/docker && sudo docker-compose up -d)
# 浏览器打开 http://localhost:3100（端口转发），注册并认领实例
bin/pagent board-login
bin/pagent bootstrap --codex-base-url https://<网关>/v1 --codex-model <模型> --codex-api-key-file <key 文件>   # 权限 600
integrations/hermes/setup-profile.sh --apply
```

Mac（宿主机安装，开发本项目）：

```bash
./scripts/install-node.sh && ./scripts/paperclip.sh install && uv sync
./scripts/paperclip.sh link-codex
./scripts/paperclip.sh start
./scripts/make-sample-repo.sh
bin/pagent bootstrap
```

完整步骤与排错见 [docs/deployment.md](docs/deployment.md)。

## 使用

在 Hermes（`hermes -p pagentos`）中直接说："检查测试项目，找出一个需要修复的 Bug，制定验收标准，交给 Codex 执行，不要合并。"

命令行同样可用：

```bash
bin/pagent info
bin/pagent bootstrap --project my-service --repo ~/pagentos-data/repos/my-service   # 接入一个新仓库（开发机：仓库放在数据目录）
bin/pagent delegate --project my-service --title "..." --criterion "..." --check "python3 -m unittest -q" --protect tests/
bin/pagent list
bin/pagent report PER-7 --diff
bin/pagent cancel PER-8 --reason "需求变更"
```

所有组件运行在同一台机器上。日常使用部署在开发机（[#34](https://github.com/GGGxie/PAgentOS/issues/34)），Mac 只用于开发本项目。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/product-spec.md](docs/product-spec.md) | Phase 1 规格与验收标准 |
| [docs/capability-gap.md](docs/capability-gap.md) | 上游能力调研与差距分析 |
| [docs/architecture.md](docs/architecture.md) | 组件、流程、状态所有权 |
| [docs/security.md](docs/security.md) | 信任边界、凭证、已知缺口 |
| [docs/deployment.md](docs/deployment.md) | 安装、运行、升级、回滚 |
| [docs/roadmap.md](docs/roadmap.md) | Phase 1–5 |
| [docs/adr/](docs/adr/) | 架构决策记录 |
| [tasks/plan.md](tasks/plan.md) | 实施计划与 Issue 索引 |
| [GitHub Issues](https://github.com/GGGxie/PAgentOS/issues) | 任务、进度、阻塞项 |

## 测试

```bash
uv run pytest -q                                # 单元测试
PAGENT_IT=1 uv run pytest -q -m integration     # 真实 Paperclip 集成测试（需 Paperclip 运行）
.venv/bin/python evals/simulated/run.py         # 同样的场景，输出完整报告到 evals/simulated/results/
```
