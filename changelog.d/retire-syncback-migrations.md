---
type: removal
---
- 退役 `hippo syncback check`：它仍在找遷出 paulshaclaw 前的測試與路徑，一律回報失敗。
- 退役 7 個一次性 `hippo knowledge` 指令：`rekey`、`bucket-report`、`retitle-untitled`、`normalize-tags`、`backfill-provenance`、`mark-episodic`、`link-supersedes`。既有筆記、ledger 與已寫入的 `commit_source: backfill-approx` 等標記都不變，讀取端照常處理。需要時可從 commit `f1aac0d` 取回。
- `prune-noise` 與 `entity-hubs` 是常態維護指令，保留。
