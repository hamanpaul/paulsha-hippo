---
type: fix
---
- `hippo dry-run-policy` 與 `hippo replay` 遇到 policy override 無法載入（YAML 語法錯誤、內容不是 mapping、未知欄位、規則缺欄位、`disable_rules_for_session` 型別錯誤、非 UTF-8）、gitleaks 無法執行或報告格式異常時，不再印出 traceback：stdout 為空，stderr 印一行原因與處理方式，結束碼非零；`replay` 不留下輸出檔。override 的錯誤訊息只含檔案路徑、例外類別與 YAML 行號，不附檔案內容（議題 237）。
- 規格與文件對齊現行程式：Stage 2 蒸餾的單次呼叫上限改為 600 秒，並寫明每個 profile 每輪每個 chunk 只呼叫一次、session 最多 6 次 attempts 與 `min(20, max(6, chunk_count + 2))` 的呼叫次數上限（僅 `max_agent_calls` 為預設值 6 時適用，設為 5 以下時照設定值、不放大）；未歸因讀取拆為「直接讀取」與「不參與聚合」兩類；記憶路徑改為 `inbox -> knowledge`，`work-centric/` 註明為相容保留、目前不使用的空目錄；`add-new-harness` skill 的 PR 議題引用改依 policy 1.0.20 的 R-17（議題 237）。
