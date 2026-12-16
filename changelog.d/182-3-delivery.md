---
type: test
---
- #182 R4 補上 Claude/Copilot 合成 wrapper wire 與 ledger/map 核對、無效／缺漏回執仍維持 unknown 的離線反例，以及 host canary 記錄表、停用步驟與不可將 shadow 或模擬收據當作 delivered/read 的操作說明。真實 host receipt 與 #148 私有稽核資料仍待隔離現場驗收。
- 修正 #6 核對章節位置；以合成 wire digest、attempt、授權、拒絕及 read 時序執行 fail-closed 回執核對反例，並從兩個實際 wrapper 驗證 unknown 跨旗標抑制。此驗證不寫入或冒充 host receipt。
