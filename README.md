# paulsha-hippo 🦛

> **Fact:** `paulsha-hippo` 是 outcome-linked engineering experience lifecycle 的唯一 authority，負責跨 vendor 經驗的 provenance、recall、applied attribution、reinforce、contradict 與 retire。

跨 LLM vendor 的經驗筆記基座：agent session 結束後自動蒸餾成原子筆記，dream 每小時整理，下次遇到相關工作時推薦給 agent。
名稱取自海馬迴（hippocampus），大腦在睡眠時固化記憶的器官。

- **不綁 vendor**：Claude Code、Codex、Copilot CLI 共用同一份筆記。
- **有來源、會退場**：每則筆記都能追到原 session；被新版取代，或超過 360 天沒有讀取或更新，就停止推薦（從專案最後一次開啟的日期往前算，閒置專案不受影響）。
- **看得到效果**：推薦、讀取、採用都留紀錄，可用 `hippo usage funnel` 查。
- **資料在本機**：內容只會送到蒸餾 CLI，以及你設定的重排服務；送出前先遮蔽。

```text
session → hooks → importer → atomize 蒸餾 → 原子筆記 → 檢索索引 → 推薦回 agent
                                 └─ dream 每小時執行：蒸餾、淡出、重建索引 ─┘
```

[互動式架構圖](docs/architecture/architecture.html)（下載後用瀏覽器開啟；依據見[事實檔](docs/architecture/facts.json)）

## 成績

| 項目 | 結果 | 條件 |
|---|---|---|
| dream 整輪 CPU | 5,497.5 s → **50.8 s**（約 108 倍） | 78,897 個筆記檔、沒有新筆記、冷快取；不含等待 LLM |
| dream 峰值記憶體 | 849 MB → **285 MB**（−66%） | 同上 |
| 任務記憶重排 NDCG@3 | 0.525 → **0.725** | 離線、60 題有相關筆記的公開題目、相關性由模型標註；對照純 BM25，每題中位 2.2 s |
| 任務記憶重排 Precision@3 | 0.472 → **0.633** | 同上 |
| 實際採用率 | **7.8%**，目標 40% **未達成** | 截至 2026-12-22（1.0.0 之前）的 3,811 個 session，由 agent 自行回報；讀過筆記的占 18.1% |

重排成績只適用於給任務系統的 `hippo task-memory`，不能用來推論每次提問的推薦，也不代表採用率會提升。
沒通過門檻的做法都沒有啟用：用模型篩掉不相關筆記（Precision@3 0.293 → 0.607，門檻 0.80）、中文分詞檢索（命中 60 → 89／100，但沒有答案的題目誤送 24 → 34／40）。
完整數據：[dream 效能與採用率](docs/dream-performance.md)、[重排與篩選](docs/h2-offline-baseline.md)、[中文檢索](docs/hybrid-trial.md)。

## Install

需要 Python 3.10 以上、`pipx`，以及已登入的 `claude` 或 `codex` CLI（蒸餾用）。

```bash
pipx install git+https://github.com/hamanpaul/paulsha-hippo
hippo init                        # 建立設定與 ~/.agents/memory；只有 Codex 時加 --backend codex-headless
hippo install hooks               # 接上各 agent CLI；Codex 要在 /hooks 信任一次
hippo install service --enable    # 每小時執行 dream
hippo doctor                      # 健檢
```

沒有 systemd 的主機改用 `hippo dream supervise`。升級與回復見[升級說明](docs/upgrade-install.md)。

| Host | 收集 session | 自動推薦 |
|---|---|---|
| Claude Code、Copilot CLI | ✅ | 每次提問 |
| Codex | ✅ | session 開始時附上 `hippo recall` 指引，是否送達模型未證實 |
| Grok | 隨包提供，尚未證實 | 尚未證實 |

## Usage

裝好後不需要手動操作。常用指令：

| 指令 | 用途 |
|---|---|
| `hippo search <關鍵字> --memory-root ~/.agents/memory` | 搜尋筆記 |
| `hippo show --agent <slice_id> --memory-root ~/.agents/memory` | 讀一則筆記的精簡版，並列出相關筆記 |
| `hippo recall --prompt <問題> --tool <名稱> --session-id <id>` | 取得與問題相關的筆記清單 |
| `hippo usage funnel --memory-root ~/.agents/memory` | 推薦 → 讀取 → 採用的統計 |
| `hippo dream status --memory-root ~/.agents/memory` | 最近一輪整理的結果 |
| `hippo requeue --all-parked --memory-root ~/.agents/memory` | 重新處理蒸餾失敗的 session |

設定檔是 `~/.config/paulsha-hippo/config.yaml`。Hippo 不管理蒸餾 CLI 的 API key 或登入狀態。其他指令見 `hippo --help`。

選用功能（設定後才會啟用）：[decision model 重排](docs/decision-model.md)、[跨電腦共用筆記](docs/storage-layout.md)。

## 文件

| 主題 | 文件 |
|---|---|
| 維運、失敗處理、遮蔽規則 | [operations](docs/operations.md) |
| 記憶庫位置、容量回收、共用筆記 | [storage-layout](docs/storage-layout.md) |
| 蒸餾 CLI 與備援順序 | [backend-matrix](docs/backend-matrix.md) |
| 各 agent CLI 的支援程度 | [cross-cli-capability-matrix](docs/cross-cli-capability-matrix.md) |
| 專案識別與登記 | [project-registry-contract](docs/project-registry-contract.md) |
| 給外部任務系統的介面 | [task-memory-provider](docs/task-memory-provider.md) |
| 匯入離線工程結果 | [outcome-binding](docs/outcome-binding.md) |
| 推薦雜訊的量測 | [push-shadow-baseline](docs/push-shadow-baseline.md) |
| 發版條件與驗收 | [release-readiness](docs/release-readiness.md) |

## Version

目前版本 `1.0.5`，驗收中。最近一次公開發版是 `1.0.4`，見 [Release 說明](https://github.com/hamanpaul/paulsha-hippo/releases/tag/v1.0.4)與 [CHANGELOG](CHANGELOG.md)。採 semver；repo policy 為 paulsha-conventions v1.0.20（`.project-policy.yml`）。

家族：[paulshaclaw](https://github.com/hamanpaul/paulshaclaw)（agent 框架）｜[paulsha-thala](https://github.com/hamanpaul/paulsha-thala)（任務調派）｜paulsha-hippo（記憶基座）｜[paulsha-conventions](https://github.com/hamanpaul/paulsha-conventions)（policy 引擎）
