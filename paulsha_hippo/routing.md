# 記憶流向

```text
hooks → runtime/queue/ → importer → inbox/{sessions,plans,research,reports}/
      → atomize → knowledge/<project>/<標題>--<slice_id>.md → 檢索索引 → 推薦
```

1. **收集**：Claude、Codex、Copilot、Grok 的 hooks 把 session 寫進 `runtime/queue/`。
2. **匯入**：importer 正規化、遮蔽、判斷專案，再依內容分類到 `inbox/` 的四個子目錄。遮蔽與分類一律經過 `paulsha_hippo.policy`，不得繞過。
3. **蒸餾與整理**：每小時的 `hippo dream run` 依序執行 atomize → janitor → followups → moc。atomize 透過外部 CLI 把 session 寫成 `knowledge/` 的筆記，janitor 決定筆記是否退場（見 [janitor/service.md](janitor/service.md)），moc 重建連結與檢索索引。
4. **打包**：`hippo bundle` 從筆記與 ledger 組出 replay bundle，預設不含已淡出的筆記。

各階段的狀態記在 `runtime/ledger/`：`processing.jsonl`（處理狀態）、`relations.jsonl`（筆記關係）、`lifecycle.jsonl`（淡出與恢復）、`dream.jsonl`（每輪結果）。
