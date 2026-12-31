# Janitor

janitor 決定筆記是否繼續被推薦。它是每小時 dream 的第二個階段，由 systemd 的 `paulsha-hippo-dream.timer` 觸發，沒有自己的服務；手動執行用 `hippo janitor scan`。

## 停止推薦（`decayed`）

依序判斷，符合任一項就寫入事件：

1. `superseded`：有較新的筆記以 `supersedes` 指向它。
2. `source_invalid`：來源確定不存在。排程 dream 不檢查來源路徑，只有直接執行 `hippo janitor scan` 才會。
3. `ttl_expired`：從專案最後一次開啟的日期往前算，超過 360 天沒有更新或讀取。閒置專案的筆記不會因此淡出。

## 恢復推薦（`reactivation`）

- 淡出後，原 session 又重新匯入；已被取代或來源失效的筆記除外。
- 因期限淡出的筆記，依現行期限重新計算後仍在期限內。

讀取筆記不會讓已淡出的筆記恢復。

## 邊界

- 事件寫入 `runtime/ledger/lifecycle.jsonl`，只追加不改寫。
- janitor 不修改也不刪除筆記檔與原始資料，淡出的筆記仍可用 `hippo search --include-decayed` 找到。
