# ADR-0005：Phase 1 本地部署方式

- 状态：Accepted
- 日期：2026-11-27

## 决策背景

本机 Node 为 23.11，Paperclip 要求 ≥24.11（`doctor` 会阻止启动）；没有 Docker；要求不修改全局环境、固定版本、可重复部署。

## 可选方案

1. Homebrew 安装 `node@24`，全局 `npx paperclipai`。
2. 从源码构建 Paperclip（pnpm 9 + Rust runner）。
3. Docker 镜像。
4. 项目内 Node + 项目内 npm 依赖，数据放在项目目录。

## 最终选择

方案 4：

- `scripts/install-node.sh` 下载 Node `v24.22.3` 到 `.runtime/toolchain`，校验 SHA256。
- `deploy/paperclip/package.json` 固定 `paperclipai@2026.1117.0`，提交 `package-lock.json`。
- `scripts/paperclip.sh` 设置 `PAPERCLIP_HOME=.runtime/paperclip`、`PAPERCLIP_INSTANCE_ID=pagentos`、`CODEX_HOME`、遥测关闭，以 `local_trusted` 模式监听 `127.0.0.1:3100`。

## 选择原因

- 不改动 Homebrew、全局 PATH 和用户 shell 配置；删除 `.runtime/` 和 `deploy/paperclip/node_modules` 即可完全回滚。
- 版本由 lockfile 固定，可重复安装。
- 不需要 Docker，也不需要构建 Rust 组件（使用 legacy runner）。

## 已知限制

- `local_trusted` 只适合单用户本机；不能暴露到局域网或 Tailscale。
- 后台常驻需要用户自行运行 `scripts/paperclip.sh start`（未安装系统服务）。
- 内嵌 PostgreSQL 数据在 `.runtime/paperclip`，Paperclip 默认每小时备份到同一目录，需要另行做异地备份。

## 重新评估的条件

- 需要远程访问（切换 `authenticated` 模式 + Tailscale）。
- 引入远程 Linux 执行环境时，改用官方 Docker 镜像或服务安装（`paperclipai onboard --install-service`）。

2026-11-30：开发机（多人共用的 Linux，glibc 2.17，Node 24 无法运行）改用官方 Docker 镜像部署，见 [ADR-0007](0007-container-deployment.md)。本 ADR 仍适用于 Mac 上的开发环境。

2026-12-01（[ADR-0008](0008-twin-and-work-tool.md)）：宿主机安装改为 authenticated + private 模式（只监听 `127.0.0.1`，`PAPERCLIP_PUBLIC_URL=http://localhost:<端口>`），Assistant MCP 需要这个模式。Paperclip 实例、仓库、worktree 和 Codex 移到数据目录 `~/pagentos-data`，`.runtime/` 只保留 Node、npm 缓存和本机凭证。项目内 Node 和固定版本 npm 包的做法不变。旧的 `.runtime/paperclip` 实例不再使用，也不会被修改。
