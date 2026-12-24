# 1.0.0 issue closeout（candidate `896fed4`）

> IC-02 證據。範圍：0.1.2（2026-08-08）之後關閉的 21 個 issue。關閉方式取自 GitHub GraphQL 的 `CLOSED_EVENT`；
> 每個 merge commit 都以 `git merge-base --is-ancestor <merge> 896fed4` 驗證為 candidate 的祖先。
> 驗收證據摘自各 PR 內文，本次沒有逐一重跑；candidate 本身的全套測試見 matrix 的 AR-01。

| Issue | 標題 | Closing PR | Merge commit | 驗收證據與缺口 |
|---|---|---|---|---|
| 議題 117 | fix(importer): worktree 與主 repo 解析成不同 project——registry 缺 remotes 導致 knowledge bucket 碎裂 | PR 161 | `06f86825` | 三種 cwd × 四種登記狀態的回歸測試；change `issue-117-project-buckets` 尚有 1 項部署後驗證未勾，未歸檔 |
| 議題 118 | 補齊 executor 注入覆蓋 | 無 | N/A | NOT_PLANNED：依議題 148 的 STOP 條款關閉，理由已留言 |
| 議題 125 | docs(release): 凍結敘述被自身 commit 推翻——需明寫「程式碼凍結」語意與 candidate ⟷ 部署 build 的差異判準 | PR 127 | `0cc978cd` | 文件規則已寫入 `docs/release-readiness.md`，0.1.2 依此發版 |
| 議題 132 | chore(policy): 同步 project policy 1.0.15 → 1.0.17 | PR 133 | `480103a8` | 全套 1764 passed、4 skipped |
| 議題 134 | 新增 Hippo memory KPI 唯讀稽核 skill | PR 135 | `b03db458` | 全套 1782 passed、4 skipped |
| 議題 136 | feat(hygiene): knowledge 層衛生——provenance.commit、同主題 supersedes、show --agent、episodic 層、follow-up ledger | PR 137 | `7bf692ad` | 全套 1949 passed、4 skipped；change 已歸檔（`2026-09-03-issue-136-knowledge-hygiene`） |
| 議題 139 | hippo --help crashes: unescaped % in show subcommand help | PR 140 | `38b15ce6` | 新增逐一 render 各子命令 help 的測試，修正前 FAIL、修正後 PASS |
| 議題 141 | fix(test): atomizer 測試繞過隔離直寫正式 config.yaml，蒸餾靜默中斷一週 | PR 143 | `ca3186a3` | atomizer 測試改用共用隔離 helper，不再讀寫正式設定 |
| 議題 142 | fix(atomize): 重新派送已有 session_key 處理紀錄的文件時被靜默略過 | PR 144 | `ebfdeeff` | 兩個回歸測試；全套 1952 passed、4 skipped |
| 議題 146 | feat: 建立通用 task memory payload 與 capability-aware 內容交付 | PR 149 | `2ad12050` | payload schema 與 delivery 已交付；change `issue-146-task-memory-payload` 仍有 4 項未勾（Cortex 接線、canary、utility trial、跨 repo review），未歸檔 |
| 議題 153 | closeout: issue-18-luna-closeout-followup-v7 | 無（PR 62 已於 0.1.2 交付） | N/A | record issue；關閉時未附驗收留言 |
| 議題 155 | feat: task memory production retrieval provider 與 CLI（cortex#857 接線） | PR 156 | `3835e487` | 全套 1984 passed、4 skipped；含 Cortex validator 契約 fixture |
| 議題 157 | fix(atomizer): 蒸餾鏈三段式浪費——cg 必敗、claude 約 11 分鐘後 invalid_output、全部不可用時略過原因不留紀錄 | PR 162 | `59b76ec6` | 略過原因落帳、必敗 profile 持久退避、argv 根因修正；change `issue-157-distiller-chain` 20/20 完成但未歸檔 |
| 議題 158 | feat(hooks): push shortlist 雜訊基準線與確定性收窄 shadow 量測（#148 H1） | PR 159 | `881562c3` | hook 注入內容逐位元不變的測試；shadow 量測 |
| 議題 164 | feat(bench): H2 離線 benchmark 的凍結 as-of BM25 基準線（#148 H2 C 組前置） | PR 165 | `48838b1d` | 全套 2202 passed、4 skipped |
| 議題 167 | feat(bench): H2 離線 A／B／C benchmark runner 與計分（#148 H2 C 組） | PR 168 | `87e8f275` | 全套 2219 passed、4 skipped |
| 議題 169 | feat(bench): H2 C 組第二輪（v4.1）：C 是否值得取代 BM25 的分層離線 benchmark | PR 172 | `1874a1be` | 純文件：登錄第二輪結果（no-go） |
| 議題 173 | feat(bench): H2 v5 Q0：JEV 連續分數重排序（R75-slot-v1）的全新資料 qualification | PR 175 | `d0e310d1` | 純文件：登錄 Q0 結果 |
| 議題 176 | feat(task-memory): v5 Q1 R75 重排序 shadow（feature flag 預設關閉） | PR 177 | `3b93e863` | 全套 2249 passed、4 skipped；預設關閉 |
| 議題 179 | v5 Q2：task-memory R75 A/B 模式（HIPPO_TASK_MEMORY_RERANK=ab，預設關閉） | PR 178 | `b347722e` | 全套 2253 passed、4 skipped；預設關閉 |
| 議題 185 | 公開 Cortex 任務預設採用 JEV System One R75 重排序 | 無（由 commit 關閉） | `254303d2` | 關閉時未附驗收留言 |

## 未歸檔的 OpenSpec change

| Change | 狀態 |
|---|---|
| `issue-117-project-buckets` | 15/16；剩部署後以實際 ledger 驗證 worktree session 的歸屬 |
| `issue-146-task-memory-payload` | 10/14；剩 Cortex 接線、canary、utility trial 與跨 repo review |
| `issue-157-distiller-chain` | 20/20；待歸檔 |
| `issue-99-cg-max-session-chunks` | 4/4；議題 99 仍 open，`cg` profile 目前停用 |

## 仍 open 的已知問題（不擋 1.0.0）

- 議題 99：copilot 鏈路對大 session 輸出不可解析的 JSON；正式設定已停用 `cg`。
- 議題 131：`importer/sanitizer.py` 繞過使用者的 policy override。
- 議題 151：memory root 位於持續同步的 vault 內、archive 無界成長。
- 議題 96、138、148、181、182、183、184：功能擴充或後續研究。

## 無對應 issue 的 PR

PR 186 至 201 是本次維護批次，無 closing issue；其中 PR 196、197 已由 PR 199、198 退回。
