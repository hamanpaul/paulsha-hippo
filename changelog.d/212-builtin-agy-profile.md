---
type: fix
---
- 內建的 `agy` 蒸餾 profile 改為預設停用，argv 改為呼叫 `contrib/local-harness` 的 `agy-headless` launcher。原本的 argv 以 `--print` 結尾，但 agy 不從 stdin 讀 prompt，因此一執行就失敗；`title` 與 `skillopt` 在 Claude、Codex 都不可用時並沒有這層備援。
- `agy-headless` backend preset 標為 unavailable：`hippo doctor` 不再因為主機上有 agy 就顯示可用，`hippo init --backend agy-headless` 會直接拒絕。
- 沒有安裝 agy 的主機，以內建設定執行 `hippo doctor --fix-backend` 或 `hippo install all` 時，不再因為找不到 agy 而失敗。
- 既有的 `config.yaml` 不會被改寫，自訂的 `agy` profile 行為不變。若檔案裡仍是先前 `hippo init` 寫入的舊 argv，請自行停用或更換，做法見 `docs/backend-matrix.md`。
