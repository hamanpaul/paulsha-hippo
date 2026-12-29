---
type: change
scope: policy
---
同步 hamanpaul project policy 1.0.17 → 1.0.20：`.project-policy.yml`、`Policy Check` workflow（`uses:` 與 `policy_engine_ref` 釘選至 `ac4ce62569c9186195ce53d7f63ed75b8bef3b86`）、canonical `CLAUDE.md` 與 `README.md` 的版本引用。對本 repo 的影響：R-17 只引用不關閉 issue 時改為警告；R-21 改為掃描 PR 內每個 commit 與作者身分；PR 標題、內文或 label 變動時會重跑 policy 檢查；檢查失敗的規則會直接列在 Actions log。`branch_source` 與 R-27 為選用，本次未啟用。
