# 1.0.1 issue closeout（candidate `bec6704`）

> IC-02 證據。範圍：1.0.0（2026-12-24）之後關閉的 issue。以 `gh issue list --state closed --search 'closed:>=2026-12-15'` 查詢，
> 最近一筆為議題 185（2026-12-15），已列入 `release-1.0.0-closeout.md`。

1.0.1 沒有關閉任何 issue。內含的工作對應下列仍 open 的議題，由 PR 204 以 merge commit 併入：

| Issue | 1.0.1 交付的部分 | 仍未完成 |
|---|---|---|
| 議題 96 | 離線匯入、重播與查詢工程結果（`hippo outcome`） | 關聯最多為弱關聯，不自動調整權重 |
| 議題 148 | 漏斗診斷與凍結試驗比較器 | 採用率目標未達成 |
| 議題 181 | 中文檢索離線比較 | 無解題誤送增加，正式搜尋維持原路徑 |
| 議題 182 | 短清單位元組上限與送達追蹤，預設關閉 | 主機管線驗證、來源檢查接受 `knowledge/` 內的符號連結 |
| 議題 183 | 停止混合檢索的決議紀錄 | 依決議暫停 |

祖先關係：`296966d`（原 1.0.1 候選）、`97b1515`（1.0.0 證據）、`bd004f9`（整合分支）皆為 `bec6704` 的祖先。

## 未歸檔的 OpenSpec change

`issue-117-project-buckets`、`issue-146-task-memory-payload`、`issue-157-distiller-chain`、`issue-99-cg-max-session-chunks`，狀態與 1.0.0 相同。

## 仍 open 的已知問題（不擋 1.0.1）

- 議題 99、131、151：內容與 1.0.0 相同。
- 議題 205：本版驗收時確認。很長的 session 可能無法在單輪時限內蒸餾完而被擱置，已完成的段落不會保留。
