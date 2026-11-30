---
name: 任务
about: 一项可以独立验证的研发任务
title: "[任务] "
labels: []
---

## 描述

要做什么、为什么做。引用相关文档（规格、ADR、调研）。

## 验收标准

- [ ] 具体、可验证的条件
- [ ] ...

## 验证方式

- [ ] 测试命令：`uv run pytest -q`
- [ ] 涉及 Paperclip 行为时：`.venv/bin/python evals/simulated/run.py`
- [ ] 其他手动检查：

## 依赖

- 被 #N 阻塞（同时在右侧 Relationships 设置 "blocked by"）

## 涉及文件

- `src/pagent/...`
