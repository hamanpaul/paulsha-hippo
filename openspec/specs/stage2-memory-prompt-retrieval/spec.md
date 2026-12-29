# stage2-memory-prompt-retrieval Specification

## Purpose
規範如何依當前任務篩選、排序及合併相關記憶，讓代理在送出提示時取得可按需讀取的短清單。專案無法辨識或查無結果時允許任務照常進行。

## Requirements
### Requirement: 任務條件式短清單注入（UserPromptSubmit）

memory prompt-retrieval hook SHALL 於 UserPromptSubmit 解析 session 的 project、由當前 prompt 建構 FTS 查詢、對該 project 跑既有 bm25 檢索（`search.py`）、套用 relevance gate，並將 top-k（預設 k=3、上限 5）結果以**短清單**注入為 additional context：每列為「標題 · 一行摘要 · 該 slice 的絕對路徑 · `slice_id`」。

#### Scenario: 取用指引
- **WHEN** 系統顯示短清單或 recall 提示
- **THEN** 清單後的取用提示 SHALL 依 `shortlist.read_hint` 切換：`show`（預設）時提示「相關項用 `hippo show --agent <slice_id> --tool <tool> --session-id <session_id>` 取內容」且命令中的 tool／session_id SHALL 由 hook 填好；`read` 時維持「相關項用 Read 開啟路徑取全文」。無 prompt-time hook 平台的 recall 指引（`_wakeup_common.recall_guidance_hint`）SHALL 同步使用相同的 hint 模式。

#### Scenario: 無可用結果
- **WHEN** hook 無法提供候選項
- **THEN** hook SHALL 為 best-effort：project 無法解析、index 不存在、無命中或任何例外時，MUST NOT 注入、MUST NOT 阻斷或干擾 prompt，且 exit 0。

#### Scenario: 相關 prompt 產生短清單
- **WHEN** 在可解析 project 的 session 送出與某些 knowledge slice 相關的 prompt，且檢索有過 gate 的命中
- **THEN** hook SHALL 注入 ≤k 列短清單，每列含標題、一行摘要、該 slice 的絕對路徑與 `slice_id`，並依 `read_hint` 附 show 或 Read 提示

#### Scenario: hint 模式為 show 時命令已填好歸因參數
- **WHEN** `shortlist.read_hint` 為 `show`（或未設定）
- **THEN** 提示中的 `hippo show --agent` 命令 SHALL 含本 session 的 `--tool` 與 `--session-id`；設為 `read` 時提示 SHALL 與既有 Read 提示相同

#### Scenario: trivial 或無命中 prompt 不注入
- **WHEN** prompt 經 `to_fts_query` 後為空（如 `/effort`、純標點）或檢索無過 gate 命中
- **THEN** hook MUST NOT 注入任何短清單，prompt 照常進行

#### Scenario: 機器協定 prompt 不自動注入
- **WHEN** prompt 開頭符合固定的機器協定樣板（`retrieval.is_machine_prompt`：workflow card 執行指令、`Respond with OK` 類健康檢查、只准回傳指定 JSON、固定句數輸出）
- **THEN** 自動 hook MUST NOT 注入短清單，也 MUST NOT 寫 offered 事件；`hippo recall` 等顯式檢索 SHALL 不受影響；一般 prompt 內文引用這些字句時 SHALL 照常注入

#### Scenario: 無內容 prompt 不自動注入
- **WHEN** 整句 prompt 只有招呼、連線測試或「繼續」（`retrieval.is_contentless_prompt`，如 `hi`、`test`、`resume`、`繼續`）
- **THEN** 自動 hook MUST NOT 注入短清單，也 MUST NOT 寫 offered 事件；顯式檢索與含有其他內容的 prompt SHALL 不受影響

#### Scenario: 未知 project 或 index 缺失不注入
- **WHEN** cwd 解析為 `_unknown`，或 `retrieval.db` 不存在
- **THEN** hook MUST NOT 注入，且 exit 0

#### Scenario: 任一錯誤不干擾 prompt
- **WHEN** 檢索或注入過程發生任何例外
- **THEN** hook SHALL log warning、不注入、exit 0，prompt 不受影響

### Requirement: 以 decision model 排序短清單

已設定 decision model 時，系統 SHALL 以其評分重排 bm25 候選，再取 top-k 注入；bm25 順序 SHALL 作為 decision model 未設定或無法使用時的 fallback。端點、模型、token、允許的專案與時限 SHALL 由 `<config root>/decision-model.env` 或同名環境變數提供，token MUST NOT 出現在 repo、log、收據或 `hippo doctor` 輸出。

#### Scenario: 可用時依模型排序
- **WHEN** 設定完整、專案在允許清單內，且可推薦的候選多於 k
- **THEN** 系統 SHALL 送出提問與最多 12 則候選，依評分結果決定注入的 top-k，並寫一筆 `status: applied` 收據

#### Scenario: 未設定
- **WHEN** 沒有任何 decision model 設定，或已設為 `off`
- **THEN** 系統 MUST NOT 對外連線，短清單 SHALL 與 bm25 順序的結果相同

#### Scenario: 無法使用時回退
- **WHEN** 專案不在允許清單、逾時、連線失敗、回應不合法，或字詞清單讀不到
- **THEN** 短清單 SHALL 與 bm25 順序的結果相同，prompt MUST NOT 受阻，並 SHALL 寫一筆含原因的 `status: fallback` 收據

#### Scenario: 送出前掃描
- **WHEN** 提問命中內建規則（憑證、私有 IP、email、個人目錄路徑）或私有字詞
- **THEN** 系統 MUST NOT 送出任何內容；只有個別候選命中時，該候選 MUST NOT 送出且 SHALL 留在原名次

### Requirement: 搜尋查詢的 FTS 淨化套用

`hippo search` CLI 入口與 `search()` 函式 SHALL 於查詢進入 SQLite FTS5 前套用 `to_fts_query()` 進行淨化，防止 `word:` 形式之 column-filter 形查詢觸發 SQLite `no such column` 或語法錯誤。

#### Scenario: column-filter 形查詢不致語法錯誤

- **WHEN** 對 `search()` 傳入 `build: f5df394`、`tag:123` 或 `col:` 等 column-filter 形查詢
- **THEN** 查詢 MUST NOT 拋出 `sqlite3.OperationalError` 或 `SearchIndexError`，且回傳 list（可為空）

#### Scenario: sanitize 後 token 仍可命中

- **WHEN** 索引語料含 body 為 `build f5df394 details` 之 slice，且查詢為 `build: f5df394`
- **THEN** 結果 MUST 命中該 slice（sanitize 後 tokens `build`／`f5df394` 以 OR-join 比對，不因淨化而搜不到）

### Requirement: per-prompt 記錄 offered 與對齊映射

對每次注入的短清單，hook SHALL append 一筆 offered 記錄至持久 ledger（含 `session_id`、`project`、`ts`、`offered`=該批 `{sl_id, path}` 陣列），並維護 per-session 的 `sl_id ↔ 絕對路徑` 雙向映射（`runtime/wakeup/<tool>__<sid>.offered.json`，跨本 session 多次 prompt 累積），供 read 歸因對齊。寫入失敗 MUST NOT 影響注入或 prompt（best-effort）。

#### Scenario: offered 落地含 id 與路徑
- **WHEN** 某次 UserPromptSubmit 注入了短清單
- **THEN** ledger SHALL 新增一筆含該批 `{sl_id, path}` 的 offered 記錄，且 per-session 映射 SHALL 含各 sl_id↔path

#### Scenario: 未注入則不記 offered
- **WHEN** 該 prompt 未注入短清單（無命中／未知 project）
- **THEN** MUST NOT 寫 offered 記錄

### Requirement: session 內去重（同 slice 不重複 offer）

prompt-retrieval hook SHALL 於注入前讀回 per-session offered 映射（`runtime/wakeup/<tool>__<sid>.offered.json` 之 `by_id`），過濾本 session 已 offer 過的 `sl_id` 後才注入。檢索端 SHALL 過取候選（fetch 上限 > k），使過濾後仍能以次佳候選補位至 k 筆。過濾後無剩餘候選時 MUST NOT 注入、MUST NOT 追加 offered 記錄（維持「未注入不記錄」不變量，offered 分母不灌水）。映射檔缺失或損毀時 SHALL fail-open（視為空集合、照常 offer），且任何讀取錯誤 MUST NOT 阻斷或干擾 prompt。去重範圍為單一 session：新 session MUST NOT 受先前 session 的 offered 影響。offered 映射的檔案路徑 SHALL 由讀寫兩端共用之單一函式產生（防 drift）。

#### Scenario: 重複 prompt 以次佳補位

- **WHEN** 同 session 先後送出兩個相關 prompt，且第一次已 offer 了最佳候選，池內仍有其他相關候選
- **THEN** 第二次注入 MUST NOT 含第一次已 offer 的 `sl_id`，且 SHALL 以次佳候選補位注入

#### Scenario: 候選枯竭不注入不記錄

- **WHEN** 同 session 再次送出相關 prompt，但所有相關候選皆已 offer 過
- **THEN** hook MUST NOT 注入任何短清單，且 offered ledger 與 per-session 映射 MUST NOT 新增記錄

#### Scenario: 新 session 不受舊 session 去重影響

- **WHEN** 另一個 session 送出相同 prompt
- **THEN** hook SHALL 照常注入該 session 尚未 offer 過的候選

#### Scenario: 映射損毀 fail-open

- **WHEN** per-session offered 映射檔內容非法（無法 parse）
- **THEN** hook SHALL 視為空集合照常注入，MUST NOT 拋出例外或干擾 prompt

### Requirement: 短清單摘要行資訊量（跳過標題重複行）

短清單摘要 SHALL 取 slice body 中第一句有內容的內文：跳過 YAML frontmatter、空白行、Markdown 標題、程式碼區塊、表格列，以及正規化後與該 slice `title` 相同之行（正規化 SHALL 忽略大小寫、空白、標點與底線差異，例如 `# Overview` ≈ `overview`、`Review Summary` ≈ `review-summary`）。以冒號結尾的引導句 SHALL 與下一句相接。沒有內文時 SHALL 退回第一個不重複 title 的小標題。摘要 SHALL 去除清單與粗體標記，且不超過 160 字元。全部行皆為標題重複（或 body 無可用行）時，摘要 SHALL 為空字串——注入列仍含標題與絕對路徑，MUST NOT 以標題重複行充當摘要。

#### Scenario: 首行為標題重複時取下一個有資訊行

- **WHEN** 某 slice `title` 為 `overview`，body 首行為 `# Overview`、次行為具體技術結論
- **THEN** 注入摘要 SHALL 為該具體技術結論行，MUST NOT 為 `Overview`

#### Scenario: 首行為小標題時取其下的內文

- **WHEN** 某 slice body 以 `## 適用範圍` 開頭，其下為具體內容
- **THEN** 摘要 SHALL 為該具體內容，MUST NOT 為 `適用範圍`

#### Scenario: 全部為標題重複時摘要為空

- **WHEN** 某 slice body 僅含與 title 正規化後相同的行
- **THEN** 摘要 SHALL 為空字串，注入列仍含標題與路徑

#### Scenario: 首行非標題重複時行為不變

- **WHEN** 某 slice body 首行為與 title 不同的實質內容
- **THEN** 摘要 SHALL 為該首行（與既有行為一致）

### Requirement: 短清單同主題折疊 keep-newest

prompt-retrieval hook 在 `shortlist.collapse_same_topic`（預設 true）開啟時，SHALL 於 claim 前對過取的候選依 `paulsha_hippo/topic.py` 的同主題判定分組：兩筆同組 ⇔ 同 `project`（或同 `projects.yaml` 頂層 `families:` 宣告的 family）且（canonical title 相等 ∨ 任一 `aliases` 相等 ∨ 標題 token Jaccard ≥ 0.6 且 token 數 ≥ 4）；每組只保留 `captured_at` 最新者，其餘 sl_id SHALL 寫入該次 offered ledger 記錄的 `collapsed` 陣列（不進 per-session 去重集合，也不計入 offered 分母）。

#### Scenario: 維持搜尋排序與專案邊界
- **WHEN** 短清單使用搜尋結果
- **THEN** `search()` 本身 MUST NOT 加入新鮮度排序或改變既有 determinism；`search()` 回傳 SHALL 多帶 `captured_at`。flag 關閉時行為 MUST 與現行一致。沒有 family 設定時，不同 project 的候選 MUST NOT 被視為同主題。

#### Scenario: 同主題三筆只 claim 最新
- **WHEN** 過取的 12 筆候選含 3 筆同 project、canonical title 相同但 `captured_at` 不同的 slice
- **THEN** 注入的短清單 SHALL 只含最新那筆，offered ledger 該筆記錄的 `collapsed` SHALL 含另外 2 個 sl_id，下一個 prompt 若命中同組 SHALL 仍以最新者為準

#### Scenario: 短標題與跨 project 不折疊
- **WHEN** 兩筆標題 token 數 < 4 且僅 Jaccard 相似，或兩筆分屬未設 family 的不同 project
- **THEN** MUST NOT 折疊，兩者皆可被 claim

#### Scenario: flag 關閉回到現行行為
- **WHEN** `config.yaml` 設 `shortlist.collapse_same_topic: false`
- **THEN** hook MUST NOT 折疊，offered 記錄 MUST NOT 含 `collapsed`

### Requirement: 跨電腦共用筆記

設定 `shared_knowledge` 後，dream SHALL 於本機索引建成功後，把可推薦的筆記單向複製到 `<shared_knowledge>/<本機主機名>/<slice_id>.md`，並另建只含有共用筆記之專案的混合索引；MUST NOT 改動其他子資料夾、本機索引或原本的筆記。只有短清單、`hippo recall` 與指定專案的 `hippo search` SHALL 使用混合索引。未設定時行為 SHALL 與沒有此功能相同。設定只對設定檔指定（或預設）的 `memory_root` 生效。

#### Scenario: 別台的筆記可被推薦
- **WHEN** 另一台電腦的子資料夾有同一個 repo 的筆記，即使兩台記錄的專案名稱不同（完整 remote 或簡稱）
- **THEN** 短清單與 `hippo search --project` SHALL 能找到該筆記，`hippo show <slice_id>` SHALL 能讀取，讀取紀錄 SHALL 寫在本機

#### Scenario: 停止推薦後撤下
- **WHEN** 筆記在原本那台不再可推薦
- **THEN** 下一輪 dream SHALL 從自己的子資料夾移除該檔；別台查詢時 SHALL 略過已不存在的檔案並補滿筆數

#### Scenario: 本機索引失敗或資料夾不存在
- **WHEN** 本機索引未建成功，或 `shared_knowledge` 指定的資料夾不存在
- **THEN** 該輪 MUST NOT 增刪任何已複製的筆記

#### Scenario: 混合索引不可用
- **WHEN** 混合索引不存在、損壞、比本機索引舊、不含該專案，或設定已移除
- **THEN** 推薦與搜尋 SHALL 改用本機索引，結果與未設定時相同

#### Scenario: 不安全的資料夾
- **WHEN** 共用資料夾解析 symlink 後與 `memory_root` 或 `knowledge` 互相包含、自己的子資料夾是 symlink、設定的不是絕對路徑（可用 `~/`），或路徑無法讀取
- **THEN** 系統 MUST NOT 讀寫該資料夾，dream SHALL 記一則警告，推薦與搜尋 SHALL 改用本機索引

#### Scenario: 別台檔案有問題
- **WHEN** 別台的檔案讀不到、格式不符、id 與檔名不同或重複
- **THEN** 系統 SHALL 略過該檔並計數，MUST NOT 讓本機該輪 dream 降級；id 重複時本機優先
