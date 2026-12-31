# 部署（Phase 1，单台机器）

所有组件运行在同一台机器上。所有机器都用 authenticated 模式，状态都在数据目录（`PAGENTOS_DATA_DIR`，默认 `~/pagentos-data`，权限 700）里（[ADR-0008](adr/0008-twin-and-work-tool.md)）。部署形态有两种：

- 宿主机安装：Mac。Paperclip 由 `scripts/paperclip.sh` 管理，Node 和依赖装在项目内，不修改 Homebrew、全局 PATH、shell 配置或 `~/.codex`。
- Docker Compose：Linux 开发机。系统的 glibc 太旧，Paperclip 只能用官方镜像运行（[ADR-0007](adr/0007-container-deployment.md)）。

## 前置条件

| 依赖 | 版本 | 说明 |
|---|---|---|
| macOS arm64 或 Linux | — | 在 macOS arm64 上验证过。Linux 上做宿主机安装需要 glibc ≥ 2.28（Node 24 官方二进制的要求），2026-12-31 在 Debian 13 容器里实测过 `scripts/paperclip.sh install` / `start`、apply、备份恢复和集成测试；但 `setup.sh` 在 Linux 上总是走 Docker 部署，宿主机安装要按下面"宿主机安装"分步执行。更旧的 Linux（如开发机的 CentOS 7）用 Docker 部署 |
| git | 2.28+ | Linux 上要排在 `/usr/bin/git` 之前 |
| uv | 0.9+ | `bin/pagentos` 的 Python 环境（Python 3.11，由 uv 管理） |
| Docker、docker-compose | 20.10、1.18+ | 只用于 Docker 部署。用户不在 docker 组里时，docker 命令要用 sudo |
| Hermes | 最新版（实测 v0.23.5、v1.1.2） | 需要 MCP 的 OAuth 设备码登录（`hermes mcp login --flow`）。Mac 上 `setup.sh` 会询问是否安装或升级；开发机（glibc 2.17）装不了最新版，用官方镜像在容器里运行，见下面"开发机" |
| 网络 | nodejs.org、registry.npmjs.org、PyPI；Docker 部署还要 ghcr.io | 只在安装时需要 |

Codex 不需要单独安装：使用 Paperclip 依赖中固定的 0.160.0，链接为 `<数据目录>/bin/codex`。

## 一键部署

```bash
scripts/setup.sh [--yes] [--skip-hermes] [--restore BACKUP] [--codex-api-key-file FILE] [--isolation container]
```

`setup.sh` 按下面的顺序执行，可以重复运行，已完成的步骤会跳过：

1. `uv sync`。
2. 部署 Paperclip。
   - Mac：`scripts/paperclip.sh check-install` 检查安装是否完整，不完整时安装固定版本；`--restore` 时先恢复备份；创建测试仓库 `repos/sample-app`；启动。
   - Linux：`scripts/docker-setup.sh`；`--restore` 时在第一次创建容器之前把备份恢复到新的数据卷；询问后执行 `docker-compose up -d`（用户不在 docker 组里时用 sudo）；服务器回答后检查容器里的 Codex 沙箱。
3. 第一次部署时，等你在浏览器里打开 `http://localhost:<端口>`，注册并认领实例，成为第一个管理员。认领后 Paperclip 会打开新公司的引导向导：不要走它。向导的第一步（给公司起名）就会建一个公司和一个没配置完的代理，第二步是 "Connect a model"。PAgentOS 的公司（Personal Agent OS）和两个代理由第 5 步的 apply 创建，用 `pagentos.yaml` 里的网关。向导已经建了公司时，把那个公司归档（`PATCH /api/companies/<id>`，`{"status": "archived"}`），否则浏览器每次打开都会回到向导（2026-12-29 实测）。
4. `bin/pagentos board-login`：打印一个链接，在已登录的浏览器里批准。保存的 key 还有效时跳过。
5. `bin/pagentos apply`。
6. 配置 Hermes（`--skip-hermes` 时跳过）。
   - Mac：Hermes 没有安装或版本太旧时，询问是否安装或执行 `hermes update`。
   - Linux：Hermes 的容器（`deploy/hermes`）没有运行时，询问后先把 Hermes 主目录打包备份（不含宿主机安装的代码目录 `hermes-agent`），再启动容器。之后的命令都通过 `bin/hermes` 在容器里运行，连接配置或登录变了时自动重启容器里的 gateway。
   - 询问后，把连接配置合并进 `~/.hermes/config.yaml`，原文件保留为 `config.yaml.bak-<时间>`。
   - 执行 `hermes mcp login paperclip --flow device`，在浏览器里打开它打印的地址，输入显示的代码，选公司并批准（Hermes 等 5 分钟）。
7. 自检：`bin/pagentos info`、`hermes mcp test paperclip`。

`--yes` 跳过询问，浏览器里的三次确认仍要人来做。端口不是 3100 时，宿主机安装在运行前设置 `PORT=<端口>`，Docker 部署设置 `PAGENTOS_PORT=<端口>`。

Hermes gateway（飞书）正在运行时，合并配置后执行 `hermes gateway restart`，它才会加载 Paperclip 的工具和技能（开发机的容器里由 `setup.sh` 自动重启）。

### 模型网关

这套部署按公司资源配置（见 [security.md](security.md)"资源归属"）：Codex Engineer 和 QA Reviewer 通过公司的 LLM 网关调用模型。网关需要 OpenAI 兼容，并支持 Responses API。

```bash
cp paperclip/pagentos.example.yaml ~/pagentos-data/pagentos.yaml   # 填写 codexGateway 的 baseUrl 和 model
mkdir -p ~/.config/pagentos && chmod 700 ~/.config/pagentos
# 把 key 单独写进这个文件（只有 key 一行），不要粘贴到聊天或命令行参数里
chmod 600 ~/.config/pagentos/codex-gateway.key
bin/pagentos apply --codex-api-key-file ~/.config/pagentos/codex-gateway.key
```

- key 存为 Paperclip 公司 secret `pagentos-codex-gateway-key`，代理通过 secret 引用读取。`pagentos.yaml`、`.runtime/pagentos.env` 和命令输出里都没有 key。key 文件只在第一次和轮换时需要。
- 轮换：把新 key 写进文件，再带 `--codex-api-key-file` 运行一次 apply。
- 网关地址必须是 HTTPS（回环地址除外）。key 文件能被其他用户读取时，apply 拒绝执行。
- 不配置网关时，Codex 使用自己的登录：宿主机安装运行 `scripts/paperclip.sh codex-login`（`CODEX_HOME=<数据目录>/codex-home`，与 `~/.codex` 隔离）。这只适用于使用个人资源的部署。

### 接入更多仓库

```bash
git clone <地址> ~/pagentos-data/repos/my-service
# 在 ~/pagentos-data/pagentos.yaml 的 projects 下加上：
#   - name: my-service
#     repo: repos/my-service
#     baseRef: main          # 不写时用仓库当前的分支
bin/pagentos apply
```

- 每个项目绑定一个仓库。任务的 worktree 从 `baseRef` 创建，放在 `<数据目录>/worktrees`。
- 宿主机安装也可以写数据目录以外的绝对路径。Docker 部署的容器只看得到数据目录，apply 会拒绝外面的路径。备份只包含 `<数据目录>/repos`，backup 的输出会列出没有包含的项目。
- Codex 只能写 worktree，不会推送或合并；仓库的远端和凭证保持不变。

## 宿主机安装（Mac）

`setup.sh` 做的事，也可以分步执行：

```bash
./scripts/install-node.sh                # 项目内 Node 24（SHA256 校验）
./scripts/paperclip.sh install           # npm ci 固定版本，补齐内嵌 PostgreSQL 的符号链接，链接 codex
uv sync
./scripts/make-sample-repo.sh            # 测试仓库 ~/pagentos-data/repos/sample-app
./scripts/paperclip.sh start             # 后台运行；第一次会 onboard（authenticated，只监听 127.0.0.1）
# 浏览器打开 http://localhost:3100，注册并认领实例
bin/pagentos board-login
bin/pagentos apply
bin/pagentos hermes-config --dry-run     # 看会改什么；确认后去掉 --dry-run 再运行一次（修改 ~/.hermes/config.yaml）
hermes mcp login paperclip --flow device
```

### 运行时布局

| 项 | 位置 |
|---|---|
| Paperclip UI / API | `http://localhost:3100` / `http://127.0.0.1:3100`，只监听回环地址 |
| Assistant MCP | `http://localhost:3100/mcp/paperclip` |
| 实例 | `~/pagentos-data/paperclip/instances/pagentos/`：`config.json`、`db/`（内嵌 PostgreSQL）、`secrets/master.key`、`.env`（签名密钥）、`companies/`（托管指令）、`data/`（附件、运行日志、自动备份） |
| 服务器输出、pid | `~/pagentos-data/paperclip/paperclip.log`、`paperclip.pid`（`start` 模式） |
| Codex | `~/pagentos-data/bin/codex`（指向 Paperclip 依赖中的 0.160.0）；`~/pagentos-data/codex-home`（不用网关时的登录） |
| 本机设置 | `.runtime/pagentos.env`（权限 600）：Paperclip 地址、board key、公司 ID、数据目录 |

`scripts/paperclip.sh` 给 Paperclip 进程设置这些环境变量：
- `PAPERCLIP_HOME=<数据目录>/paperclip`、`PAPERCLIP_INSTANCE_ID=pagentos`
- authenticated + private 模式、`HOST=127.0.0.1`、`PAPERCLIP_PUBLIC_URL=http://localhost:<端口>`
- `CODEX_HOME`、`PAPERCLIP_CODEX_AUTH_CACHE=false`、关闭遥测、最小的 `PATH`

同时清除 `OPENAI_API_KEY`、`CODEX_API_KEY`、`ANTHROPIC_*`、`PAPERCLIP_API_URL`、`PAPERCLIP_API_KEY` 和全部 `PAGENTOS_*`。Paperclip 会把环境中的 `PAPERCLIP_API_URL` 当作交给代理的 API 地址，`PAGENTOS_*` 里有 board key，这些都不能从启动它的 shell 带进去。部署模式、地址和端口也会写进实例配置，所以直接运行 `paperclipai` 也不会回到 local_trusted。

### 端口

Paperclip 遇到端口被占用时，会悄悄换到下一个空闲端口，而 `.runtime/pagentos.env` 里的地址不会跟着变。实测：IDE 把开发机上的 Paperclip 转发到本机 3100 后，本机实例启动在了 3102，命令连到了开发机。所以 `scripts/paperclip.sh start|run` 发现端口被占用时直接拒绝启动。换端口：

```bash
PORT=3200 ./scripts/paperclip.sh start                 # 写入实例配置，之后不带 PORT 也用 3200
bin/pagentos apply --url http://127.0.0.1:3200         # 保存新地址
bin/pagentos hermes-config                             # MCP 的地址跟着端口变
hermes mcp login paperclip --flow device               # 令牌绑定在原来的地址上，要重新登录
```

地址指向了别的实例时：命令会因为 key 不被接受而失败（HTTP 401，输出里提示检查地址）；apply 发现保存的公司在目标实例上不存在，会在任何写操作之前停止。

## 开发机（Docker Compose）

Paperclip 运行在官方镜像里，Hermes 也运行在它自己的官方镜像里（见下面"Hermes 的容器"）；`bin/pagentos` 在宿主机上运行。Paperclip 的数据目录按相同路径挂进容器，容器看不到宿主机主目录，本仓库里只看得到只读的入口脚本 `deploy/docker/pagentos-entrypoint.sh`。设计与取舍见 [ADR-0007](adr/0007-container-deployment.md)。下面的 docker 命令在用户不在 docker 组里时要加 sudo（`setup.sh` 会自己判断）。

```bash
git clone https://github.com/GGGxie/PAgentOS.git ~/PAgentOS && cd ~/PAgentOS
scripts/setup.sh
```

分步执行：

```bash
scripts/docker-setup.sh                         # 不需要 sudo：.venv、数据目录（codex、测试仓库、worktree）、.env、paperclip.env
(cd deploy/docker && docker-compose up -d)
# 运行 docker-setup.sh 最后打印的 docker exec 命令，检查容器里的 Codex 沙箱。
# compose 已经按方案 A 关闭了容器的 seccomp 过滤；仍然不可用时按 security_opt 注释里的方案 B 处理（取舍见 ADR-0007）
# 浏览器：把开发机的 3100 端口转发到本地，打开 http://localhost:3100，注册并认领实例（转发打不开时见下面的"浏览器访问"）
bin/pagentos board-login
bin/pagentos apply --codex-api-key-file <key 文件>   # 先写好 ~/pagentos-data/pagentos.yaml；选了方案 B 时加 --isolation container
```

| 项 | 位置 |
|---|---|
| Paperclip 数据：数据库、secret 主密钥、托管指令、运行日志、自动备份 | Docker 数据卷 `pagentos-paperclip-<用户名>-data`（容器内 `/paperclip/instances/default`） |
| Compose 变量 | `deploy/docker/.env`：路径、uid/gid、端口，不含密钥。`docker-setup.sh` 每次运行都重新生成 |
| Paperclip 签名密钥 | `deploy/docker/paperclip.env`（权限 600）。只生成一次，更换会让所有登录失效 |
| 数据目录 | `~/pagentos-data`（权限 700）：`bin/codex`（指向 `codex-0.160.0/`）、`repos/`、`worktrees/`、`pagentos.yaml` |
| 本机设置 | `.runtime/pagentos.env`（权限 600）：board key、地址、公司 ID |

- 端口与浏览器地址：作为 `docker-setup.sh` 的环境变量传入 `PAGENTOS_PORT=<端口>`。浏览器经端口转发用其他本地端口访问时，再传入 `PAGENTOS_TRUSTED_ORIGINS=http://localhost:<本地端口>`。然后执行 `docker-compose up -d` 重建容器。端口不是 3100 时，`board-login` 加 `--url http://127.0.0.1:<端口>`。
- 入口脚本：compose 让容器先运行 `pagentos-entrypoint.sh`，再运行镜像自己的入口和命令。镜像的 `/app/node_modules` 属于 uid 1000，`USER_UID` 设为宿主机用户时，服务器创建内嵌 PostgreSQL 的库链接失败（`EACCES`），启动不了；这个脚本以 root 先建好链接。升级镜像时核对 compose 里的 `command` 与新镜像的 `ENTRYPOINT` + `CMD` 相同（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）。
- Codex 沙箱：Docker 默认的 seccomp 配置不允许 bubblewrap 创建 namespace（开发机上实测）。compose 按 ADR-0007 的方案 A（2026-12-29 用户选定）设置 `security_opt: seccomp=unconfined`，开发机上 `setup.sh` 的检查通过。代价是容器里的进程不再受 seccomp 过滤，见 [security.md](security.md) 已知缺口 7。
- 在同一台机器上再起一套（例如在临时克隆里验证部署）：运行 `docker-setup.sh` 或 `setup.sh` 时设置 `PAGENTOS_DOCKER_NAME=<另一个名字>`，同时换 `PAGENTOS_DATA_DIR` 和 `PAGENTOS_PORT`。容器、数据卷和 Compose 项目名默认都带用户名，不换名字会用上正式部署的容器和数据卷。
- Hermes 要和 Paperclip 在同一台机器上，或者把端口按相同的端口号转发到 Hermes 所在的机器：MCP 的地址绑定在 `http://localhost:<端口>` 上（这种转发没有实测）。
- 仓库放在数据目录下：`git clone <地址> ~/pagentos-data/repos/<名称>`，再写进 `pagentos.yaml`。
- board key 30 天过期；命令报 key 被拒绝时，重新运行 `bin/pagentos board-login`。
- 备份与恢复：和宿主机安装一样用 `bin/pagentos backup`、`drill`、`restore`，不同的地方见下面"备份、恢复与迁移"的"Docker 部署"。Paperclip 另外每小时在数据卷里自动备份数据库（`/paperclip/instances/default/data/backups`），和数据卷在同一块盘上，代替不了 `backup`。
- 停止与升级：`docker-compose stop` 停止；`docker-compose down` 删除容器，数据卷保留（不要加 `-v`）。升级时同时修改 compose 文件中的镜像版本和 `deploy/paperclip/package.json`（含 lockfile），先 `bin/pagentos backup`，再运行 `scripts/docker-setup.sh`（安装新 lockfile 对应的 Codex）和 `docker-compose up -d`。新版本的服务器启动时自动执行数据库迁移，不询问。升级后数据库就是新版本的格式：backup 记下的是容器实际运行的版本（镜像里的 `PAPERCLIP_BUILD_VERSION`），不是 `package.json` 里的；restore 拒绝恢复比 compose 文件里固定的版本更新的备份。2026-12-31 在临时部署上从 2026.1117.0 原地升级到 2026.1221.0 实测，评估见 [#44](https://github.com/GGGxie/PAgentOS/issues/44)。
- 完全移除：`docker-compose down` 后，确认数据不再需要，再删除数据卷（`docker volume rm pagentos-paperclip-<用户名>-data`，会删除全部任务记录）和数据目录。

### Hermes 的容器

开发机装不了最新版 Hermes：v1.1.2 的 lockfile 只支持 Python 3.14，Pillow 13 和 pillow-heif 1.9 的 Linux 预编译包要求 glibc 2.28，CentOS 7 是 2.17，`uv sync` 改为从源码编译并失败。所以 Hermes 用官方镜像 `nousresearch/hermes-agent` 在容器里运行（[#52](https://github.com/GGGxie/PAgentOS/issues/52)）。`setup.sh` 第 6 步会启动它；分步执行：

```bash
scripts/docker-setup.sh                                  # 同时写出 deploy/hermes/.env
mkdir -p ~/.hermes && chmod 700 ~/.hermes                # 不存在时 docker 会以 root 创建
(cd deploy/hermes && docker-compose up -d)
bin/pagentos hermes-config                               # 在宿主机上改 ~/.hermes/config.yaml
bin/hermes mcp login paperclip --flow device             # 在浏览器里批准
bin/hermes gateway restart                               # 让常驻的 gateway 加载 Paperclip 的工具
bin/hermes mcp test paperclip
```

| 项 | 内容 |
|---|---|
| 镜像 | `deploy/hermes/docker-compose.yml` 按版本和 digest 固定（v1.1.2） |
| Hermes 主目录 | 宿主机的 `~/.hermes`（`PAGENTOS_HERMES_HOME` 可以换）挂到容器的 `/opt/data`：配置、`.env`、会话、记忆、技能、MCP 令牌。容器启动时把里面的文件升级到镜像的版本，同步内置技能，安装默认插件 |
| 技能目录 | 本仓库的 `hermes/skills` 按相同路径只读挂载，`skills.external_dirs` 写的就是这个路径 |
| 网络 | host 网络：Paperclip 只监听 `127.0.0.1`，MCP 地址是 `http://localhost:3100/mcp/paperclip` |
| 用户 | `HERMES_UID`/`HERMES_GID` 设为宿主机用户，写出的文件属于宿主机用户 |
| 命令行 | `bin/hermes <参数>` 等于在容器里运行 `hermes <参数>`；不带参数是对话。把 `~/.local/bin/hermes` 换成指向它的链接后，照常敲 `hermes` 即可 |
| 端口 | gateway 在 `127.0.0.1:8642` 上提供 API 和健康检查；没有 `API_SERVER_KEY` 时 API 请求返回 401，只有 `/health` 不需要认证（2026-12-29 实测） |

- 宿主机上原来装的 hermes 不要再用：两个 Hermes 不能同时使用同一个主目录，旧版本也读不懂升级后的配置。开发机上的做法：`mv ~/.local/bin/hermes ~/.local/bin/hermes.host-<版本>`，再 `ln -s <本仓库>/bin/hermes ~/.local/bin/hermes`。
- 容器只能看到 Hermes 主目录和技能目录，看不到 `~/pagentos-data` 里的仓库。这是有意的：代码由 Paperclip 里的 Codex Engineer 读写，Hermes 只写任务、读记录。所以 Hermes 写的验收命令没有在代码上试过，可能和仓库的实际状态不符；Codex Engineer 发现验收命令在基线上就过不了时，会把任务设为 `blocked` 并说明原因，告诉 Hermes 怎么改即可（2026-12-29 实测，PER-3）。
- 第一次启动容器前，`setup.sh` 把主目录打包到 `~/.hermes.bak-<时间>.tar.gz`（权限 600，不含代码目录 `hermes-agent`）。回到宿主机安装：`docker-compose down`，把这个包解回 `~/.hermes`。
- gateway 由镜像里的 s6 守护，`bin/hermes gateway restart` 只重启 gateway，不重建容器。
- 升级：改 compose 文件里的版本和 digest，先在临时主目录上验证（`PAGENTOS_DOCKER_NAME`、`PAGENTOS_DATA_DIR`、`PAGENTOS_PORT`、`PAGENTOS_HERMES_HOME` 都换成临时的，在临时克隆里运行 `setup.sh`），再 `docker-compose up -d`。

### 浏览器访问

Paperclip 只监听开发机的 `127.0.0.1:3100`，浏览器要经端口转发访问，而且本地端口必须也是 3100：Paperclip 只接受来自 `http://localhost:3100` 的登录和批准请求。

2026-12-29 实测，Kiro 的端口转发显示已转发 3100，但请求没有到达开发机（开发机上抓包看不到连接）；关掉转发后，Kiro 仍然占着 Mac 的 `127.0.0.1:3100`。这时改用 SSH 隧道，监听 Mac 的 IPv6 回环地址。浏览器访问 `localhost` 时先试 IPv6，能连上就不会再碰 Kiro 占着的 IPv4 端口：

```bash
# 在 Mac 上运行，窗口保持开着；单引号不能省（zsh 会把方括号当作通配符）
ssh -N -L '[::1]:3100:127.0.0.1:3100' <用户名>@<开发机>
```

Kiro 没有占用 3100 时，用普通的 `ssh -N -L 3100:127.0.0.1:3100 <用户名>@<开发机>` 即可。

## 备份、恢复与迁移

```bash
bin/pagentos backup --to /Volumes/Backup/pagentos --hermes                    # Paperclip 要在运行
bin/pagentos drill /Volumes/Backup/pagentos/pagentos-<时间>
bin/pagentos restore /Volumes/Backup/pagentos/pagentos-<时间> [--data-dir DIR]  # 新机器上；也可以用 setup.sh --restore
```

一份备份是一个目录 `pagentos-<时间>/`，权限 700，文件 600：

| 文件 | 内容 |
|---|---|
| `paperclip-db.sql.gz` | Paperclip 数据库：任务、评论、文档、运行记录、评审决定、代理、加密后的 secret |
| `paperclip-instance.tar.gz` | 实例目录中除数据库、日志、锁和 Paperclip 自动备份以外的全部文件：`config.json`、secret 主密钥、签名密钥（`.env`）、托管指令、附件、运行日志、代理的 Codex 目录 |
| `repos.tar.gz` | `<数据目录>/repos`，含全部分支，不含 worktree 的登记信息 |
| `pagentos.yaml` | 本机的私有项目和模型网关（存在时） |
| `hermes-backup.zip` | `hermes backup` 的结果（`--hermes` 时）：记忆、会话、技能、配置、MCP 令牌 |
| `manifest.json` | 版本、来源路径、各表的数据量、每个文件的 sha256 |

不在备份里：
- 任务的 worktree。Codex 在沙箱里不能提交，代理的改动在用户提交之前只存在 worktree 里。backup 的输出会列出还有改动的 worktree（`worktrees_with_uncommitted_changes`），迁移前先提交或合并要保留的改动。
- 数据目录以外的仓库。
- 本机凭证：`.runtime/pagentos.env` 里的 board key，以及 `<数据目录>/codex-home`。

规则：

- 备份目录放在本仓库和数据目录以外的私有位置，里面有能解密全部 secret 的主密钥。
- 有代理运行在排队、进行或等待自动重试（`scheduled_retry`）时，拒绝备份；写备份期间数据量变化时，删除这份备份并报错。所以要在没有代理工作时备份。
- 数据库备份调用 `runDatabaseBackup`，也就是 `paperclipai db:backup` 背后的代码，但不直接用 `db:backup` 命令。原因是 2026-12-01 实测：配置里的数据库端口被占用时，服务器会把数据库换到下一个空闲端口，而 `db:backup` 只读配置里的端口，会备份另一个实例的数据库。`scripts/paperclip-db.mjs` 从 `postmaster.pid` 读取实际端口，并确认它属于本实例。
- drill 只读备份，不启动 Paperclip 服务器，也不碰运行中的实例：
  - 把数据库恢复到临时目录和临时端口的 PostgreSQL，比对公司、代理、项目、任务、评论、文档、secret、运行的数量。
  - 解开实例文件和仓库并检查（`git fsck`）。
  - 最后删除临时数据。
- restore 只创建还不存在的东西：
  - 目标数据目录里已有实例、同名仓库或 `pagentos.yaml` 时拒绝执行；失败时只删除本次创建的内容。
  - 备份来自更新版本的 Paperclip 时拒绝执行。
  - 恢复后把 `config.json` 里的路径改成新数据目录的，并在 `.runtime/pagentos.env` 里记下数据目录、地址和公司。

### Docker 部署（开发机）

命令和备份的内容与宿主机安装相同，`manifest.json` 里记着 `"deployment": "docker"`（[#42](https://github.com/GGGxie/PAgentOS/issues/42)）。宿主机跑不了 Node 24，数据库脚本 `scripts/paperclip-db.mjs` 在官方镜像里运行：镜像里的 `@paperclipai/db` 是 TypeScript 源码，由镜像自带的 tsx 加载。不同的地方：

- backup：Paperclip 的容器要在运行。数据库在容器里备份（`docker exec`，备份文件用 `docker cp` 取出，容器里不留下文件）；实例文件在容器里用 tar 读出，因为数据卷在宿主机上属于 root。容器的配置全在环境变量里，实例目录里没有 `config.json`；签名密钥在 `deploy/docker/paperclip.env`，备份把它们作为实例文件里的 `.env` 保存，和宿主机安装的位置一样。`--hermes` 在 Hermes 的容器里运行 `hermes backup`（容器要在运行）。
- drill：在固定版本镜像的一次性容器里恢复数据库（没有网络，用完删除），不碰运行中的容器。
- restore：在还没有 Paperclip 容器和数据卷的机器上，新建数据卷，用一次性容器恢复数据库、解开实例文件（不含 `config.json` 和 `.env`）；签名密钥写回 `deploy/docker/paperclip.env`，`docker-setup.sh` 刚生成的那份保留为 `paperclip.env.bak-<时间>`；仓库和 `pagentos.yaml` 放进数据目录。失败时删除新建的数据卷和本次创建的文件。
- `bin/pagentos` 直接调用 docker，不经过 sudo：当前用户要在 docker 组里。
- 两种部署之间也能恢复（Mac ↔ 开发机，[#42](https://github.com/GGGxie/PAgentOS/issues/42)）：
  - 宿主机安装的备份恢复到 Docker 部署：不解开 `config.json`，否则镜像的 `PAPERCLIP_CONFIG` 会读到旧机器的路径；签名密钥写进 `paperclip.env`。宿主机实例的 `.env` 没有 `BETTER_AUTH_SECRET`，Paperclip 那时用 agent JWT 密钥签登录，所以恢复时把它也当作 `BETTER_AUTH_SECRET`，旧机器上的登录和令牌继续有效。
  - Docker 部署的备份恢复到宿主机安装：备份里没有 `config.json`，restore 按 `paperclipai onboard` 的格式写一份（authenticated，`127.0.0.1:3100`，路径都在新的实例目录下），签名密钥就是实例的 `.env`。
  - 数据库里旧机器的路径由 apply 改过来：codex 路径、项目的仓库、托管指令（改回 managed）、Paperclip 给代理选的 `CODEX_HOME`。
  - 2026-12-31 在开发机上实测两个方向：Docker 部署和一套 Linux 宿主机安装之间（在 Debian 13 容器里运行 `scripts/paperclip.sh`）。还没有在 Mac 上做。
- 在同一台机器上恢复到另一套部署（例如验证备份）时，旧的数据目录还在，apply 会拒绝改绑项目的仓库路径（见"常见问题"）。在新机器上旧路径不存在，apply 自动改绑。

迁移到另一台机器：

1. 旧机器上，确认没有代理在工作，worktree 里要保留的改动已经提交：`bin/pagentos backup --to <私有目录> --hermes`，然后 `bin/pagentos drill <备份>`。
2. 新机器上，`git clone` 本仓库，再运行 `scripts/setup.sh --restore <备份>`。它会：
   - 恢复备份（Docker 部署在第一次创建容器之前恢复到新的数据卷），启动 Paperclip。
   - 请你用旧机器上的账号登录并批准 board key。
   - 运行 apply，把项目、codex 路径和托管指令绑定到新路径。
   - 询问后 `hermes import` 备份里的 Hermes。Docker 部署上先把备份复制进 Hermes 的容器、改成宿主机用户的文件，停掉容器里的 gateway（gateway 占着主目录时 `hermes import` 拒绝导入），导入后重启容器。
3. 停止旧机器上的 Paperclip（宿主机安装 `scripts/paperclip.sh stop`，Docker 部署在 `deploy/docker` 里 `docker-compose stop`）和 Hermes gateway。两台机器不能同时处理同一批任务；同一份 MCP 刷新令牌被两边使用时，Paperclip 会吊销整个授权，需要重新 `hermes mcp login`。

## 测试用的临时实例

集成测试和手工实验不要用自己的实例。临时实例放在临时目录，用 local_trusted 模式（不需要 board key），只监听回环地址：

```bash
T=$(mktemp -d -t pagentos-it)
env PAPERCLIP_HOME="$T" PAPERCLIP_INSTANCE_ID=it PORT=3197 PAPERCLIP_TELEMETRY_DISABLED=1 DO_NOT_TRACK=1 \
  PAPERCLIP_NO_BROWSER=true PAPERCLIP_CODEX_AUTH_CACHE=false CODEX_HOME="$T/codex-home" \
  PATH="$PWD/.runtime/toolchain/node/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
  deploy/paperclip/node_modules/.bin/paperclipai onboard --yes --no-install-service --data-dir "$T"
# 另一个终端：
PAGENTOS_IT=1 PAGENTOS_IT_URL=http://127.0.0.1:3197 uv run pytest -q -m integration
```

每次运行会新建名为 `pagentos-it-<时间>` 和 `pagentos-it-flow-<时间>` 的公司。后者的代理用脚本化的 codex 替身（`tests/fake_codex.py`，不调用模型）按代理指令走两轮评审，大约一分钟；只靠 monitor 才开始的评审会显示为警告（[#43](https://github.com/GGGxie/PAgentOS/issues/43)）。Docker 部署的备份测试 `tests/test_live_backup.py` 在这里跳过，它只在下面"开发机（Linux）上的临时实例"上运行。用完停止进程，删除临时目录。

也可以用 authenticated 的临时实例：在临时目录里新克隆本仓库，在克隆里运行 `PAGENTOS_DATA_DIR=<临时目录>/data PORT=3211 scripts/setup.sh --skip-hermes`（不碰 `~/pagentos-data` 和 `~/.hermes`）。运行集成测试时设置 `PAGENTOS_IT_URL=http://127.0.0.1:3211`，并把 `PAGENTOS_IT_BOARD_KEY` 设为那个克隆的 `.runtime/pagentos.env` 里的 `PAGENTOS_BOARD_API_KEY`。

### 开发机（Linux）上的临时实例

开发机上不能做宿主机安装，用 `scripts/it-instance.py` 在 Docker 里起临时实例（[#46](https://github.com/GGGxie/PAgentOS/issues/46)）：

```bash
uv run python scripts/it-instance.py start      # 输出临时目录 DIR、地址，以及下面三条命令
set -a; . DIR/it.env; set +a
uv run pytest -q -m integration --basetemp DIR/work/pytest
uv run python scripts/it-instance.py stop DIR   # 删除容器和 DIR
```

- 和 `deploy/docker` 一样是 authenticated 模式（这台机器多人共用），镜像也是 compose 文件里固定的那个。浏览器里的三步（注册、认领管理员、批准 board key）由脚本用同样的 API 请求完成，board key 写在 `DIR/it.env`（权限 600）。
- `DIR` 是新建的临时目录（权限 700）。实例数据在 `DIR/instance`（容器里的 `/paperclip`）；`DIR/work` 按相同路径挂进容器，`--basetemp` 要放在它下面，测试交给 Paperclip 的仓库、worktree 和 codex 替身在容器里才看得到。
- 端口只发布在 `127.0.0.1`；签名密钥用 `--env-file` 传入，不出现在进程列表里。除了 `DIR` 和这个容器，不写别的地方（不碰 `~/pagentos-data`、`~/.hermes`、`.runtime/`、`deploy/docker/.env`）。
- `DIR/admin.json`（权限 600）里是管理员的邮箱和密码，用于需要浏览器会话的步骤，例如批准 Hermes 的 MCP 设备码登录（`POST /api/mcp/device/consent`，带 `Origin: http://localhost:<端口>`）。
- 和 compose 一样，容器先运行 `deploy/docker/pagentos-entrypoint.sh`（只读挂载），再运行镜像自己的入口和命令。原因见上面"开发机（Docker Compose）"的"入口脚本"。
- 中途失败时容器和目录会保留，错误信息里有 `docker logs` 和 `stop` 的命令。找遗留的容器：`docker ps -a --filter label=pagentos.it.dir`。
- `DIR/it.env` 还写了容器名、`DIR/paperclip.env` 和 `DIR/admin.json` 的路径，供 `tests/test_live_backup.py` 使用（没有 `PAGENTOS_IT_CONTAINER` 时这个测试跳过）。它在这个实例上验证 Docker 部署的备份和恢复：backup → drill → restore 到新的数据卷 → 用 `deploy/docker/docker-compose.yml`（镜像换成实例的镜像）`docker-compose up -d`，恢复出的 Paperclip 接受原来的 board key 和浏览器会话（会话要求签名密钥相同）。恢复出的容器叫 `<实例容器名>-restore-<随机后缀>`，数据卷是它加 `-data`，端口是回环地址上的空闲端口；测试结束时删除。测试被强行中断时用 `docker ps -a --filter name=-restore-` 和 `docker volume ls --filter name=-restore-` 找遗留的容器和数据卷。升级镜像时（`start --image <新镜像>`）这个测试检查新镜像上备份和恢复是否仍然可用（[#42](https://github.com/GGGxie/PAgentOS/issues/42)、[#44](https://github.com/GGGxie/PAgentOS/issues/44)）。

## 停止、升级、回滚

- 停止：`scripts/paperclip.sh stop`。重启后 Paperclip 自动恢复运行状态，已完成的任务不会重跑。
- 升级 Paperclip：修改 `deploy/paperclip/package.json` 的版本（Docker 部署同时改镜像版本）。在 `deploy/paperclip` 里用项目的 Node（`PATH="$PWD/../../.runtime/toolchain/node/bin:$PATH"`）运行 `npm install` 生成新的 lockfile，再运行 `npm ci --dry-run` 确认 lockfile 与 package.json 一致：新机器上的 `scripts/paperclip.sh install` 用 `npm ci`，不一致时安装失败；`--dry-run` 不删除已有的 `node_modules`。然后在临时实例上跑集成测试，再提交。升级前先 `bin/pagentos backup`。2026.12 起的版本还不能这样升级：`npm ci` 在 macOS 上校验这些版本的 lockfile 时报 `Missing` / `Invalid`（2026.1214.0、2026.1221.0 实测），评估记录见 [#44](https://github.com/GGGxie/PAgentOS/issues/44)。
- 升级 Hermes：`hermes update`，之后运行 `hermes mcp test paperclip`。开发机上改 `deploy/hermes/docker-compose.yml` 的镜像，见"Hermes 的容器"。
- 回滚本仓库的配置：`git checkout <旧版本>` 后运行 `bin/pagentos apply`。
- 完全移除（宿主机安装）：
  - 停止 Paperclip 后，删除数据目录、`.runtime/` 和 `deploy/paperclip/node_modules`。
  - 从 `~/.hermes/config.yaml` 去掉 `mcp_servers.paperclip` 和本仓库的技能目录，或者换回 `config.yaml.bak-<时间>`。

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 代理是 paused，`lifecycleError` 说认证失败或执行测试超时 | 网关地址、模型或 key 不对；不用网关时 Codex 没有登录 | 看 apply 输出里代理的 `lifecycleError`。改正 `pagentos.yaml` 或换 key 后重新 apply，apply 会触发一次重新检查；不用网关时先 `scripts/paperclip.sh codex-login` |
| 代理是 paused，`lifecycleError` 只说 "The execution test did not pass" | 看不到原因的探针失败。2026-12-29 之前的 apply 没有给 Codex 加 `--skip-git-repo-check`，探针在不是 git 仓库的目录里被 Codex 拒绝 | 更新本仓库后重新 apply。仍然失败时，用 board key 调 `POST /api/companies/<公司>/adapters/codex_local/test-environment`（`agentId` 和代理的 `adapterConfig`）看每一项检查 |
| `lifecycleError` 说 execution command was not found | `<数据目录>/bin/codex` 指向的文件不存在 | `scripts/paperclip.sh check-install`；不完整时先停止 Paperclip，再 `scripts/paperclip.sh install`（会先删掉 node_modules） |
| 重启时内嵌 PostgreSQL 起不来（`Library not loaded`） | `deploy/paperclip/node_modules` 里的库文件丢了 | 同上 |
| `doctor` 报 Node 版本错误 | 没有使用项目内的 Node | 用 `scripts/paperclip.sh` 启动 |
| 命令返回 HTTP 401，提示检查地址 | 地址指向了另一个实例（端口被转发占用），或 key 被撤销或过期（30 天） | 见"端口"；`bin/pagentos board-login` |
| `port … is already in use` | 端口被其他程序或端口转发占用 | 释放端口，或换端口（见"端口"） |
| apply 报 `company … does not exist at …` | 同上，或实例被重置 | 地址正确且实例确实重置过时，从 `.runtime/pagentos.env` 删除 `PAGENTOS_COMPANY_ID` |
| apply 报 `project … is bound to …, not …` | 项目绑定的仓库和期望的不同，而且旧路径还在 | 确认要换仓库后，在 Paperclip 里改项目的工作区。恢复到新数据目录、旧路径不存在时，apply 会自动改绑 |
| `board-login` 报 `has no instance admin yet` | 实例还没有管理员 | 在浏览器里注册并认领实例 |
| Hermes 调用 Paperclip 的工具失败，或 `hermes mcp test paperclip` 失败 | 没有登录；令牌被吊销（两台机器用了同一份令牌）；或 Paperclip 的端口变了 | `hermes mcp login paperclip --flow device`；端口变了时先运行 `bin/pagentos hermes-config` |
| `hermes-config` 报 `does not offer the Assistant MCP connection` | 不是 authenticated 模式、没有 `PAPERCLIP_PUBLIC_URL`，或实验开关 `enablePublicMcp` 没开 | 用 `scripts/paperclip.sh` 启动，再运行 apply |
| backup 报 `agent run(s) are queued, running or waiting to retry` | 有代理在工作，或有运行在等自动重试；括号里列出是哪些代理的运行 | 等它们结束，或在 Paperclip 里取消这些运行。暂停的代理排着队的运行不会自己开始（输出里会写明，2026.1221.0 上遇到过），要恢复代理或取消运行 |
| backup 报 `database is not running` | Paperclip 没有运行 | `scripts/paperclip.sh start` |
| restore 报 `these exist` | 目标数据目录里已有实例或同名仓库 | 换一个数据目录（`--data-dir`），或者先把它们挪走 |
| Docker 部署的 restore 报 `these exist: the container …` 或 `the Docker volume …` | 这台机器上已经有这套 Paperclip | 确认它的数据不再需要后，在 `deploy/docker` 里 `docker-compose down -v`（会删除数据卷），再恢复；或者设置 `PAGENTOS_DOCKER_NAME` 等变量恢复成另一套 |
| 任务停在 `in_review`，QA Reviewer 一直没有运行 | Paperclip 在交接时没有唤醒 QA（[#43](https://github.com/GGGxie/PAgentOS/issues/43)） | 等 Codex Engineer 安排的 monitor（转到 `in_review` 后 10 分钟）；等不及时在任务上写一条评论，评论会唤醒 QA。界面上的 Retry 在这种情况下不起作用 |
| 任务刚建好或刚被退回就变成 `blocked`，系统评论说 "the original assignee is not invokable" | 负责的代理被暂停了（paused） | 恢复代理后它不会自己开始：在任务上写一条评论（或让 Hermes 补充一句），评论会唤醒它（2026-12-31 实测） |
| 代理运行失败：`Agent token did not verify` | Paperclip 进程环境里有指向别处的 `PAPERCLIP_API_URL` | 用 `scripts/paperclip.sh` 启动（会清除这个变量） |
| `docker-compose up` 报 `port is already allocated` | 开发机上这个端口已被占用（例如另一个 Paperclip 容器） | 停掉占用者，或换端口 |
| 注册或登录报 `Invalid origin` | 浏览器经端口转发用了其他本地端口 | `PAGENTOS_TRUSTED_ORIGINS=http://localhost:<本地端口> scripts/docker-setup.sh`，再 `docker-compose up -d` |
| IDE 显示 3100 已转发，浏览器打不开 `http://localhost:3100`，Paperclip 的日志里也没有请求 | IDE 的端口转发没有把连接送到开发机 | 改用 SSH 隧道，见"浏览器访问" |
| Hermes 对话报 HTTP 503 "暂无可用渠道" | Hermes 的模型网关已经不提供配置的模型（2026-12-29：`Claude Opus 4.6` 不在网关的模型列表里） | 用 `hermes model` 换一个网关上有的模型 |
| 说"交给 Codex"时，Hermes 用了内置的 codex 技能，在本机找仓库或装 codex | Hermes 自带的 `codex` 技能和 `paperclip-work` 都匹配这句话 | 本仓库的技能描述已经写明"不用 codex 技能"；仍然误选时，`hermes skills` 里禁用 `codex` |
| 容器反复重启，日志里有 `EACCES: permission denied, symlink 'libcrypto.so.1.1'` | 容器没有经过 `pagentos-entrypoint.sh`（compose 文件被改过，或者自己用 `docker run` 启动） | 用仓库里的 `deploy/docker/docker-compose.yml` 重建容器 |
| apply 报 `not under <数据目录>`（Docker 部署） | 仓库路径不在数据目录中 | 把仓库 clone 到数据目录 |
| Codex 运行退出码 101，输出里有 bubblewrap 的错误 | 容器里不能创建 user namespace，Codex 的沙箱启动不了 | 确认容器是用仓库里的 compose 文件创建的（含 `seccomp=unconfined`，`docker inspect -f '{{.HostConfig.SecurityOpt}}' <容器>`）；内核不允许非特权 user namespace 时改用 ADR-0007 的方案 B |
