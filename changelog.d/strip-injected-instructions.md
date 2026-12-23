---
type: fix
---
- 不再把 codex 注入每個 session 的 `AGENTS.md` 全文與環境資訊拿去蒸餾。同一份專案說明先前在每個 session 都會重新產生一批筆記，是重複筆記的主要來源；已在佇列中的 session 也會在切分時濾掉。
