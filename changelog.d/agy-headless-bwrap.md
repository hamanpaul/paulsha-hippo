---
type: fix
---
- `contrib/local-harness` 的 `agy-headless` 改在 `bwrap` 內執行 agy：看不到使用者的家目錄與其他主機檔案，登入憑證唯讀，並以獨立設定拒絕所有指令與檔案工具，不再受使用者全域 `permissions.allow` 影響。缺少 `bwrap` 時直接失敗。
