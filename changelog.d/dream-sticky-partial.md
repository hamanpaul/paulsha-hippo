---
type: fix
---
- dream 不再每輪固定回報 `partial`：已處理過的 inbox 文件被重複略過（警告與計數照留）、讀取 MOC 索引頁或 entity hub 而沒有 `slice_id`，都不再算異常。其他警告、跳過與缺 `slice_id` 的一般筆記仍為 `partial`。
