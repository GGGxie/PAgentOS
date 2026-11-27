# sample-app

Personal Agent OS 的 MVP 测试仓库。纯标准库 Python（3.9+），没有第三方依赖。

```bash
python3 -m unittest -q                         # 默认测试套件（tests/）
python3 -m unittest discover -s contracts -q   # 定价策略合约测试
```

模块：

- `inventory/pagination.py`：列表分页（页码从 1 开始）。
- `inventory/pricing.py`：折扣与金额取整。
