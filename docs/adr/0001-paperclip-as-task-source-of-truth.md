# ADR-0001：Paperclip 作为任务唯一事实源，Integration Layer 不持久化状态

- 状态：Accepted
- 日期：2026-11-27

## 决策背景

系统同时存在三个可以"管理任务"的组件：Paperclip（Issue、Run、调度）、Hermes 内置 Kanban（`~/.hermes/kanban.db`，gateway 中默认开启 dispatcher）、以及计划中的 Integration Layer。任务状态如果分散在多处，会出现重复调度和状态不一致。

## 可选方案

1. Paperclip 管理任务，Integration Layer 只做无状态转换。
2. Integration Layer 自建 SQLite，保存委派记录、幂等 key、状态快照。
3. 使用 Hermes Kanban 管理任务，Paperclip 只作为执行器。

## 最终选择

方案 1。任务、运行、验收规格（`acceptance` 文档）、验收证据（`verification` 文档）全部保存在 Paperclip。pagent 只读取配置和凭证文件。

## 选择原因

- Paperclip 原生提供幂等创建（`idempotencyKey`，唯一索引）、执行锁、重试、重启恢复和审计记录，自建数据库只会复制这些能力。
- 文档修订记录带作者字段，可以作为验收规格的防篡改依据，不需要本地存储。
- Hermes Kanban 不具备 Paperclip 的预算、审批、适配器和 UI。

## 已知限制

- Paperclip 的幂等 key 只保留 7 天。
- 没有 Integration Layer 自己的"请求 → 任务"映射表，跨系统追溯依赖任务描述中的 `pagent-request` 标记和幂等 key。
- Hermes Kanban dispatcher 在 default profile 中仍是开启状态（当前看板为空）。为避免双重调度，Hermes Skill 禁止使用 Kanban 管理委派任务；关闭 dispatcher 需要修改用户主配置，待用户确认。

## 重新评估的条件

- 出现 Paperclip 无法表达的跨系统映射（例如一个个人工作流跨多个 Paperclip 公司或外部系统）。
- 需要超过 7 天的去重窗口。
