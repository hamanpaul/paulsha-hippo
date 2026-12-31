---
type: fix
---
- 修議題 239：gitleaks 沒有產生有效報告（結束碼不是 0 或 10、報告檔與 stdout 都沒有內容、結束碼與報告不一致、報告項目格式錯誤）時，`hippo dry-run-policy` 與 `hippo replay` 改為檢查失敗，不再當成「沒有發現機密」。gitleaks 改以 `--exit-code 10` 執行，只有結束碼 0 與 10 會被接受。需要 gitleaks v8.3.0 以上。
