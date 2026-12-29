---
type: fix
---
- 內建的 `agy` 蒸餾 profile 改為預設停用，argv 改為呼叫 `contrib/local-harness` 的 `agy-headless` launcher。原本的 argv 以 `--print` 結尾，但 agy 不從 stdin 讀 prompt，因此一執行就失敗；`title` 與 `skillopt` 在 Claude、Codex 都不可用時並沒有這層備援。
- `agy-headless` backend preset 標為 unavailable：`hippo doctor` 不再因為主機上有 agy 就顯示可用，`hippo init --backend agy-headless` 會直接拒絕。
- 新產生的設定不再啟用 agy，因此在沒有安裝 agy 的主機上，`hippo doctor --fix-backend` 與 `hippo install all` 不會再因為找不到 agy 而中止。
- 既有 `config.yaml` 裡的 `agy` profile 不會因為這次變更而被停用或改寫，自訂的 `agy` profile 行為不變。若檔案裡仍是先前 `hippo init` 寫入的舊 argv，請自行停用或更換，做法見 `docs/backend-matrix.md`。
