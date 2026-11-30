# Spec: Personal Agent OS — V1（Phase 1 MVP）

## Objective

让用户通过 Hermes 把一项编码任务交给 Codex，并拿到基于真实证据的结果：

1. 用户向 Hermes 描述目标（例如"检查测试项目，找一个 Bug，交给 Codex 修复，不要合并"）。
2. Hermes 检查仓库，写出验收标准和可执行的验收命令，通过 `pagent delegate` 创建 Paperclip 任务。
3. Paperclip 把任务分配给 Codex，在独立 git worktree 中执行。
4. Acceptance Verifier 在同一 worktree 中运行验收命令，写入证据并决定通过或退回。
5. 用户询问时，Hermes 通过 `pagent report` 汇报状态、代码差异、测试结果和失败原因。

成功的标志：用户不需要打开终端或 Paperclip UI，就能得到与 Paperclip 中记录一致的执行结果；测试失败的任务永远不会被报告为通过。

## Assumptions

1. 单用户、单台 macOS；Paperclip 使用 `local_trusted` 模式，只监听回环地址。
2. 按公司资源部署（用户决定，2026-11-30）：Codex 通过公司提供的 LLM 网关调用模型，key 存为 Paperclip secret（[#33](https://github.com/GGGxie/PAgentOS/issues/33)）；Hermes 使用用户现有的模型配置（公司模型网关）。
3. 测试仓库是项目生成的独立本地仓库，没有远端。
4. 执行 Agent 是"可能出错但不恶意"的；对抗性隔离属于 Phase 2。
5. 用户已授权在 Phase 1 范围内直接实现，只有重要架构冲突、安全风险或不可逆操作才需要确认。

## Tech Stack

| 层 | 选型 | 版本 |
|---|---|---|
| 控制平面 | Paperclip（npm `paperclipai`） | 2026.1117.0 |
| 运行时 | Node.js（项目内） | 24.22.3 |
| 个人助手 | Hermes Agent（已安装） | v0.17.0 |
| 执行 Agent | Codex CLI（Paperclip 依赖中固定的版本） | 0.160.0 |
| Integration Layer | Python + httpx + Pydantic，uv 管理 | Python ≥3.11 |
| 测试 | pytest | — |

## Commands

```bash
uv sync                                   # 安装 pagent 及开发依赖
uv run pytest -q                          # 单元测试
./scripts/install-node.sh                 # 项目内 Node 24
./scripts/paperclip.sh install            # npm ci 固定版本 Paperclip
./scripts/paperclip.sh start|stop|status  # 启停 Paperclip（127.0.0.1:3100）
./scripts/make-sample-repo.sh             # 生成 MVP 测试仓库
bin/pagent bootstrap                      # 幂等配置 Paperclip 公司/项目/代理/key
bin/pagent delegate --title ... --check "python3 -m unittest -q" --protect tests/
bin/pagent list | status <id> | report <id> | cancel <id>
```

## Project Structure

```text
src/pagent/            Integration Layer 源码
tests/                 pagent 单元测试与集成测试
bin/                   pagent 与 pagent-verify 启动脚本
integrations/hermes/   Hermes Skill 与 profile 配置片段
deploy/paperclip/      固定版本的 Paperclip npm 依赖
scripts/               安装、启停、测试仓库生成
evals/fixtures/        MVP 测试仓库源码
evals/mvp/             端到端验证记录
docs/                  规格、架构、调研、安全、部署、ADR
tasks/plan.md          实施计划与 Issue 索引（任务在 GitHub Issues）
.runtime/              运行时状态（不进版本库）
```

## Code Style

- Python 3.11，类型标注，Pydantic 模型只用于外部输入（验收规格、配置、报告）。
- HTTP 只用 `httpx`；写请求不自动重试，读请求有限重试。
- 子进程一律使用 argv 列表，不经过 shell。
- CLI 默认输出 JSON；错误输出 `{"error": {...}}` 并返回非零退出码。

```python
def idempotency_key(project_id: str, title: str, spec: AcceptanceSpec) -> str:
    payload = json.dumps([project_id, normalize(title), spec.fingerprint()], ensure_ascii=False)
    return "pagent:v1:" + hashlib.sha256(payload.encode()).hexdigest()[:40]
```

## Testing Strategy

- 单元测试：`httpx.MockTransport` 模拟 Paperclip；临时 git 仓库测试 diff 与受保护路径检查。
- 集成测试：`tests/test_live_paperclip.py`，针对本机真实 Paperclip（`PAGENT_IT=1 uv run pytest -q -m integration`），覆盖验收通过、无改动退回、篡改测试退回、重复委派、取消。执行者是模拟脚本，场景与 `evals/simulated/run.py` 共用。
- 端到端：真实 Hermes + Paperclip + Codex，至少一次成功、一次失败，记录在 `evals/mvp/`。
- Mock 测试结果不作为真实集成成功的证据。

## Boundaries

- Always：所有写操作带幂等 key 或 `clientRequestId`；验收命令在沙箱中运行；报告缺失数据标记 `unavailable`；凭证只放 `.runtime/`（权限 600）。
- Ask first：修改 `~/.hermes` 下任何配置；在 `~/.codex` 以外登录 Codex；启用 Hermes cron；对外发送消息；升级 Hermes。
- Never：合并或推送代码；把凭证写进仓库或日志；让 LLM 修改 Paperclip 预算、权限、执行策略；绕过厂商认证。

## Success Criteria

对应任务说明第 11 节的 MVP 验收场景：

- [ ] Hermes 成功创建 Paperclip 任务（任务创建者为 Hermes 代理身份）。
- [ ] Paperclip 将任务分配给 Codex，Codex 在独立 git worktree 中运行。
- [ ] 用户可查询任务真实状态（`pagent status/report`，与 Paperclip UI 一致）。
- [ ] 任务与 Agent Run 可关联（报告列出 run ID、状态、时长、token）。
- [ ] Codex 完成修改，验收器运行测试；报告包含 diff 与测试输出。
- [ ] Hermes 依据报告汇报。
- [ ] 测试失败的任务 `outcome` 不是 `accepted`。
- [ ] 系统中没有合并代码的路径；测试仓库主分支在 MVP 结束后未变。
- [ ] 同一委派重复执行只产生一个任务。
- [ ] 重启 Paperclip 后，已完成任务不会再次执行。
- [ ] 至少一次成功场景、一次失败场景。

## Out of Scope (Deferred)

- LiteLLM、Langfuse、OpenTelemetry（Phase 2/4）。
- Claude Code、Hermes Worker、Kiro 接入与路由（Phase 2）。
- 推送通知（插件/WebSocket 转发，见 ADR-0006）。
- `authenticated` 模式、OS 级隔离、远程 Linux 执行（Phase 2）。
- 评估指标与 Personal AI Benchmark（Phase 4）。

## Open Questions

1. （已确认）`custom:oneapi` 是公司资源，整套按公司资源部署（[#15](https://github.com/GGGxie/PAgentOS/issues/15)）。
2. 是否同意创建 Hermes profile `pagentos`（`--clone`，会复制 default profile 的 `.env`、记忆和技能）用于 MVP，而不改动 default profile？（[#14](https://github.com/GGGxie/PAgentOS/issues/14)）
3. （已替代）Codex 改用公司网关，不再单独登录 ChatGPT；需要用户提供网关 key 文件（[#33](https://github.com/GGGxie/PAgentOS/issues/33)，取代 [#13](https://github.com/GGGxie/PAgentOS/issues/13)）。
