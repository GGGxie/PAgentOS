# AGENTS.md

给在本仓库工作的编码 Agent（Codex、Claude Code、Kiro 等）的说明。

## 项目定位

本仓库是 Personal Agent OS 的 Integration Layer。原则：能用 Paperclip / Hermes / Codex 原生能力解决的，不写代码；任务状态只存在 Paperclip 中。新增模块前先阅读 `docs/capability-gap.md` 第 5 节，并在 ADR 中说明为什么现有能力不够。

## 结构

- `src/pagent/`：Integration Layer（`paperclip.py` 客户端、`delegate.py`、`verifier.py`、`report.py`、`bootstrap.py`、`cli.py`）
- `tests/`：单元测试；`tests/fakes.py` 是 Paperclip API 的最小内存替身
- `evals/simulated/`：真实 Paperclip 上的流水线验证（模拟执行者）
- `evals/fixtures/sample-app/`：MVP 测试仓库源码（包含故意保留的 Bug，不要修复）
- `integrations/hermes/`：Hermes Skill 与 profile 脚本
- `docs/`、`tasks/`：文档、ADR、任务看板（`tasks/todo.md` 是唯一的进度记录）

## 命令

```bash
uv sync
uv run pytest -q
bin/pagent --help
```

## 规则

- 每次修改后运行 `uv run pytest -q`；涉及 Paperclip 行为的改动还要跑 `evals/simulated/run.py`。
- 写请求不要自动重试；依赖 Paperclip 幂等 key 重放。
- 子进程使用 argv 列表，不经过 shell。
- 验收逻辑只能基于确定性信号（退出码、文件路径），不要引入 LLM 判断。
- 报告中拿不到的数据标记 `unavailable`，不要估算。
- 不要修改 `.runtime/`、`~/.hermes`、`~/.codex`；不要提交任何凭证。
- 不要合并或推送代理分支。
- 文档与注释使用中文；代码标识符使用英文。
