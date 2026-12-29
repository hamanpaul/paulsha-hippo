---
type: change
scope: archive
---
封存保留規則改為：判定沒有值得留的內容時，直接刪除這次的 session 文件與 fragment，不再封存；已寫成筆記的來源至少保留 365 天（原為 7 天），滿期也只列出，加 `--apply` 才刪。`archive/queue` 與筆記不受影響（議題 151）。
