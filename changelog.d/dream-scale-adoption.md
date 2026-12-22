---
type: change
---
- dream 維護 pass 不再每輪重複解析整個 knowledge 樹：新增 `paulsha_hippo/moc/fm_cache.py`（衍生快取 `runtime/cache/frontmatter.db`，可隨時刪除重建），並優先使用 libyaml。量測見 `docs/dream-performance.md`。
- ledger 改為串流摺疊；publication recovery 每輪只讀一次 processing ledger，不再替已發布後又轉入其他狀態的 session 重複補寫 `promoted`。
- linker 只在連結有變時才改寫筆記，不再每輪改動 mtime。
- 修正取代鏈：同標題筆記已有 A ← B 時，第三版 C 會接在 B 之後；先前因同時看到 A、B 而判為歧義，從此永遠平行累積。
- 自動 shortlist 不再對機器協定 prompt（workflow card、`Respond with OK` 健康檢查、只准回 JSON 等）注入；`hippo recall` 不受影響。這會縮小 offered 分母，比較採用率時請對照 `docs/dream-performance.md` 的分群數字。
- `hippo show --agent` 帶 `--tool`／`--session-id` 時，尾端附上填好參數的 `mark-applied` 命令；查 slice 路徑先走索引，不再走訪整個 knowledge 樹。
- 三個 PostToolUse hook 共用 `usage_read.record_file_read`；移除 13 個沒有任何引用的函式與類別。
