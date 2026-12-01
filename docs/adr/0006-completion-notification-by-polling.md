# ADR-0006：Phase 1 通过轮询获知任务结果

- 状态：Accepted
- 日期：2026-11-27

## 决策背景

Hermes 需要知道 Paperclip 任务完成或失败。Paperclip 没有通用出站 webhook；WebSocket 事件没有重放；内置 MCP Events 只能回调公网 HTTPS 地址。

## 可选方案

1. 用户询问时，Hermes 调用 `pagent report`（拉取）。
2. Hermes cron 定时调用 `pagent report`，状态变化时发到飞书。
3. 本地转发器订阅 Paperclip WebSocket，再调用 Hermes webhook。
4. 自写 Paperclip 插件，订阅 `issue.updated` 并签名推送到 Hermes webhook。

## 最终选择

Phase 1 采用方案 1；方案 2 作为可选配置写入 Skill 文档，由用户决定是否启用（需要改动 default profile 的 cron）。

## 选择原因

- 拉取模式以 Paperclip 为唯一事实源，不会因为丢失事件产生错误结论。
- 方案 3、4 都需要新的常驻进程或 TypeScript 插件，Phase 1 没有证明其必要性。

## 已知限制

- 用户需要主动询问，或启用 cron 后接受最多一个轮询周期的延迟。

## 重新评估的条件

- 实际使用中出现"需要立即知道结果"的场景，或任务数量使轮询成本明显上升。

## 更新（2026-12-01）

[ADR-0008](0008-twin-and-work-tool.md) 删除了 `pagent report`。拉取的方式不变：用户询问时，Hermes 用 Assistant MCP 的读取工具（`paperclip_read_task` 等）读取任务、评论和交付物；方案 2 改为 Hermes cron 调用同样的工具（[#23](https://github.com/GGGxie/PAgentOS/issues/23)）。
