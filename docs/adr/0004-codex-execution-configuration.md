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
- Codex 二进制来自 VS Code 扩展，路径随扩展版本变化；`.runtime/bin/codex` 符号链接需要在扩展升级后重新生成（`scripts/paperclip.sh link-codex`）。
- macOS seatbelt 沙箱允许读取用户主目录的大部分文件，只限制写入。
- 沙箱内网络开启（Codex 需要访问 Paperclip API 和 OpenAI）。

## 重新评估的条件

- Paperclip Runner 支持保留沙箱配置。
- Phase 2 引入远程 Linux 执行环境或 API key 计费时。
