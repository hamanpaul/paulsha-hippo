---
type: fix
---
- `hippo show` 只輸出 `<memory_root>/knowledge` 之內的筆記。先前 ref 只要是既存路徑就會直接印出，`knowledge` 內連到外部的 symlink 也會照印。現在這兩種情況都回報 not found、exit 1。`memory_root` 或 `knowledge` 本身是 symlink 的佈局不受影響（議題 138）。
- 任務記憶 provider 在 `knowledge` 本身是 symlink（`docs/storage-layout.md` 的建議佈局）時，不再每則筆記都讀取失敗；`knowledge` 底下的 symlink 與 `..` 仍然拒絕。
