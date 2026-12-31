# ADR-0007：开发机上的 Docker Compose 部署

- 状态：Accepted。容器里的 Codex 沙箱用方案 A（2026-12-29 用户选定）；容器启动和沙箱已在开发机的临时部署上实测，见文末"更新（2026-12-29）"；端到端任务待实测（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）
- 日期：2026-11-30

## 决策背景

日常使用部署在开发机：多人共用的公司 Linux 机器（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）。2026-11-30 实测：

- CentOS 7，glibc 2.17。Paperclip 需要 Node ≥ 24.11，Node 24 官方二进制需要 glibc 2.28，不能装在宿主机上。系统 Python 3.6；`/usr/bin/git` 是 1.8，`/usr/local/bin/git` 是 2.45。
- 内核 4.14，允许非特权 user namespace。Codex 0.160.0 在 Linux 上用 bubblewrap 做沙箱（npm 包里附带 `codex-resources/bwrap`），不依赖 Landlock。在宿主机上实测 `codex sandbox`（workspace-write、禁网）：工作区可写，主目录只读，网络不通，退出码原样返回。
- Docker 20.10 和 docker-compose 1.18，需要 sudo。用户已在用官方镜像运行另一个 Paperclip。
- 多人共用：`local_trusted` 下本机任何用户访问回环端口都等同管理员，必须用 `authenticated`。

## 可选方案

1. 宿主机直接安装（ADR-0005 的方式）：缺 glibc 2.28，要自己编译 Node 或升级系统，不可行。
2. 官方镜像，同路径挂载：Paperclip 和它启动的代理在容器里；pagent、bootstrap、Hermes 在宿主机上。
3. 自建镜像，把 pagent、Python、固定版本的 Codex 打进去：多一个要维护和随 Paperclip 升级的镜像，没有额外收益。
4. 复用用户已有的 Paperclip 容器：那是另一个项目的数据和配置，也挂载不了 PAgentOS 需要的目录。

## 最终选择

方案 2：

- `deploy/docker/docker-compose.yml`：官方镜像 `ghcr.io/paperclipai/paperclip:2026.1117.0`（与 `deploy/paperclip/package.json` 同版本）；`authenticated` + `private`；端口只发布在 `127.0.0.1:3100`；`USER_UID`/`USER_GID` 设为宿主机用户；挂在已有的 docker0 网桥上，不新建网络。
- 同路径挂载，bootstrap 在宿主机上写进代理配置的路径在容器里同样有效，pagent 的其余代码不变：
  - PAgentOS 代码只读挂载。`.runtime` 和 `deploy/docker` 用空的只读 tmpfs 遮住，代理读不到 `pagent.env` 和 `paperclip.env`。
  - uv 的 Python 目录只读挂载，容器里的验收器和模拟执行者直接用宿主机的 `.venv`。
  - 数据目录（默认 `~/pagentos-data`）可写挂载：仓库、worktree、Codex。
- `scripts/docker-setup.sh`（不需要 sudo）：`uv sync`；按 lockfile 下载 Codex 0.160.0 并校验 sha512，连同 bubblewrap 放进数据目录；创建测试仓库；生成 Compose 变量（`.env`）和 Paperclip 签名密钥（`paperclip.env`）。
- `pagent board-login`：实现 Paperclip CLI 的登录协议（创建 challenge，实例管理员在浏览器里批准，预先生成的 board key 生效），key 存入 `.runtime/pagent.env`。Paperclip CLI 需要 Node 24，在宿主机上运行不了。
- bootstrap 发现 `deploy/docker/.env` 时，要求仓库、worktree 和 Codex 都在数据目录里（容器只挂载了这个可写目录）。
- 沙箱设置沿用 ADR-0004：Codex 和验收命令在容器里进入 Codex 的沙箱。

### 容器里的 Codex 沙箱

bubblewrap 要创建 user namespace。Docker 默认的 seccomp 配置会拒绝没有 `CAP_SYS_ADMIN` 的进程创建 namespace，所以容器里的沙箱多半启动不了。部署后先用 `docker-setup.sh` 打印的命令检查；不可用时二选一：

| | A：compose 中启用 `security_opt: seccomp=unconfined` | B：`bin/pagent bootstrap --isolation container` |
|---|---|---|
| Codex 写权限 | 只能写 worktree 和临时目录 | 容器里这个用户的所有文件：Paperclip 数据库、secret 主密钥、数据目录中所有仓库的 `.git`（可以改主分支） |
| 验收命令 | 在沙箱中运行，禁网 | 直接运行，可以联网；证据记录 `sandboxed: false`、`check_isolation: container` |
| 容器的系统调用过滤 | 关闭。系统调用范围与这台机器上普通用户的进程相同（宿主机本来就允许非特权 user namespace） | 保留 Docker 默认配置 |
| 宿主机主目录 | 不可见 | 不可见 |

推荐 A：它保留 [security.md](../security.md) 中 Phase 1 的全部沙箱控制，代价是容器进程的内核攻击面回到普通用户进程的水平。B 不用改容器配置，但 Codex 不再受"不能写主仓库"的约束，验收命令也不再禁网。

## 选择原因

- 不自建镜像，不修改 Paperclip。新增内容是一个 compose 文件、两个脚本和一个 pagent 命令。
- 容器只能看到明确挂载的目录，宿主机主目录（`~/.ssh`、`~/.codex` 里的明文 token、其他项目）对代理不可见。直接在宿主机上运行代理时，bubblewrap 的 workspace-write 只限制写入，代理能读整个主目录。
- 同路径挂载让 bootstrap、验收器和集成测试的路径规则在两种部署下一致。

## 已知限制

- 代理与 Paperclip 在容器里是同一个用户。方案 A 下 Codex 不能写 Paperclip 的数据，但能读（沙箱只限制写入）；方案 B 下也能写。容器里的凭证：Paperclip 进程环境中的签名密钥、数据卷中的 secret 主密钥。威胁模型仍是 Phase 1 的"会犯错、不是有意对抗"（[#27](https://github.com/GGGxie/PAgentOS/issues/27)）。
- 仓库必须放在数据目录下，已有仓库要在那里再 clone 一份。
- 容器使用宿主机的 `.venv`，Python 必须由 uv 管理（`docker-setup.sh` 会检查）。
- board key 30 天过期（Paperclip 默认值），过期后重新运行 `pagent board-login`。
- 开发机上的 docker 需要 sudo，启动、停止、升级都由用户执行。
- `scripts/paperclip.sh` 的备份和恢复演练依赖宿主机上的 Paperclip CLI，Docker 部署不能用；Paperclip 仍在数据卷里每小时自动备份。

## 重新评估的条件

- 开发机升级到 glibc ≥ 2.28：可以改回宿主机安装（ADR-0005），宿主机上的 Codex 沙箱已实测可用。
- Paperclip 支持把代理放进单独的容器或 OS 用户（Phase 2，[#27](https://github.com/GGGxie/PAgentOS/issues/27)）。

## 更新（2026-12-01）

[ADR-0008](0008-twin-and-work-tool.md) 删除了集成层，本 ADR 中的以下内容随之改变：

- 容器不再挂载本仓库和 uv 的 Python，也不再需要遮住 `.runtime` 和 `deploy/docker` 的 tmpfs：验收器和模拟执行者已经删除，代理只用数据目录里的 codex。容器挂载的只有 Paperclip 数据卷和数据目录。
- Compose 变量 `PAGENT_DATA_DIR` 改名为 `PAGENTOS_DATA_DIR`，旧的 `.env` 仍然能读。`docker-setup.sh` 不再检查 Python 是否由 uv 管理。
- `pagent bootstrap` 改为 `bin/pagentos apply`，方案 B 的参数仍是 `--isolation container`。`pagent board-login` 改为 `bin/pagentos board-login`，key 存在 `.runtime/pagentos.env`。
- QA Reviewer 和 Codex Engineer 一样在容器里进入 Codex 的沙箱，方案 A、B 的取舍对两者相同。
- `bin/pagentos backup` / `restore` 当时不支持 Docker 部署；2026-12-31 起支持，数据库脚本在官方镜像里运行，见 ADR-0008 的实现记录和 [#42](https://github.com/GGGxie/PAgentOS/issues/42)。

## 更新（2026-12-29）

在开发机上用临时克隆、临时数据目录和另一个容器名（`PAGENTOS_DOCKER_NAME`）走了一遍 `scripts/setup.sh --skip-hermes`（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）：

- 官方镜像在 `USER_UID` 为宿主机用户时启动不了：镜像的 `/app/node_modules` 属于 uid 1000，服务器创建内嵌 PostgreSQL 的库链接时报 `EACCES`。compose 改为先运行 `deploy/docker/pagentos-entrypoint.sh`（以 root 建好链接，只读挂载进容器），再运行镜像自己的入口和命令。容器因此能看到本仓库的这一个文件，其余不变。
- 容器里的 Codex 沙箱：Docker 默认 seccomp 下 bubblewrap 报 `No permissions to create a new namespace`；启用方案 A 后，`setup.sh` 的检查通过（工作区可写，`/paperclip` 只读，网络不通，退出码 3 原样返回）。用户选定方案 A，compose 默认设置 `security_opt: seccomp=unconfined`；方案 B 留作内核不允许非特权 user namespace 时的退路。
- 认领管理员、board-login、apply 都完成；再次运行时各步跳过，apply 只重试 harness 检查（没有模型访问）。对这个部署运行集成测试，3 个通过。
- 用户已在 docker 组里，docker 命令不再需要 sudo。`setup.sh` 和 `docker-setup.sh` 改为只在当前用户用不了 docker 时才用 sudo；上面"已知限制"里"docker 需要 sudo"的一条在这台机器上不再成立。
- 最新版 Hermes（v1.1.2）装不进开发机：Pillow 13 和 pillow-heif 1.9 的 Linux 预编译包要求 glibc 2.28（[#37](https://github.com/GGGxie/PAgentOS/issues/37)）。

## 更新（2026-12-29）：Hermes 也在容器里运行

开发机装不了最新版 Hermes（v1.1.2 只支持 Python 3.14，Pillow 13、pillow-heif 1.9 的 Linux 预编译包要求 glibc 2.28），本机的 v0.14.0 没有 MCP 设备码登录，连不了 Assistant MCP（[#37](https://github.com/GGGxie/PAgentOS/issues/37)）。用户决定用 Hermes 的官方镜像（`nousresearch/hermes-agent`）在容器里运行（[#52](https://github.com/GGGxie/PAgentOS/issues/52)）：

- `deploy/hermes/docker-compose.yml`：镜像按版本和 digest 固定；host 网络，因为 Paperclip 只监听宿主机的 `127.0.0.1`，MCP 地址绑定在 `http://localhost:<端口>`；`HERMES_UID`/`HERMES_GID` 设为宿主机用户；Hermes 主目录挂到 `/opt/data`，本仓库的 `hermes/skills` 按相同路径只读挂载；gateway 由镜像里的 s6 守护。
- `bin/hermes` 在容器里运行 hermes 命令；`bin/pagentos hermes-config` 仍在宿主机上修改主目录里的 `config.yaml`。
- 和 Paperclip 分开两个 compose 项目：Hermes 是数字分身，`--skip-hermes`、Mac 上的宿主机 Hermes 都不需要这个容器；docker-compose 1.18 也没有 profiles。

不选的做法：Hermes 留在 Mac 上、把 Paperclip 的端口转发过去（违背"所有组件在同一台机器上"的决定，转发没有实测）；在开发机上装齐编译依赖（要 sudo yum，CentOS 7 的官方源里没有 libheif）。

验证（开发机，临时克隆、临时主目录、临时 Paperclip）：`setup.sh` 启动容器，设备码登录后 `✓ Authenticated — 37 tool(s) available`，`hermes mcp test` 发现 37 个工具（排除 8 个需要 `paperclip:configure` 的），`paperclip-work` 技能从外部目录加载；用 Hermes 存下的令牌调用 `paperclip_connection` 得到公司和 `paperclip:read paperclip:write offline_access` 权限；`hermes gateway restart` 只重启 gateway；再次运行 `setup.sh` 时各步跳过。

已知限制：容器用 host 网络，Hermes 能访问宿主机上所有监听回环地址的服务，和宿主机安装相同；容器里只能看到 Hermes 主目录和技能目录，比宿主机安装看得少。
