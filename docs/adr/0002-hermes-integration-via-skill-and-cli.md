# ADR-0002：Hermes 通过 Skill + pagent CLI 操作 Paperclip

- 状态：Superseded by [ADR-0008](0008-twin-and-work-tool.md)（2026-12-01：Hermes 改用 Paperclip 内置的 Assistant MCP，pagent CLI 删除）
- 日期：2026-11-27

## 决策背景

Hermes 需要创建任务、查询状态、读取运行日志和验收证据、取消任务。本机 Hermes 为 v0.17.0，支持 MCP 客户端、Skills、Profile 和 terminal 工具。

## 可选方案

| 方案 | 优点 | 缺点 |
|---|---|---|
| A. Paperclip 内置 Assistant MCP（`/mcp/paperclip`，OAuth） | 官方、以用户身份操作、内置幂等 | 需要 `authenticated` 模式、实验开关和公开 URL；没有运行日志工具 |
| B. `@paperclipai/mcp-server`（stdio） | 官方、44 个工具 | 需要 Node ≥24.11；运行/日志/取消只能用通配的 `paperclipApiRequest`，等于把任意 API 写权限交给 LLM；幂等 key、执行策略 JSON 要由 LLM 拼装 |
| C. Paperclip 官方 `paperclip-task-bridge` Skill | 官方 Hermes 模式，最小权限 | `task_bridge` key 读不到运行记录 |
| D. 自写 Hermes 插件或 MCP 服务 | 结构化工具 | 代码量和依赖更多，Hermes 升级时工具名会变（v0.19 起改为 `mcp__server__tool`） |
| **E. Hermes Skill + `pagent` CLI** | 确定性逻辑在有测试的代码里；任何 Agent 和人都能用同一个 CLI | Hermes 通过 terminal 工具调用，依赖 Skill 指导 |

## 最终选择

方案 E。Skill 位于 `integrations/hermes/skills/pagent-delegate/`，通过 `skills.external_dirs` 加载。CLI 输出 JSON，供 Hermes 解析。

## 选择原因

- 沿用 Paperclip 官方 Hermes bridge 的"Skill + 脚本"模式（方案 C），只是补上运行记录和验收证据。
- 幂等 key、验收规格、`outcome` 计算是必须可靠的逻辑，放在代码里可以测试，不交给 LLM。
- 使用独立的 Paperclip 代理身份 "Hermes"（standard key），任务的创建者在 Paperclip 中可追溯。实测该 key 在心跳运行之外只能创建任务、写文档和读取，不能修改任务；因此取消操作单独使用 board key（以用户身份）。
- 在 `local_trusted` 模式下，本机进程不带 token 也拥有 board 权限，所以 key 的划分只影响归属与审计，不构成安全边界（见 security.md）。

## 已知限制

- Hermes terminal 工具可以读取同一 OS 用户的文件，包括 `.runtime/pagent.env`。凭证隔离的边界是 OS 用户，不是 Skill。
- CLI 参数比 MCP 工具 schema 更容易被 LLM 用错；pagent 对输入做严格校验并返回明确错误。

## 重新评估的条件

- Hermes 升级到 ≥0.23 并且 Paperclip 切换为 `authenticated` 模式时，重新评估方案 A（支持 OAuth、MCP Events 推送）。
- 需要从多个 Hermes 实例或远程设备访问 Paperclip 时。
