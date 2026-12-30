# 1.0.3 issue closeout（candidate `200f0ae`）

> IC-02 證據。範圍：1.0.2（2026-12-28）之後關閉的 issue。以 `gh issue list --state closed --search 'closed:>=2026-12-28'` 查詢。

| Issue | 交付 | 內容 | 尚缺 |
|---|---|---|---|
| 131 | PR 218 | importer 寫入前套用 `policy.override.yaml` 的自訂遮蔽規則 | 無 |
| 138 | PR 217 | `hippo show` 的路徑限制、狀態誤判、引用副檔名與重複的 git 查詢 | 無 |
| 210 | PR 214、215 | 具體標題不再誤判為空泛；仍空泛時只擋下那一則 | 無 |
| 212 | PR 216 | 內建 `agy` 設定改用 launcher 並預設停用 | 無 |
| 222 | PR 227 | 跨電腦共用筆記，預設不啟用 | 尚未在兩台實際電腦之間使用 |
| 225 | PR 228 | 開場提示的讀取指令帶上歸因 | 無 |
| 226 | PR 229 | 到期淡出採計期限內的所有讀取 | 無 |

祖先關係：以上 PR 的 merge commit 皆為 `200f0ae` 的祖先。

部分交付、仍開啟：議題 151（封存保留規則與清理已交付，memory root 是否移出同步資料夾待觀察）。

## 未歸檔的 OpenSpec change

`issue-117-project-buckets`、`issue-146-task-memory-payload`、`issue-157-distiller-chain`、`issue-99-cg-max-session-chunks`，狀態與 1.0.2 相同。

## 仍 open 的已知問題（不擋 1.0.3）

- 議題 223：發布未完成時，復原會刪掉先前已提交、內文沒變的筆記。會遺失資料，自 `v0.1.1` 起存在，建議優先修正。
- 議題 224：專案設為 `secret` 後，既有筆記仍會被推薦與印出。
- 議題 99、205、208：內容與 1.0.2 相同。
