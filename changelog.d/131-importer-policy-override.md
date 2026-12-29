---
type: fix
---
- importer 改用與 `check_boundary` 相同的有效 policy，`policy.override.yaml` 的自訂遮蔽規則現在會套用到寫入 inbox 的標題、摘要、對話、提問、路徑等欄位（議題 131）。先前只有 `dry-run-policy` 與讀取端會套用，實際 ingest 沒有套用也沒有提示。每個 session 重新載入設定，修改後不需重啟。
- 行為改變：`disable_rules`／`disable_rules_for_session` 也會作用於 importer，被停用的內建規則不再遮蔽 inbox 內容。`processing.jsonl`、`dream.jsonl` 與 `_failed/` 證據仍固定使用內建規則，不受影響。
- 行為改變：override 有不認得的頂層欄位（例如把 `append_regex_rules` 拼錯）、規則不是清單或物件、`detector` 不是 `regex`、symlink 斷掉時會報錯，先前會略過並當成沒有這條規則。提問短清單、`hippo show` 等使用同一份設定的功能也會一併停止輸出，直到修好為止。
- override 無法載入時，importer 不寫入 inbox，payload 原樣留在 `runtime/queue/`，並在 `log/hooks.log` 記下佇列檔、錯誤類別與設定檔路徑；修好後可重跑同一個檔案。佇列檔格式錯誤與檔案讀寫錯誤也會記在同一處，先前由 hook 啟動時看不到。
- `cwd` 命中遮蔽規則時，project 記為 `_unknown`，不再把佔位字串當成專案名稱。
- `hippo dry-run-policy`／`hippo replay` 的 `override_path` 改為實際載入的檔案；沒有載入時為 null。
- `hippo recovery` 的設定雜湊改為追蹤實際使用的 `policy.override.yaml`；計畫建立後若修改規則，apply 與 rollback 會因設定不符而拒絕執行。
