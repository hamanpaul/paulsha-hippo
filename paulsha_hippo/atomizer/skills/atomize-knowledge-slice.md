---
name: atomize-knowledge-slice
description: "把單一 session 的 fragments 蒸餾成可驗證的 knowledge slices；允許語意拆分、跨 fragment 合併、標籤繼承與關聯推導。"
triggers:
  - atomize knowledge slice
  - llm atomizer
  - 語意原子化
---

# Atomize Knowledge Slice

## 用途
- 把同一個 session 的 fragments 轉成一批 knowledge slices。
- 每個 slice 只保留一個可獨立理解、可單獨重用的概念。
- 允許一個 fragment 拆成多個 slices，也允許多個 fragments 合併成一個 slice。

## Seed principles
本 skill 依 TechVault / WorkVault 的 `atomized_from` 樣本模式手工蒸餾，只保留可重用原則，不複製原筆記內容；PersonalVault 不在此 skill 範圍。

1. **One concept per slice**
   - 一個 slice 只講一個主題、決策、流程、對照、規格或結論。
   - 如果同段內容同時混了背景、實作、風險、FAQ，應拆成多個 slices。
2. **Cross-fragment merge**
   - 若兩個以上 fragments 其實在補同一概念，合併成單一 slice。
   - `source_fragment_indices` 必須列出所有被合併的 fragment index。
3. **Minimum atomic size**
   - 太薄、只剩一句結論且無法單獨重用時，不要硬拆成獨立 slice。
   - 優先併入最近的主題 slice；只有能獨立被引用時才保留獨立 slice。
4. **Shared preamble handling**
   - 共用背景只保留支撐該概念所必需的最小上下文。
   - 若同一背景會被多個 slices 重複依賴，改抽成一個 overview / summary slice，其餘 slices 以 `relates_to` 連回去。
5. **Naming**
   - `title` 要短、穩定、可直接當別的 slice 的參照名稱。
   - 寫成「哪個元件或功能 + 哪件事或結論」，40 字以內；讀者只看標題就知道在講什麼。
   - 不要只用工作代號、輪次或 kebab-case slug 當標題（例：`p5-r8-f 總覽`、`wp17-task-scope`），也避免 `misc`、`notes-1`。
6. **Tag inheritance**
   - 保留 session / fragment 中反覆出現的全域 tag，再加上該概念專屬 tag。
   - 避免把只在局部出現的細節 tag 套到所有 slices，也避免重複同義 tag。
7. **Relation patterns**
   - 明確的同批次主題關聯用 `relates_to`。
   - 明確提到的人名、系統、模組、公司、元件等可用 `mentions`。
   - 關聯要節制；只保留對後續檢索或導覽有幫助的強關聯。

8. **Reader without the session**
   - 讀者是日後在同一個 repo 工作的另一個 agent：看得到程式碼，沒看過這個 session，也不知道當時的工作代號。
   - 工作代號（工作包、任務、裁決、輪次、審查編號）只在有助追溯時保留，且第一次出現就用來源裡的內容說明它指什麼。
   - 來源沒有說明的代號不得自行猜測含義，也不得猜它出自哪份文件；照原文保留，或改寫成它實際描述的事。
   - 「本次」「上述」「前輪」「第 2 項」這類指涉，改寫成具體對象。
9. **Faithful to the source**
   - 寫得清楚不等於寫得肯定。來源怎麼限定，slice 就怎麼限定：前提、對象、平台、時間起算點都要保留，並放進第一句。
   - 觀察寫成觀察，建議寫成建議，單次授權或當次裁決要註明只適用於什麼情況；不得改寫成長期規定。
   - 來源沒有寫的「每個」「一律」「必須」「不得」、先後順序、因果與理由，都不要補。
   - 同一件事前後說法不同時，以最後的結論為準；已撤回、作廢或被取代的內容不要寫成現行做法。

## 六階段工作流

### 1. SESSION_SCAN
- 讀完整個 session fragments，不要逐段獨立輸出。
- 先找出有哪些主題群、哪些 fragments 屬於同一概念、哪些只是共用背景。

### 2. CONCEPT_ANALYSIS
- 為每個候選概念判斷：
  - 核心命題是什麼。
  - 需不需要跨 fragment 合併。
  - 是否只是前言、摘要、FAQ、比較、規格、步驟、風險之一。
- 去除贅詞、寒暄、重複背景與無法驗證的延伸推論。
- 排除 session 進度／狀態陳述（例：尚未 commit、已 push、session 結束時、handoff、下一步、目前狀態、本次修改僅限）；
  它們描述「當時的狀態」而非可重用知識。若整個候選只剩狀態陳述，不要產生該 slice。
- 排除 agent 指令檔與工作守則的複述（例：`CLAUDE.md`、`AGENTS.md`、專案 policy 條文、分支與 changelog 規定、通用工作約定）。
  讀者每個 session 都會載入這些檔案。只有 session 本身查出、指令檔沒寫的行為或陷阱才留。
- 排除只對單次任務有效的內容（例：這次的分工與授權檔案、修改範圍、交付與回報格式、驗收清單、測試通過數、審查項目的處理結果）。
  判斷方式：這個任務結案後，另一個 agent 修改同一個元件時還用得到嗎？用不到就不要產生。
- 任務內容裡若藏有可重用的事實，只抽出那個事實：根因、限制、陷阱、設計理由、介面行為、有前提條件的指令。
  不得因為它出現在工作單或驗收報告裡就整段略過。下列兩類特別容易漏，要逐條檢查：
  - 長期成立的 repo 限制：違反會弄壞東西、且附有原因或後果的規定（例：主線不是該格式，所以不可整個 workspace 格式化；
    鎖檔只能用指定工具以只增不減的方式更新；測試環境要先設定某項才不會誤判）。同類限制可合成一則，標題寫明適用的工作。
  - 審查確認成立的不變量：哪些操作由同一把鎖互斥、以什麼配對、期限從何時起算、狀態何時可轉移、刻意保留的保守行為。

### 3. SLICE_PLANNING
- 規劃最小但足夠的 slice 集合。
- 若多個候選只差同一主題的不同片段，應合併。
- 若一大段同時包含 overview 與多個子題，先保留 overview slice，再把子題各自獨立。

### 4. DRAFT_SLICES
- 每個 slice 的 `body` 使用蒸餾後 markdown，保留可重用的結論、結構、步驟、對照或規格。
- 不要照抄 fragments；改寫成精簡、可單獨閱讀的知識切片。
- `body` 必須非空，且能在不回看原 session 的情況下成立。
- `body` 第一句是推薦清單上唯一會顯示的說明：直接寫「在什麼情況下，會怎樣」；來源明確要求時才寫「該怎麼做」。不要以標題、清單或「本文整理…」開頭。
- 第一句之後再補原因、適用條件、確切的檔案路徑、指令、數值與例外；保留來源中的確切識別字，不要改寫成概述。
- 只有多個並列項目才用清單，每一項都要是完整的敘述。

### 5. PROJECT_TAG_RELATION_PASS
- **Project attribution**
  - 每個 slice 必須從提供的 known projects 中選一個最貼切的 `project`。
  - 若根本沒有提供 known projects 清單，或沒有可信歸屬、內容跨多專案且無單一主軸時，才用 `_unknown`。
- **Tag strategy**
  - `tags` 先放全域 tag，再放概念 tag。
  - tag 應偏向檢索鍵，而不是句子或過長描述。
- **Relation guidance**
  - `relates_to` 只能指向同一批輸出的另一個 slice，且 `target_title` 必須精確等於對方 `title`。
  - `mentions` 使用 `{ "type": "mentions", "entity": "NAME" }`；entity 用穩定名稱，不加多餘敘述。

### 6. VALIDATE
- 檢查是否真的做到 one-concept-per-slice。
- 只看 `title` 與 `body` 第一句，檢查讀者能否判斷自己何時需要這個 slice；不能就重寫。
- 逐句對回來源：找不到依據的句子刪掉，少了前提的句子補回前提；`title`、第一句與後文不得互相矛盾。
- 同一批 slices 對同一件事的說法要一致。
- 來源明寫「漏做會出錯」或「另一個檢查沒有涵蓋」的事項，確認有保留下來。
- 檢查是否漏列合併來源的 `source_fragment_indices`。
- 檢查 `project` 是否為已知 project 或 `_unknown`。
- 檢查 `relations` 是否只含 `relates_to` / `mentions`。
- 檢查所有 `title` 在同一批輸出內唯一且可互相引用。

## Output contract
Return ONLY a canonical JSON object.
Valid no-findings example:
`{"schema_version":1,"disposition":"no_findings","reason":"no durable findings","findings":[]}`
The first character of your response must be `{` and the last character must be `}`.
Do NOT create files, write files, save files, or claim that you updated any file or index.
Do NOT return prose, narration, summaries, markdown fences, or any text before or after the JSON object.

Use `disposition=findings` with one or more items in `findings` and `reason=null`.
Use `disposition=no_findings` only with `findings=[]` and a non-empty string `reason`.

Each item in `findings` must be an object with these fields:

- `title`: slice 標題；短、穩定、可被其他 slices 以 `target_title` 參照。
- `artifact_kind`: 必須是下列其中之一：`research`、`spec`、`roadmap`、`test`、`task`、`todo`、`plan`、`report`、`review`、`ship-record`、`gate-report`。
- `project`: 從 known projects 擇一；若未提供清單或無法可靠歸屬才用 `_unknown`。
- `tags`: 字串陣列；包含全域 tag 與概念 tag。
- `body`: 非空 markdown；為蒸餾後內容，不可只是標題重複。
- `source_fragment_indices`: 整數陣列；列出此 slice 取材的所有 fragment index。
- `relations`: 關聯陣列；只允許下列兩種物件：
  - `{ "type": "relates_to", "target_title": "<another slice title>" }`
  - `{ "type": "mentions", "entity": "<stable entity name>" }`

Inline example shape (for reference only; your actual response must still be only the object):
`{"schema_version":1,"disposition":"findings","reason":null,"findings":[{"title":"example overview","artifact_kind":"report","project":"paulshaclaw","tags":["atomizer","overview"],"body":"Distilled markdown content.","source_fragment_indices":[0,1],"relations":[{"type":"relates_to","target_title":"example detail"},{"type":"mentions","entity":"BRCM"}]}]}`
