---
type: feat
---
- 提問短清單改由 decision model 排序，BM25 改為沒設定或無法使用時的 fallback。端點、模型、token、允許專案與時限寫在 `~/.config/paulsha-hippo/decision-model.env`（0600，不進 repo），範例檔隨套件安裝；`hippo doctor` 顯示狀態但不顯示 token。
- 送出前掃描憑證、私有 IP、email、個人目錄路徑與私有字詞；每次嘗試寫一筆不含內文的收據到 `runtime/ledger/decision_model.jsonl`。
- task-memory 重排共用同一份端點、模型與 token；沒有 env 檔時仍可用 `TYPESAFE_API_KEY`。
- 新增 `custom-skills/hippo-decision-model` skill 與 `docs/decision-model.md`。
