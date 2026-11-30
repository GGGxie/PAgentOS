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

# 4. 链接 Paperclip 依赖中固定版本的 Codex（模型来源见下文"Codex 的模型来源"）
./scripts/paperclip.sh link-codex

# 5. 启动 Paperclip（首次会自动 onboard 为 local_trusted）
./scripts/paperclip.sh start        # 后台；或 ./scripts/paperclip.sh run 前台
./scripts/paperclip.sh status

# 6. 测试仓库 + Paperclip 业务对象（可重复执行）；Codex 走公司网关
./scripts/make-sample-repo.sh
bin/pagent bootstrap --codex-base-url https://<网关>/v1 --codex-model <模型> --codex-api-key-file <key 文件>

# 7. Hermes profile（先看 dry run，确认后再 --apply）
integrations/hermes/setup-profile.sh
integrations/hermes/setup-profile.sh --apply
```

`bin/pagent bootstrap` 会创建或收敛：公司 `Personal Agent OS`、目标、默认项目 `sample-app`（工作区 + git worktree 策略）、代理 `Hermes`/`Codex Engineer`/`Acceptance Verifier`、两个 API key，并写入 `.runtime/pagent.env`（权限 600）。Codex 代理之前没通过 Paperclip 的检查时，重新运行 bootstrap 会触发一次重新检查；输出的 `agents` 是检查结果。

### Codex 的模型来源

这套部署按公司资源配置（见 [security.md](security.md)"资源归属"），Codex Engineer 通过公司提供的 LLM 网关调用模型。网关需要 OpenAI 兼容，并支持 Responses API：

```bash
mkdir -p ~/.config/pagentos && chmod 700 ~/.config/pagentos
# 把网关 key 单独写进这个文件（只有 key 一行），不要粘贴到聊天或命令行参数里
chmod 600 ~/.config/pagentos/codex-gateway.key
bin/pagent bootstrap --codex-base-url https://<网关>/v1 --codex-model <模型> \
  --codex-api-key-file ~/.config/pagentos/codex-gateway.key
```

- 网关地址和模型写入源文件（`PAGENT_CODEX_BASE_URL`、`PAGENT_CODEX_MODEL`），之后运行 bootstrap 可以不带这些参数。
- key 存为 Paperclip 公司 secret `pagent-codex-gateway-key`，Codex Engineer 通过 secret 引用读取。源文件和命令输出里都没有 key。key 文件只在首次运行和轮换时需要，导入后可以删除。
- 轮换：把新 key 写进文件，带 `--codex-api-key-file` 再运行一次 bootstrap。
- 网关地址必须是 HTTPS（回环地址除外）；key 文件可被其他用户读取时，bootstrap 会拒绝执行。
- 不配置网关时，Codex 使用自己的登录：先运行 `./scripts/paperclip.sh codex-login`（独立的 `CODEX_HOME`，ChatGPT 认证），再运行 `bin/pagent bootstrap`。这只适用于个人部署。

配置方式与取舍见 [ADR-0004](adr/0004-codex-execution-configuration.md) 的修订记录。

### 接入更多仓库

```bash
bin/pagent bootstrap --project my-service --repo ~/code/my-service            # 基础分支默认取仓库当前分支
bin/pagent bootstrap --project my-service --repo ~/code/my-service --base-ref develop
bin/pagent info                                                               # 查看全部项目
```

- 每个项目绑定一个本地仓库，worktree 从 `--base-ref` 创建，统一放在 `.runtime/worktrees`。项目已绑定其他仓库时 bootstrap 会报错，不会改绑。
- 项目信息只存在 Paperclip 中；pagent 按名称实时查询，本地只记录默认项目。
- Codex 对仓库只有 worktree 内的写权限，不会推送或合并；仓库的远端和凭证保持不变。

## 连接其他 Paperclip 实例（源）

**只连接资源归属相同的实例。** 公司与个人的模型资源必须严格隔离（[#15](https://github.com/GGGxie/PAgentOS/issues/15)）。任务描述、diff 和运行日志会在 Hermes、pagent 和 Paperclip 之间传递。这套 PAgentOS 按公司资源部署，它的源只能是公司资源上的 Paperclip，例如 zhongtai（[#32](https://github.com/GGGxie/PAgentOS/issues/32)）；不要接入个人机器上的实例。pagent 不检查源的归属，这条规则靠人工遵守。

一个**源**是一个 Paperclip 实例，加上 bootstrap 在其中创建的公司、项目、代理 ID 和 key。每个源一个文件（权限 600）：

| 源 | 文件 |
|---|---|
| `default` | `.runtime/pagent.env`（设置了 `PAGENT_ENV_FILE` 时用它指定的文件） |
| `<名称>` | `.runtime/sources/<名称>.env` |

- 选择顺序：`--source <名称>`（写在命令前后都可以）> 环境变量 `PAGENT_SOURCE` > `default`。
- 只有 `default` 允许用环境变量（`PAPERCLIP_API_URL`、`PAGENT_*`）覆盖文件里的值，和引入源之前的行为一致。具名源只读自己的文件，避免把一个实例的地址和另一个实例的 key 拼在一起。
- 指定的源不存在时直接报错，不回退到 `default`。
- 名称为 1–40 个小写字母、数字或 `-`。

```bash
bin/pagent source list                  # 每个源的地址、是否可达、版本、部署模式、key 是否被接受、公司
bin/pagent --source devbox info
PAGENT_SOURCE=devbox bin/pagent list
```

### 远程实例（例：另一台个人机器 devbox 的 3101 端口）

代理在 Paperclip 所在的机器上执行。bootstrap 写进代理配置的 codex 路径、验收器命令、仓库和 worktree 路径都是那台机器上的路径，所以 **bootstrap 必须在 Paperclip 主机上运行**，本机只导入它生成的文件。

1. 在 devbox 上按上文安装 PAgentOS（Paperclip 已在运行时跳过启动），然后 bootstrap：

   ```bash
   ./scripts/make-sample-repo.sh
   # local_trusted 模式：不需要 key
   bin/pagent bootstrap --url http://127.0.0.1:3101
   # authenticated 模式：需要实例管理员的 board key
   paperclipai auth login --api-base http://127.0.0.1:3101 --instance-admin   # key 保存在 ~/.paperclip/auth.json
   PAGENT_BOARD_API_KEY=<board key> bin/pagent bootstrap --url http://127.0.0.1:3101
   ```

   部署模式由 `/api/health` 的 `deploymentMode` 判断。输出中的 `agents` 是三个代理的就绪状态：`lifecycleError` 不为空（例如 Codex 未登录、命令在这台机器上不存在）时，处理后重新运行 bootstrap。

2. 在本机打开隧道，或使用 IDE 的端口转发：

   ```bash
   ssh -N -L 3101:127.0.0.1:3101 devbox
   ```

3. 复制配置并导入。临时文件里有 key，导入后删除：

   ```bash
   scp devbox:<PAgentOS 路径>/.runtime/pagent.env /tmp/devbox.env
   bin/pagent source add devbox --url http://127.0.0.1:3101 --from /tmp/devbox.env
   rm /tmp/devbox.env
   bin/pagent source list                # devbox 应为 reachable: true、auth: ok
   ```

   `--url` 是本机访问该实例的地址，替换文件中主机自己的地址。只导入 pagent 的配置项，其余忽略；同名源已存在时需要 `--force` 才覆盖。

4. 让 Hermes 默认使用这个源：`integrations/hermes/setup-profile.sh --source devbox --apply`（在 profile 的 `.env` 中写入 `PAGENT_SOURCE`）。

限制：

- 任务、仓库、worktree 和验收都在 Paperclip 主机上。本机的 Hermes 读不到远程仓库（`pagent info` 中 `repo_local: false`），只能根据用户描述写验收标准。
- 不要在本机对导入的源运行 bootstrap，它会把本机路径写进远程实例的代理配置。主机路径在本机不存在时，bootstrap 会在调用 Paperclip 之前报错。
- authenticated 模式下的 bootstrap 只有单元测试，尚未在真实实例上验证（[#32](https://github.com/GGGxie/PAgentOS/issues/32)）。

### 同一台机器上的多个实例

每个实例使用自己的端口、数据目录、仓库和 worktree 目录。两个实例的任务编号都从 `PER-1` 开始，共用一个仓库会产生同名分支 `agent/PER-N-…`。具名源默认使用 `.runtime/repos/sample-app-<名称>` 和 `.runtime/worktrees-<名称>`：

```bash
PAPERCLIP_HOME=$PWD/.runtime/paperclip-second PAPERCLIP_INSTANCE_ID=second PORT=3110 ./scripts/paperclip.sh run   # 首次运行会 onboard 并打开浏览器
PAGENT_REPO_PATH=$PWD/.runtime/repos/sample-app-second ./scripts/make-sample-repo.sh
bin/pagent --source second bootstrap --url http://127.0.0.1:3110
```

### 源地址被其他服务占用

Paperclip 发现端口被占用时会改用下一个空闲端口，源文件里的地址不会跟着变。实测：IDE 把 zhongtai（公司机器）的 Paperclip 转发到本机 3100 后，本机实例启动在 3102，`default` 源的 3100 指向了 zhongtai。本机 Paperclip 停止时也一样：只要转发还占着 3100，`default` 源上的命令就会把本机实例的 key 发到 zhongtai。使用 pagent 前先把这类转发改到其他本机端口。源地址指向别的实例时：

- 普通命令因为 key 不被接受而失败（HTTP 401），输出提示检查 `pagent source list`；
- bootstrap 发现源记录的公司在目标实例上不存在，在任何写操作之前停止。

看启动日志的 `Server` 行确认本机实例的实际端口，然后二选一：释放端口后重启 Paperclip；或运行 `bin/pagent bootstrap --url http://127.0.0.1:<实际端口>` 改写 `default` 的地址（同一个实例，公司校验会通过）。

## 运行时布局

| 项 | 值 |
|---|---|
| Paperclip UI / API | `http://127.0.0.1:3100`（只监听回环地址；端口被占用时 Paperclip 自动改用下一个空闲端口） |
| 内嵌 PostgreSQL | `127.0.0.1:54329`，数据在 `.runtime/paperclip/instances/pagentos/db` |
| Paperclip 配置 | `.runtime/paperclip/instances/pagentos/config.json` |
| 数据库备份 | `.runtime/paperclip/instances/pagentos/data/backups`（Paperclip 每小时自动备份） |
| 运行日志 | `.runtime/paperclip/instances/pagentos/data/run-logs` |
| Codex 登录 | `.runtime/codex-home`（权限 700） |
| worktree | `.runtime/worktrees/agent/<任务编号>-<slug>`；具名源为 `.runtime/worktrees-<名称>/…` |
| pagent 配置 | `default` 源：`.runtime/pagent.env`；具名源：`.runtime/sources/<名称>.env`（均为权限 600） |
| 服务日志 | `.runtime/logs/paperclip.log`（`start` 模式） |

`scripts/paperclip.sh` 为 Paperclip 进程设置的环境：`PAPERCLIP_HOME`、`PAPERCLIP_INSTANCE_ID=pagentos`、`CODEX_HOME=.runtime/codex-home`、`PAPERCLIP_CODEX_AUTH_CACHE=false`、`PAPERCLIP_TELEMETRY_DISABLED=1`、`DO_NOT_TRACK=1`、最小 `PATH`，并清除 `OPENAI_API_KEY`、`CODEX_API_KEY`、`ANTHROPIC_*`，以及 `PAPERCLIP_API_URL`、`PAPERCLIP_API_KEY` 和全部 `PAGENT_*`。Paperclip 会把自身环境中的 `PAPERCLIP_API_URL` 当作交给代理的 API 地址，`PAGENT_*` 里有 key，都不能从启动它的 shell 带进去。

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
| `Cannot assign work to a paused agent` | Codex 代理未通过 Paperclip 的 harness 检查：网关地址、模型或 key 不对；不用网关时是未登录 | 看 bootstrap 输出中 Codex Engineer 的 `lifecycleError`；改正后重新运行 bootstrap（换 key 时带 `--codex-api-key-file`）；不用网关时先 `./scripts/paperclip.sh codex-login` |
| `doctor` 报 Node 版本错误 | 没有使用项目内 Node | 通过 `scripts/paperclip.sh` 启动 |
| 验收器或 bootstrap 报 `codex link is broken` / `codex binary not found` | `.runtime/bin/codex` 链接失效，或 Paperclip 依赖未安装 | `./scripts/paperclip.sh ensure-codex`（`run` 启动时也会自动修复） |
| `Cross-issue writes need a run` | 代理 key 在心跳运行外修改任务 | 预期行为；`pagent cancel` 使用 board key |
| 命令返回 HTTP 401，提示检查 `pagent source list` | 源地址指向了另一个实例（端口被转发占用），或 key 已撤销 | `pagent source list` 查看该源的 `deployment_mode` 与 `auth`；见上文"源地址被其他服务占用" |
| bootstrap 报 `company … does not exist at …` | 同上，或实例被重置 | 地址正确且实例确实重置过时，删除该源文件后重新 bootstrap |
| 代理运行失败：`Agent token did not verify` | Paperclip 进程环境里有指向别处的 `PAPERCLIP_API_URL`，代理把请求发到了另一个实例 | 用 `scripts/paperclip.sh` 启动（会清除该变量） |
| `unknown Paperclip source '<名称>'` | `--source` 或 `PAGENT_SOURCE` 指定的源文件不存在 | `pagent source list` 查看已有的源；不会回退到 `default` |
