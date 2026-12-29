---
type: change
---
- 一個 session 有筆記的標題修正後仍空泛時，只有那一則不發布，其他筆記照常發布，session 記為 `promoted`；先前整個 session 都會被擱置。全部不合格，或修正標題時呼叫模型失敗，仍照原流程擱置。
- 被擋下的筆記記在 processing ledger 該 session 的 `promoted` 事件，欄位 `dropped_findings` 含原標題、修正後的標題、原因與來源 fragment 編號，不含內文。atomize summary 新增 `title_dropped` 計數並附警告，該輪 dream 為 `partial`。
- 被擋下的筆記不會自動補回；`hippo requeue` 只接受 `parked` 的 session，不適用於這種情況。
