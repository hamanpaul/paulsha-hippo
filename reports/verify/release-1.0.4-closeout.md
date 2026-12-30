# 1.0.4 issue closeout（candidate `8c1ead1`）

> IC-02 證據。範圍：1.0.3（2026-12-30T05:06:29Z）之後關閉的 issue。以 `gh issue list --state closed --search 'closed:>=2026-12-30'` 查詢。

| Issue | 交付 | 內容 | 尚缺 |
|---|---|---|---|
| 223 | PR 232 | 發布未完成時，不再刪除沿用或已提交的筆記；重試時會重新寫出新筆記 | 不會找回過去已遺失的筆記 |

祖先關係：PR 232 的 merge commit `08c0016` 是 `8c1ead1` 的祖先。

## 未歸檔的 OpenSpec change

`issue-117-project-buckets`、`issue-146-task-memory-payload`、`issue-157-distiller-chain`、`issue-99-cg-max-session-chunks`，狀態與 1.0.3 相同。

## 仍 open 的已知問題（不擋 1.0.4）

- 議題 224：專案設為 `secret` 後，既有筆記仍會被推薦與印出。
- 議題 99、205、208：內容與 1.0.3 相同。
- 議題 151：封存保留規則與清理已在 1.0.3 交付；memory root 放在持續同步的 vault 內時，檔案量仍會增加同步程式的記憶體用量，是否移出待觀察。
- 尚未開議題：session 變長後重新蒸餾，新舊兩版內容相近的筆記會並存。先前版本就有這個行為。
- 尚未開議題：復原過、之後沒有重試成功的發布，每輪 dream 會多記一筆 `publish_rollback`，不影響筆記。
- 尚未開議題：`hippo recall` 查無結果時，與索引不存在時的輸出相同。
