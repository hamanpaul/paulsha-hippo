---
type: fix
---
- `hippo show` 只輸出 `<memory_root>/knowledge` 之內的筆記。先前 ref 只要是既存路徑就會直接印出，`knowledge` 內連到外部的 symlink 也會照印。現在這兩種情況都回報 not found、exit 1。邊界在開檔當下逐層驗證，找到筆記之後才被換成 symlink 也讀不到庫外內容，相關筆記的摘要同樣適用。`memory_root` 或 `knowledge` 本身是 symlink 的佈局不受影響（議題 138）。
- 任務記憶 provider 在 `knowledge` 本身是 symlink（`docs/storage-layout.md` 的建議佈局）時，不再每則筆記都讀取失敗；`knowledge` 底下的 symlink 與 `..` 仍然拒絕。
- 筆記提到「目前狀態」，或同一行寫「目前…下一步…」，不再單憑這點被當成 session 狀態而降為 episodic；同一行須另有「尚未」「待辦」或「handoff」。既存筆記不會重新判定。
- 結構化引用 `cites` 與 follow-up 的位置抽取支援 `.ts`、`.js`、`.go`、`.rs`、`.java`、`.kt`。只影響之後發布的筆記與之後抽取的 follow-up。
- 專案沒有 MOC 也沒有可用筆記時，`hippo wakeup` 依規格輸出空字串；先前若仍有未關閉的 follow-up，會只印出 follow-up 那一段。
- 開啟 `check_provenance_commit`（預設關閉）時，janitor 每輪對同一個 repo 與 commit 只問一次 git。以 12,434 則筆記的快照量測，git 行程由 3,307 個降為 49 個，掃描由 19.0 秒降為 6.4 秒，判定結果相同。
