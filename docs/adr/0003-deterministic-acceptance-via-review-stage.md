# ADR-0003：用 Paperclip 评审阶段 + process 代理实现确定性验收

- 状态：Superseded by [ADR-0008](0008-twin-and-work-tool.md)（2026-12-01：验收改由 Paperclip 里的 QA Reviewer 代理完成，确定性验收器删除）
- 日期：2026-11-27

## 决策背景

验收标准要求"测试失败不会被标记为验收通过"。Codex 自己报告的测试结果不可作为依据。Paperclip 顶层 issue 没有验收字段，审批对象也不覆盖任务完成。

## 可选方案

1. Codex 自报结果，Hermes 读取评论判断。
2. Codex 完成后（`done`），由外部程序验证，失败再把任务改回 `todo`。
3. 在任务上配置 `executionPolicy.stages=[review]`，评审者是运行确定性脚本的 `process` 代理。
4. `executionPolicy.requiredQualityReview`（只接受人工审批）。

## 最终选择

方案 3。`pagent verify` 作为 "Acceptance Verifier" 代理运行：

1. 从 `GET /api/heartbeat-runs/$PAPERCLIP_RUN_ID` 找到任务。
2. 只在任务处于 `in_review` 且当前评审者是自己时行动。
3. 读取 `acceptance` 文档，确认最新修订的作者就是任务创建者。
4. 从 `GET /api/issues/:id/heartbeat-context` 取得 worktree 路径。
5. 检查受保护路径、计算 diff，在 `codex sandbox`（workspace-write，禁网）中运行验收命令。
6. 先写入 `verification` 文档，再用同一个 `PATCH` 提交决定和评论：通过为 `done`，失败为 `in_progress`。

## 选择原因

- Paperclip 原生拦截执行者的 `done`，只有当前评审者能推进阶段（`issue-execution-policy.ts:802-909, 956-961`），任务不会绕过验收进入 `done`。
- 失败会自动退回 Codex；`maxReviewRounds` 用完后自动交给负责人，避免无限循环。
- 方案 2 会让任务短暂进入 `done`，触发下游依赖和工作区清理。

## 已知限制

- 这是流程关卡，不是安全边界：`local_trusted` 模式下本机进程可隐式获得 board 权限，执行者也可以修改 `executionPolicy`。`pagent report` 只有在"验收器写入的证据 + 已完成的执行状态"同时成立时才判定 `accepted`。
- `process` 适配器不提供任务 ID 和工作区路径，需要通过 API 发现。
- 评审者请求修改时，Paperclip 会取消评审者自己的运行（重新分配），所以证据必须在决定之前写入。
- 轮次耗尽后的升级对象是任务的 `responsibleUserId`。代理 key 不能显式设置它，但 Paperclip 会从 key 的创建者推导（实测为 `local-board`）；`pagent delegate` 在缺失时给出警告。

## 重新评估的条件

- Paperclip 提供原生的自动化检查阶段。
- 部署切换到 `authenticated` 模式并实现 OS 级隔离后，补充防绕过的服务器侧约束。
