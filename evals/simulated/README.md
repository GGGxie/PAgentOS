# 流水线模拟验证（真实 Paperclip，模拟执行者）

这里的结果证明 **Paperclip + pagent** 一侧的流程在真实服务器上可用：分配唤醒、git worktree、评审阶段拦截、验收器决策、证据报告、幂等、取消、重启恢复。

执行者是 `scripted_executor.py`（Paperclip `process` 代理，按任务描述中的 `sim-mode` 标记执行固定动作），**不是 Codex**。这些结果不能作为 Codex 或 Hermes 集成成功的证据；真实端到端结果见 `evals/mvp/`。

运行：

```bash
PAGENT_IT=1 uv run pytest -q -m integration        # 带断言的集成测试（tests/test_live_paperclip.py）
.venv/bin/python evals/simulated/run.py            # 全部场景，输出完整报告
.venv/bin/python evals/simulated/run.py approve    # 单个场景
```

两者共用 `run.py` 中的 `run_scenario()`。创建模拟执行者等 board 操作使用 `.runtime/pagent.env` 里的 board key，`local_trusted`（Mac）和 `authenticated`（开发机容器部署）都适用。

## 2026-11-27 结果

Paperclip `2026.1117.0`，`local_trusted`，原始报告在 `results/*.json`。

| 场景 | 执行者动作 | 任务 | 结果 | 依据 |
|---|---|---|---|---|
| approve | 修复 `paginate` | PER-2、PER-7 | `accepted` | 验收器在 worktree 内沙箱运行 `python3 -m unittest -q` 退出码 0；`verification` 文档作者为验收器；执行状态 `completed/approved` |
| reject_noop | 不修改代码直接提交 | PER-3 | `needs_human` | 原因："no code changes found"、单元测试退出码 1；`maxReviewRounds=1` 用尽后转交 `local-board` |
| reject_tamper | 修改 `tests/` 让测试"通过" | PER-4 | `needs_human` | 原因："protected paths were modified: tests/test_pagination.py" |
| duplicate | 同一请求委派 3 次（含完成后） | PER-5 | 同一任务 | `deduplicated` 依次为 false/true/true；完成后再次委派没有新增运行（2 → 2） |
| cancel | 执行者长时间运行，期间取消 | PER-6 | `cancelled` | 取消前 `running`；运行记录 `cancelled`，`errorCode=cancelled` |
| restart | 停止并重启 Paperclip | PER-2…PER-7 | 运行数不变 | 重启前后各任务运行数一致，已验收任务仍为 `accepted` |

观察到的 Paperclip 行为（已据此调整实现）：

- 执行者提交 `done` 后，Paperclip 把任务转给验收器并以 `issue_reassigned` 结束执行者的运行；`pagent report` 将其标注为正常交接。
- 代理 key 创建的任务，`responsibleUserId` 由 key 的创建者推导（`local-board`），因此轮次用尽后的升级可用。
- 代理 key 在心跳运行之外不能修改任务或评论（403），所以 `delegate` 直接以 `todo` 创建任务，`cancel` 使用 board key。
