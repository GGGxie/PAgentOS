# 部署（Phase 1，单台 macOS）

全部组件和状态都在项目目录内，不修改 Homebrew、全局 PATH、shell 配置或 `~/.codex`。

## 前置条件

| 依赖 | 版本 | 说明 |
|---|---|---|
| macOS arm64 | — | 已验证环境；Linux 未验证 |
| git | 2.39+ | 系统自带 |
| uv | 0.9+ | 安装 pagent 的 Python 环境 |
| Python | 3.11+（uv 管理） | pagent；测试仓库用系统 `python3`（3.9+） |
| Codex CLI | 0.160.0（Paperclip 依赖中固定的版本） | `scripts/paperclip.sh install` 一并安装并链接到 `.runtime/bin/codex`；不依赖 VS Code 扩展 |
| Hermes | v0.17.0 | 已安装；MVP 使用独立 profile |
| 网络 | 能访问 nodejs.org、registry.npmjs.org | 仅安装时需要 |

## 安装步骤

```bash
# 1. 项目内 Node 24（SHA256 校验）
./scripts/install-node.sh

# 2. 固定版本的 Paperclip（npm ci + 内嵌 PostgreSQL 符号链接）
./scripts/paperclip.sh install

# 3. pagent
uv sync

# 4. 链接 Codex 并为 Paperclip 单独登录（浏览器 OAuth；或加 --device-auth）
./scripts/paperclip.sh link-codex
./scripts/paperclip.sh codex-login

# 5. 启动 Paperclip（首次会自动 onboard 为 local_trusted）
./scripts/paperclip.sh start        # 后台；或 ./scripts/paperclip.sh run 前台
./scripts/paperclip.sh status

# 6. 测试仓库 + Paperclip 业务对象（可重复执行）
./scripts/make-sample-repo.sh
bin/pagent bootstrap

# 7. Hermes profile（先看 dry run，确认后再 --apply）
integrations/hermes/setup-profile.sh
integrations/hermes/setup-profile.sh --apply
```

`bin/pagent bootstrap` 会创建或收敛：公司 `Personal Agent OS`、目标、默认项目 `sample-app`（工作区 + git worktree 策略）、代理 `Hermes`/`Codex Engineer`/`Acceptance Verifier`、两个 API key，并写入 `.runtime/pagent.env`（权限 600）。如果 Codex 在登录前已被 Paperclip 验证失败，重新运行 bootstrap 会触发一次重新验证。

### 接入更多仓库

```bash
bin/pagent bootstrap --project my-service --repo ~/code/my-service            # 基础分支默认取仓库当前分支
bin/pagent bootstrap --project my-service --repo ~/code/my-service --base-ref develop
bin/pagent info                                                               # 查看全部项目
```

- 每个项目绑定一个本地仓库，worktree 从 `--base-ref` 创建，统一放在 `.runtime/worktrees`。项目已绑定其他仓库时 bootstrap 会报错，不会改绑。
- 项目信息只存在 Paperclip 中；pagent 按名称实时查询，本地只记录默认项目。
- Codex 对仓库只有 worktree 内的写权限，不会推送或合并；仓库的远端和凭证保持不变。

## 运行时布局

| 项 | 值 |
|---|---|
| Paperclip UI / API | `http://127.0.0.1:3100`（只监听回环地址） |
| 内嵌 PostgreSQL | `127.0.0.1:54329`，数据在 `.runtime/paperclip/instances/pagentos/db` |
| Paperclip 配置 | `.runtime/paperclip/instances/pagentos/config.json` |
| 数据库备份 | `.runtime/paperclip/instances/pagentos/data/backups`（Paperclip 每小时自动备份） |
| 运行日志 | `.runtime/paperclip/instances/pagentos/data/run-logs` |
| Codex 登录 | `.runtime/codex-home`（权限 700） |
| worktree | `.runtime/worktrees/agent/<任务编号>-<slug>` |
| pagent 配置 | `.runtime/pagent.env`（权限 600） |
| 服务日志 | `.runtime/logs/paperclip.log`（`start` 模式） |

`scripts/paperclip.sh` 为 Paperclip 进程设置的环境：`PAPERCLIP_HOME`、`PAPERCLIP_INSTANCE_ID=pagentos`、`CODEX_HOME=.runtime/codex-home`、`PAPERCLIP_CODEX_AUTH_CACHE=false`、`PAPERCLIP_TELEMETRY_DISABLED=1`、`DO_NOT_TRACK=1`、最小 `PATH`，并清除 `OPENAI_API_KEY`、`CODEX_API_KEY`、`ANTHROPIC_*`。

## 验证

```bash
uv run pytest -q                                  # 单元测试（含真实 codex sandbox 测试）
PAGENT_IT=1 uv run pytest -q -m integration       # 真实 Paperclip + 模拟执行者的集成测试
bin/pagent info                                   # Codex Engineer 应为 idle
```

## 备份与恢复演练

Paperclip 每小时自动备份数据库（纯 SQL，gzip），保留 30 天，写在实例目录 `data/backups`。这个目录和数据在同一块磁盘上，需要再复制一份到别处：

```bash
./scripts/paperclip.sh backup --to /Volumes/Backup/pagentos   # 立即备份到指定目录（外接硬盘、云盘同步目录等）
./scripts/paperclip.sh restore-drill                          # 恢复演练
```

- `backup` 调用 Paperclip 原生的 `paperclipai db:backup`。
- `restore-drill` 先做一次新备份，再用 Paperclip 自带的恢复函数（`@paperclipai/db` 的 `runDatabaseRestore`）恢复到临时的内嵌 PostgreSQL，并把公司、任务、代理、项目数量与运行中实例的 API 结果比对。它不连接、不修改运行中的数据库；结束后删除临时数据。
- 真正恢复时：停止 Paperclip，备份当前 `.runtime/paperclip/instances/pagentos/db` 目录，再把备份恢复到实例数据库。这一步会覆盖数据，需要人工确认后再做。

## 停止、升级、回滚

- 停止：`./scripts/paperclip.sh stop`（或停止前台进程）。重启后 Paperclip 会自动恢复运行状态，已完成任务不会重跑（见 `evals/simulated/README.md`）。
- 升级 Paperclip：修改 `deploy/paperclip/package.json` 版本 → `npm install` 生成新 lockfile → 先在副本数据目录验证 → 提交。升级前保留 `.runtime/paperclip` 的备份。
- 完全回滚：停止服务后删除 `.runtime/` 和 `deploy/paperclip/node_modules`；Hermes profile 用 `hermes profile delete pagentos` 删除。

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| `Cannot assign work to a paused agent` | Codex 代理未通过 Paperclip 的 harness 检查（通常是未登录） | `./scripts/paperclip.sh codex-login`，然后 `bin/pagent bootstrap` |
| `doctor` 报 Node 版本错误 | 没有使用项目内 Node | 通过 `scripts/paperclip.sh` 启动 |
| 验收器或 bootstrap 报 `codex link is broken` / `codex binary not found` | `.runtime/bin/codex` 链接失效，或 Paperclip 依赖未安装 | `./scripts/paperclip.sh ensure-codex`（`run` 启动时也会自动修复） |
| `Cross-issue writes need a run` | 代理 key 在心跳运行外修改任务 | 预期行为；`pagent cancel` 使用 board key |
