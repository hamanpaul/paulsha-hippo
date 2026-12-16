---
type: feat
---
- #182 R3 新增預設關閉的 bounded delivery 發送路徑：需要版本、硬 timeout、FIFO 與無混版 writer 能力宣告；預約採 0600 原子檔並同步落盤，完整 fd 寫入後才以 attempt ID 記錄 offered ledger，再更新 map。明確零位元失敗釋放預約，partial／逾時／中止／提交不明保留 unknown，跨旗標抑制同 session 自動注入。舊字串 API 與 recall 契約保留。
- 再以 `fstat` 驗證實際輸出 fd 為 FIFO/pipe；一般檔案或其他 fd 在預約前 fail closed。
- 補上 unknown 自動抑制期間，明確 recall 仍依既有契約運作的回歸覆蓋。
- 修正同 session reservation 的鎖內重檢、過期提交與狀態競爭；補上 EPIPE/partial 更新、read-before-offer 註記、折疊代表過濾及並發 writer/期限反例。
- 修正 read-before-offer 核對：只比較本 attempt 的 slice ID／locator，於 session lock 內以實際 offer ledger ts 判斷，保留 read 原始 ts。
- 預約前驗證 fd ownership；reservation 後任何異常都保留 unknown，且提交 deadline 到期會持久化 unknown。
- 無效 fd 能力探測例外也在預約前 fail closed，並加入零 reservation 反例。
