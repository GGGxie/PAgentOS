# ADR-0004：Codex 执行配置

- 状态：Accepted
- 日期：2026-11-27

## 决策背景

Paperclip `codex_local` 在 macOS 上的默认行为与 MVP 要求冲突：新代理自动转为 `paperclip_runner`；CLI 引擎默认 `--dangerously-bypass-approvals-and-sandbox`；默认 ACP 引擎要求 Node ≥24.11；工作区隔离默认关闭；登录凭证通过符号链接共享 `~/.codex/auth.json`。

## 可选方案

- Runner：`paperclip_runner`（默认） / `legacy`。
- 引擎：ACP（默认） / CLI。
- 沙箱：bypass（默认） / `workspace-write`。
- 认证：共享 `~/.codex` / 独立 `CODEX_HOME` 并单独登录 / API key。

## 最终选择

```json
{
  "adapterType": "codex_local",
  "runner": "legacy",
  "adapterConfig": {
    "engine": "cli",
    "command": "<项目>/.runtime/bin/codex",
    "dangerouslyBypassApprovalsAndSandbox": false,
    "timeoutSec": 1800,
    "graceSec": 20
  },
  "runtimeConfig": { "heartbeat": { "enabled": false, "wakeOnDemand": true, "maxConcurrentRuns": 1 } }
}
```

- 项目启用 `enableIsolatedWorkspaces`，`executionWorkspacePolicy` 为 `isolated_workspace` + `git_worktree`，worktree 放在 `.runtime/worktrees`。
- Paperclip 进程使用 `CODEX_HOME=.runtime/codex-home`，由用户单独执行一次 `codex login`（ChatGPT 原生认证）；设置 `PAPERCLIP_CODEX_AUTH_CACHE=false`。

## 选择原因

- `legacy` + CLI 是唯一能保留沙箱和自定义 `command` 的组合（`agent-runner-selection.ts:342-345`）。
- `workspace-write` 沙箱让 Codex 只能写 worktree，不能写主仓库 `.git`，因此无法合并到主分支。
- 独立 `CODEX_HOME` 避免与 VS Code 扩展共用 refresh token，也避免把用户 `~/.codex/config.toml`（MCP 配置等）复制进代理环境。
- 保留原生订阅认证，符合"不绕过厂商认证"的要求。

## 已知限制

- 订阅模式没有美元成本，只有 token。
- Codex 版本跟随 Paperclip 依赖（当前 0.160.0），升级 Paperclip 时一并变化，需要重新验证（见修订记录）。
- macOS seatbelt 沙箱允许读取用户主目录的大部分文件，只限制写入。
- 沙箱内网络开启（Codex 需要访问 Paperclip API 和 OpenAI）。

## 重新评估的条件

- Paperclip Runner 支持保留沙箱配置。
- Phase 2 引入远程 Linux 执行环境或 API key 计费时。

## 修订记录

- 2026-11-27（[#26](https://github.com/GGGxie/PAgentOS/issues/26)）：Codex 二进制从 VS Code 扩展内置的 `0.162.0-alpha.17.2` 改为 Paperclip 依赖中固定的 `0.160.0`（`@paperclipai/server` 的依赖，由 `deploy/paperclip/package-lock.json` 锁定）。原因：
  - 扩展路径带版本号，扩展升级后链接失效；
  - alpha 版本号无法被 Paperclip 的版本检查解析；
  - 0.160.0 是 Paperclip 自身固定和测试的版本，安装可重复。
  已实测 0.160.0 的 `codex sandbox` 行为一致（写入限于工作区、禁网、退出码透传）。`scripts/paperclip.sh run` 启动时检查链接，失效时自动重新链接；`CODEX_BIN` 仍可覆盖。
