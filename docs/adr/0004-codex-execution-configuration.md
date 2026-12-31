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

- 订阅模式没有美元成本，只有 token；使用网关时费用由网关计量，Paperclip 同样只记录 token。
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
- 2026-11-30（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）：用户决定按公司资源部署（[#15](https://github.com/GGGxie/PAgentOS/issues/15)），Codex Engineer 改用公司提供的 LLM 网关（OpenAI 兼容，Responses API），不再登录个人 ChatGPT。runner、引擎、沙箱设置不变；不配置网关时仍按上文使用 ChatGPT 登录。
  - 配置方式：`pagent bootstrap --codex-base-url URL --codex-model MODEL --codex-api-key-file FILE`。key 存为 Paperclip 公司 secret（`local_encrypted`），agent 的 `OPENAI_API_KEY` 用 `secret_ref` 引用。provider 用 `extraArgs` 定义：`-c model_provider="pagent_gateway"`，以及 `-c model_providers.pagent_gateway.{base_url, env_key="OPENAI_API_KEY", wire_api="responses"}`。
  - 不用 Paperclip 原生的 AI connection（zhongtai 上的参考 agent 用的是它）。对 codex_local，只要工作目录或任何上级目录有带认证设置的 `.codex/config.toml`，Paperclip 就拒绝 managed AI connection。本机 PAgentOS 位于用户主目录下，`~/.codex/config.toml` 里有网关 token，实测环境检查返回 422（`ai_connection_incompatible`）。managed AI connection 也不能与 `-c` 覆盖同时使用。zhongtai 上的 Paperclip 运行在容器里，上级目录没有这个文件。
  - 不用 `OPENAI_BASE_URL`：Codex 0.160.0 不读取它，实测请求仍发往 api.openai.com。
  - 不用 `PAPERCLIP_CODEX_PROVIDERS`：它只作用于运行，harness 的 hello 探针不读取，agent 会一直处于暂停状态。
  - 写 `OPENAI_API_KEY` 而不是自定义变量名：没有这个变量（也没有 ChatGPT 登录）时，Paperclip 拒绝启动 Codex。
  - 实测（本地 Paperclip 2026.1117.0 实例 + 假网关）：harness 探针把请求发到配置的地址，带着 secret 里的 key；轮换后带的是新 key；API 返回和源文件里都没有 key。用全新 `CODEX_HOME` 在主目录下的仓库中运行 Codex，不会加载 `~/.codex/config.toml` 里的 MCP 服务器。
- 2026-11-30（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）：Linux 上 Codex 0.160.0 的沙箱是 bubblewrap（npm 包附带 `codex-resources/bwrap`，必须放在可执行文件旁边）。在开发机宿主机（内核 4.14，没有 Landlock）上实测 `codex sandbox` 可用：写入限于工作区、主目录只读、禁网、退出码透传。开发机用 Docker 部署（ADR-0007）：`scripts/fetch-codex.py` 按 lockfile 安装整个平台包到数据目录。容器里的沙箱需要能创建 user namespace；不能时可选 `bin/pagent bootstrap --isolation container`，此时 `dangerouslyBypassApprovalsAndSandbox` 为 `true`，验收命令也不经过 `codex sandbox`，容器是唯一的边界。
- 2026-12-01（[ADR-0008](0008-twin-and-work-tool.md)）：配置改由 `bin/pagentos apply` 按 `paperclip/agents/*/agent.yaml` 写入，QA Reviewer 用同样的设置。provider id 改为 `pagentos_gateway`，secret 改名为 `pagentos-codex-gateway-key`，网关地址和模型写在数据目录的 `pagentos.yaml`。codex 链接移到 `<数据目录>/bin/codex`，worktree 移到 `<数据目录>/worktrees`，`CODEX_HOME` 移到 `<数据目录>/codex-home`。实测（macOS 上的 `codex sandbox`，Codex 0.162.0-alpha 和固定的 0.160.0）：workspace-write 下 linked worktree 的 `.git` 不可写，`git add` 和 `git commit` 会失败，所以代理不提交，改动留在 worktree 里由用户提交。
- 2026-12-29（[#34](https://github.com/GGGxie/PAgentOS/issues/34)）：开发机的 Docker 部署上，两个代理用真实网关 key 时一直停在 paused（"The execution test did not pass"）。Paperclip 的 harness 探针在服务器的工作目录里运行（镜像里是 `/app`，不是 git 仓库），Codex 0.160.0 在这种目录里拒绝启动：`Not inside a trusted directory and --skip-git-repo-check was not specified`，退出码 1。真正的任务在 git worktree 里运行，不受影响，但探针不通过时代理不能接任务。`apply` 改为给两个代理的 `extraArgs` 加上 `--skip-git-repo-check`（Paperclip 看到 extraArgs 里已有这个参数时不会再加），之后两个代理变为 ready。
- 2026-12-31（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）：用现在的 `apply` 重测网关配置。环境是开发机上 `scripts/it-instance.py` 起的临时 Paperclip 2026.1117.0（authenticated），假网关在同一个容器里监听 `127.0.0.1`，只记录 key 的指纹。带 key 文件 k1 运行：创建 `local_encrypted` 的 secret，两个代理的 harness 探针向配置的地址发 `POST /v1/responses`，带的是 k1。不带 key 文件再运行一次：secret 不变，探针仍带 k1。带 k2 运行：secret 轮换到第 2 版，探针带 k2。secret 列表和代理配置的 API 返回里都没有 key；权限 644 的 key 文件被拒绝。
