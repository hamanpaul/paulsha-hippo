# dream 維護成本與採用率：目標、量測與結果

本文件記錄 2026-12 這輪改善的目標定義、量測方式與結果。未達成的項目照實列出。

## 1. 目標與判定方式

| 目標 | 判定方式 |
|---|---|
| 採用率 ≥ 40% | `hippo usage` funnel 的 without-noise applied-rate。只算真實 session 自己回報的 `mark-applied`，不補寫、不代填 |
| 記憶體減半 | 一輪 dream 的程序峰值 RSS |
| 效能 100 倍 | 一輪 dream 的 CPU 時間 |
| 程式碼減半 | SLOC（不含空行、註解、docstring） |
| 測試與評測不退步 | 既有測試不修改且全過；可離線重跑的評測，新舊輸出逐位元組相同 |

dream 的量測條件：同一份記憶庫副本（約 7.6 萬個筆記檔）、無網路沙箱、LLM 後端停用（只量維護成本，不量蒸餾）、固定 `--now`。

## 2. dream 維護成本

| | 舊版（b76eefd） | 新版，冷 | 新版，暖 |
|---|---:|---:|---:|
| atomize CPU | 5,312 s | 26.2 s | 3.8 s |
| janitor CPU | 540 s | 80.4 s | 3.5 s |
| moc CPU | 3,930 s | 19.3 s | 22.3 s |
| **整輪 CPU** | **10,256 s** | **129.0 s**（約 80 倍） | **32.5 s**（約 316 倍） |
| **峰值 RSS** | **838 MB** | **307 MB**（−63%） | **228 MB**（−73%） |

各量測一輪。舊版那輪有另一個量測程序同時在跑；正式環境近期一輪是 5,700–6,800 s CPU，以它為分母，暖跑約 176–210 倍。
prompt hook 與 `hippo search` 不在這個倍數內，它們原本就在一秒以內，這輪沒有針對它們加速。

輸出比對（舊版與新版冷跑加暖跑，從同一份副本出發）：76,691 個筆記檔逐位元組相同；檢索索引 62,570 列與 coverage 零差異；
lifecycle、relations、processing 新增事件的類型與數量相同，唯一差異是下列第 3 點不再補寫的 28 筆 `promoted`。

「冷」是快取不存在的第一輪，「暖」是之後的每一輪。成本來自四處：

1. 每輪把整棵 knowledge 樹解析 9 次。改用 `runtime/cache/frontmatter.db`，檔案未變就不再解析。
2. 每個 session 都重讀整份 processing ledger。改成每輪讀一次。
3. publication recovery 對「已發布、後來又轉入其他狀態」的 session 每輪重複補寫 `promoted`。這些舊時間戳事件不會勝出，只讓 ledger 變大。改成不補寫。
4. linker 每輪改寫連結沒變的筆記。改成有變才寫。

### frontmatter 快取

- 位置 `<memory_root>/runtime/cache/frontmatter.db`，純衍生資料，隨時可刪，下一輪會重建。
- 只在非 dry-run 的 `hippo dream run` 期間使用；其他命令仍直接讀檔。
- 以 inode 為鍵，比對 dev、ctime、mtime、size。任何改寫都會更新 ctime，還原 mtime 也騙不過它。剛寫入 1 秒內的檔案不快取。
- 格式不正規的檔案不進快取，交回各處原本的 parser，錯誤處理不變。

## 3. 採用率

2026-12-22 的全期統計，以 session 為單位：

| 分群 | offered | 讀過 | 採用 |
|---|---:|---:|---:|
| 全部 | 3,811 | 18.1% | 7.8% |
| 只含機器協定 prompt | 924 | 0.0% | 0.0% |
| 其餘 | 2,887 | 23.9% | 10.4% |
| 其餘中的 codex | 962 | 64.1% | 22.7% |
| 其餘中的 claude-code | 821 | 7.1% | 7.3% |
| 其餘中的 copilot-cli | 1,104 | 1.4% | 1.9% |

讀過筆記的 691 個 session 中，223 個回報採用（32%）。

這輪的兩項改變：

- **機器協定 prompt 不再自動注入。** 這類 session 924 個，讀取與採用都是 0，注入只花 token。閘門逐 prompt 生效，因此另外確認：有讀取或採用、且能對回內容的 667 個 session，沒有任何一個含這類 prompt。注意：這會縮小分母，applied-rate 從 7.8% 變成 10.4% 屬於**口徑變化**，不是更多人採用。比較前後時請用「其餘」這一列當基準。
- **回報指引移到讀完筆記的當下。** `hippo show --agent` 帶歸因參數時，尾端附上填好的 `mark-applied` 命令。效果要由部署後的真實 session 累積才知道。

**目前採用率是 7.8%，還沒有部署後的真實資料，40% 未達成。** 即使讀過的 session 全部回報採用，以目前的讀取率，上限也只約 24%。要到 40%，必須先提高 claude-code 與 copilot 的讀取率。

## 4. 程式碼量

| | 之前 | 之後 |
|---|---:|---:|
| `paulsha_hippo/` SLOC | 30,789 | 30,673 |

減半沒有達成。對 `paulsha_hippo/` 做遞移引用分析，完全沒有引用的定義只有 164 行，已全數移除。測試的敘述覆蓋率是 85%，其餘未覆蓋的多為 hook 進入點、部署與升級路徑，都在使用中。在「既有測試全部通過」的前提下，再刪就是刪功能。

## 5. 評測

| 評測 | 新舊比對 |
|---|---|
| `hippo h2 score` v4（hidden） | 相同 |
| `hippo h2 score` v4.1（hidden） | 相同 |
| `hippo h2 score` v5（qualification） | 相同 |
| `hippo h2 freeze` digest | 相同，也等於當初登錄的值 |
| `hippo shortlist eval`（合成 query 集，自動門檻掃描） | 相同 |
| 真實索引上 400 筆查詢的 top-12 | 相同 |

`hippo h2 run` 需要呼叫外部模型，沒有重跑；它的輸入（凍結候選集）與計分都已驗證不變。`hippo shortlist eval` 只用 repo 內的合成 query 集比對；真實的已標註 query 集本機沒有。
