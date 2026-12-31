---
type: chore
---
- 新增 thala 驗收定義 `.thala/gates/integration.json` 與入口 `run.py`：在同一個程序跑 pytest。thala 不接受過程中啟動 Python、shell 或 fork，其他子程序的紀錄也有大小上限，因此會啟動子程序的測試在此略過，仍由 GitHub CI 跑完整測試；通過數低於 2,000 項視為失敗。
