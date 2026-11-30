# 部署（Phase 1，单台机器）

所有组件运行在同一台机器上，有两种方式：

- 宿主机安装（从"前置条件"到"备份与恢复演练"）：Mac，用于开发本项目。全部组件和状态都在项目目录内，不修改 Homebrew、全局 PATH、shell 配置或 `~/.codex`。
- Docker Compose（见"开发机（Docker Compose）"）：开发机，日常使用。系统的 glibc 太旧，Paperclip 只能用官方镜像运行（[ADR-0007](adr/0007-container-deployment.md)）。

## 前置条件

| 依赖 | 版本 | 说明 |
|---|---|---|
| macOS arm64 | — | 已验证环境。Linux 需要 glibc ≥ 2.28（Node 24 官方二进制的要求，`install-node.sh` 会检查）；更旧的 Linux（如开发机的 CentOS 7）用 Docker Compose 部署 |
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

- 网关地址和模型写入 `.runtime/pagent.env`（`PAGENT_CODEX_BASE_URL`、`PAGENT_CODEX_MODEL`），之后运行 bootstrap 可以不带这些参数。
- key 存为 Paperclip 公司 secret `pagent-codex-gateway-key`，Codex Engineer 通过 secret 引用读取。`pagent.env` 和命令输出里都没有 key。key 文件只在首次运行和轮换时需要，之后可以删除。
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

## 部署位置

pagent、Paperclip、Codex 和验收器运行在同一台机器上：bootstrap 写进代理配置的是这台机器上的路径，验收器要在任务的 worktree 里跑测试。日常使用部署在开发机上（Linux，多人共用，见下文"开发机（Docker Compose）"和 [#34](https://github.com/GGGxie/PAgentOS/issues/34)）；Mac 只用于开发本项目（单元测试、模拟流水线）。

### 端口

Paperclip 自己遇到端口被占用时，会悄悄换到下一个空闲端口，而 `.runtime/pagent.env` 里的地址不会跟着变。实测：IDE 把开发机上的 Paperclip 转发到本机 3100 后，本机实例启动在了 3102，pagent 连到了开发机。所以 `scripts/paperclip.sh start|run` 发现端口被占用时直接拒绝启动。换端口：

```bash
PORT=3200 ./scripts/paperclip.sh start                   # 写入实例配置，之后不带 PORT 也用 3200
bin/pagent bootstrap --url http://127.0.0.1:3200         # 同一个实例，公司校验会通过
```

如果地址已经指向了别的实例：普通命令会因为 key 不被接受而失败（HTTP 401，输出提示检查地址）；bootstrap 发现配置中的公司在目标实例上不存在，会在任何写操作之前停止。

## 开发机（Docker Compose）

Paperclip 运行在官方镜像里，pagent、bootstrap 和 Hermes 在宿主机上运行，宿主机路径按相同路径挂进容器。设计与取舍见 [ADR-0007](adr/0007-container-deployment.md)。

前置条件：Docker 和 docker-compose（1.18 即可）；uv；git 2.28+，在 PATH 中排在 `/usr/bin/git` 之前；安装时能访问 registry.npmjs.org 和 PyPI，本机没有镜像时还要能访问 ghcr.io。

```bash
git clone https://github.com/GGGxie/PAgentOS.git ~/PAgentOS && cd ~/PAgentOS

# 1. 不需要 sudo，可重复执行：.venv、数据目录（Codex、测试仓库、worktree）、deploy/docker/.env 和 paperclip.env
scripts/docker-setup.sh

# 2. 启动（docker 需要 sudo）
(cd deploy/docker && sudo docker-compose up -d)

# 3. 检查容器里的 Codex 沙箱：运行 docker-setup.sh 最后打印的 docker exec 命令。
#    不可用时按 docker-compose.yml 中 security_opt 注释的方案 A 或 B 处理（取舍见 ADR-0007）

# 4. 浏览器：把开发机的 3100 端口转发到本地，打开 http://localhost:3100，注册账号并认领实例（成为第一个管理员）

# 5. 实例管理员的 board key：命令打印一个链接，在已登录的浏览器里批准
bin/pagent board-login

# 6. 业务对象与代理。Codex 走公司网关（key 文件权限 600）；选了方案 B 时加 --isolation container
bin/pagent bootstrap --codex-base-url https://<网关>/v1 --codex-model <模型> --codex-api-key-file <key 文件>

# 7. 验证
uv run pytest -q
PAGENT_IT=1 uv run pytest -q -m integration
bin/pagent info
```

| 项 | 位置 |
|---|---|
| Paperclip 数据：数据库、secret 主密钥、运行日志、自动备份 | Docker 数据卷 `pagentos-paperclip-<用户名>-data`（容器内 `/paperclip/instances/default`） |
| Compose 变量 | `deploy/docker/.env`：路径、uid/gid、端口，不含密钥；`docker-setup.sh` 每次运行都重新生成 |
| Paperclip 签名密钥 | `deploy/docker/paperclip.env`（权限 600）：只生成一次，更换会让所有登录失效 |
| 数据目录 | `~/pagentos-data`（权限 700）：`bin/codex`（指向 `codex-0.160.0/`）、`repos/`、`worktrees/` |
| pagent 配置 | `.runtime/pagent.env`（权限 600）：board key、Hermes key、各对象 ID |

- 端口与浏览器地址：`PAGENTOS_PORT=<端口>`，以及浏览器经端口转发用其他本地端口访问时的 `PAGENTOS_TRUSTED_ORIGINS=http://localhost:<本地端口>`，作为 `docker-setup.sh` 的环境变量传入，再执行 `sudo docker-compose up -d` 重建容器。端口不是 3100 时，`board-login` 和 `bootstrap` 加 `--url http://127.0.0.1:<端口>`。
- 接入更多仓库：先 clone 到数据目录，例如 `git clone <地址> ~/pagentos-data/repos/my-service`，再 `bin/pagent bootstrap --project my-service --repo ~/pagentos-data/repos/my-service`。容器看不到数据目录以外的路径，bootstrap 会拒绝。
- board key 30 天过期。`pagent cancel` 或 bootstrap 报 key 被拒绝时，重新运行 `bin/pagent board-login`。
- 备份：Paperclip 每小时自动备份到数据卷里的 `/paperclip/instances/default/data/backups`。复制到别处：`sudo docker cp pagentos-paperclip-<用户名>:/paperclip/instances/default/data/backups <目录>`。`scripts/paperclip.sh backup` 和 `restore-drill` 只适用于宿主机安装。
- 停止与升级：`sudo docker-compose stop` 停止；`sudo docker-compose down` 删除容器，数据卷保留（不要加 `-v`）。升级时同时修改 compose 文件中的镜像版本和 `deploy/paperclip/package.json`（含 lockfile），先复制一份备份，再运行 `scripts/docker-setup.sh`（安装新 lockfile 对应的 Codex）和 `sudo docker-compose up -d`。
- 完全移除：`sudo docker-compose down` 后，确认数据不再需要，再删除数据卷（`sudo docker volume rm pagentos-paperclip-<用户名>-data`，会删除全部任务记录）和数据目录。

## 运行时布局（宿主机安装）

| 项 | 值 |
|---|---|
| Paperclip UI / API | `http://127.0.0.1:3100`（只监听回环地址；端口保存在实例配置里，`PORT=<端口>` 启动时更换，见"端口"） |
| 内嵌 PostgreSQL | `127.0.0.1:54329`，数据在 `.runtime/paperclip/instances/pagentos/db` |
| Paperclip 配置 | `.runtime/paperclip/instances/pagentos/config.json` |
| 数据库备份 | `.runtime/paperclip/instances/pagentos/data/backups`（Paperclip 每小时自动备份） |
| 运行日志 | `.runtime/paperclip/instances/pagentos/data/run-logs` |
| Codex 登录 | `.runtime/codex-home`（权限 700） |
| worktree | `.runtime/worktrees/agent/<任务编号>-<slug>` |
| pagent 配置 | `.runtime/pagent.env`（权限 600） |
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
| 命令返回 HTTP 401，提示检查地址 | `pagent.env` 里的地址指向了另一个实例（端口被转发占用），或 key 已撤销 | 见上文"端口" |
| `port … is already in use` | 端口被其他程序或端口转发占用 | 释放端口，或 `PORT=<端口> ./scripts/paperclip.sh start` 后 `bin/pagent bootstrap --url …` |
| bootstrap 报 `company … does not exist at …` | 同上，或实例被重置 | 地址正确且实例确实重置过时，删除 `.runtime/pagent.env` 后重新 bootstrap |
| 代理运行失败：`Agent token did not verify` | Paperclip 进程环境里有指向别处的 `PAPERCLIP_API_URL`，代理把请求发到了另一个实例 | 用 `scripts/paperclip.sh` 启动（会清除该变量） |
| `docker-compose up` 报 `port is already allocated` | 开发机上 3100 已被占用（例如另一个 Paperclip 容器） | 停掉占用者，或换端口（见"开发机（Docker Compose）"） |
| 注册或登录报 `Invalid origin` | 浏览器经端口转发用了其他本地端口 | `PAGENTOS_TRUSTED_ORIGINS=http://localhost:<本地端口> scripts/docker-setup.sh`，再 `sudo docker-compose up -d` |
| `board-login` 报 `has no instance admin yet` | 实例还没有管理员 | 在浏览器里注册并认领实例 |
| bootstrap 报 `not under <数据目录>` | 仓库路径，或 `pagent.env` 里保存的路径，不在数据目录中 | 把仓库 clone 到数据目录；删除 `pagent.env` 中过期的路径 |
| 验收命令退出码 101，输出里有 bubblewrap 的错误 | 容器里不能创建 user namespace，Codex 沙箱启动不了 | 见 ADR-0007 的方案 A、B |
