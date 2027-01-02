# Changelog

本專案所有重大變更都會記錄在此檔案。

格式基於 [Keep a Changelog 1.1.0](https://keepachangelog.com/zh-TW/1.1.0/)，
本專案遵循 hamanpaul project policy v1.0.20。

## [Unreleased]

## [1.0.5] - 2027-01-02

### Added

- `hippo task-memory` 的 `provide` 與 `fetch` 在啟用跨電腦共用筆記時，也會取得別台同一個 repo 的筆記。未啟用時輸出不變，R75 適用的專案仍只查本機（議題 244）。
- 新增 `hippo task-memory submit`：Thala 結案後可以送入這張 claim 的經驗，走既有的 importer 與蒸餾。同一張重送相同內容只處理一次（議題 246）。
- `hippo task-memory submit` 接受選填的 `note_usage`，記錄附給 Thala job 的筆記與使用情形。`hippo task-memory usage` 列出每則筆記附上幾次、各種使用情形各幾次。只記錄，不影響排序（議題 249）。
- 新增 thala 驗收定義 `.thala/gates/integration.json` 與入口 `run.py`：在同一個程序跑 pytest。thala 不接受過程中啟動 Python、shell 或 fork，其他子程序的紀錄也有大小上限，因此會啟動子程序的測試在此略過，仍由 GitHub CI 跑完整測試；通過數低於 2,000 項視為失敗。

### Fixed

- `tests/test_project_resolver.py` 的暫存目錄改放系統暫存區，不再建在 checkout 旁邊，修正 thala 的 integration gate 固定有 23 項測試失敗。
- 修議題 239：gitleaks 沒有產生有效報告時，`hippo dry-run-policy` 與 `hippo replay` 改為檢查失敗，不再當成沒有發現機密。gitleaks 改以 `--exit-code 10` 執行，只接受結束碼 0 與 10，且結束碼要與報告一致；需要 gitleaks v8.3.0 以上。
- `hippo dry-run-policy` 與 `hippo replay` 遇到 policy override 無法載入（YAML 語法錯誤、內容不是 mapping、未知欄位、規則缺欄位、`disable_rules_for_session` 型別錯誤、非 UTF-8）、gitleaks 無法執行或報告格式異常時，不再印出 traceback：stdout 為空，stderr 印一行原因與處理方式，結束碼非零；`replay` 不留下輸出檔。override 的錯誤訊息只含檔案路徑、例外類別與 YAML 行號，不附檔案內容（議題 237）。
- 規格與文件對齊現行程式：Stage 2 蒸餾的單次呼叫上限改為 600 秒，並寫明每個 profile 每輪每個 chunk 只呼叫一次、session 最多 6 次 attempts 與 `min(20, max(6, chunk_count + 2))` 的呼叫次數上限（僅 `max_agent_calls` 為預設值 6 時適用，設為 5 以下時照設定值、不放大）；未歸因讀取拆為「直接讀取」與「不參與聚合」兩類；記憶路徑改為 `inbox -> knowledge`，`work-centric/` 註明為相容保留、目前不使用的空目錄；`add-new-harness` skill 的 PR 議題引用改依 policy 1.0.20 的 R-17（議題 237）。

### Docs

- README 縮短並加入成績表（dream 效能、離線檢索品質、實際採用率與未通過的做法），維運細節移到新的 `docs/operations.md`；架構圖與 `facts.json` 對齊 1.0.4，補上 decision model、跨電腦共用筆記與 task memory；更正文件中與現行程式不符的說明。
- 1.0.4 的發版證據（不含於 `v1.0.4` tag）：readiness matrix 重綁到 candidate `8c1ead1`，16 項全部重新取證並通過；新增 `reports/verify/release-1.0.4-closeout.md`，README 與 `docs/release-readiness.md` 改為已發布狀態。

## [1.0.4] - 2026-12-30

### Fixed

- 發布沒有完成時，復原不再刪除沿用的舊筆記。重新蒸餾同一個 session 時，內文沒變的筆記會沿用原檔；先前只以雜湊判定歸屬，會把它們當成這次的產物刪掉。改以 frontmatter 的 `publication_id` 判定，既有的發布紀錄不需遷移（議題 223）。
- 提交失敗後重試同一個發布時，會重新寫出筆記。先前會沿用失敗那次的「已就位」紀錄而跳過寫檔，session 被標為完成，筆記卻不存在，也沒有提示（議題 223）。
- 提交紀錄已寫進帳本後才發生的錯誤，不再刪除已提交的筆記；下一輪會補上缺少的狀態紀錄（議題 223）。

### Docs

- 1.0.3 的發版證據（不含於 `v1.0.3` tag）：readiness matrix 重綁到 candidate `200f0ae`，16 項全部重新取證並通過，並註明議題 223 不在 AR-07 的涵蓋範圍；新增 `reports/verify/release-1.0.3-closeout.md`，README 與 `docs/release-readiness.md` 改為已發布狀態。

## [1.0.3] - 2026-12-30

### Added

- 新增跨電腦共用筆記：各台設定同一個 `shared_knowledge` 資料夾後，每輪 dream 把本機可推薦的筆記單向複製過去，其他電腦的推薦、`hippo recall`、`hippo search --project` 與 `hippo show` 都能使用；預設不啟用，未設定時行為不變（議題 222）。

### Security

- `contrib/local-harness` 的 `agy-headless` 改在 `bwrap` 內執行 agy：看不到使用者的家目錄與其他主機檔案，登入憑證唯讀，並以獨立設定拒絕所有指令與檔案工具，不再受使用者全域 `permissions.allow` 影響。缺少 `bwrap` 時直接失敗。
- importer 寫入 inbox 前會套用 `policy.override.yaml` 的自訂遮蔽規則；先前只有讀取端套用，也沒有提示。設定檔無法完整套用時會報錯並保留佇列檔，不再略過寫錯的規則（議題 131）。

### Fixed

- session 開場提示的 `hippo show` 指令補上 `--tool` 與 `--session-id`，照著讀筆記會留下讀取紀錄，不再低估採用率（議題 225）。
- `hippo show` 只輸出 `knowledge` 之內的筆記；`knowledge` 本身是 symlink 時，任務記憶 provider 不再每則都讀取失敗。另修正「目前狀態」被誤判為 session 狀態、引用不支援 `.ts`／`.go`／`.rs` 等副檔名，以及 janitor 對同一個 commit 重複查詢 git（議題 138）。
- 以「Task」「Report」「Todo」開頭的一般標題不再被判為空泛，避免整個 session 因此被擱置。字首規則改為只套用在 slug（純 ASCII、不含空白），例如 `task-cockpit-swap`。
- 一個 session 裡有筆記的標題修正後仍空泛時，只有那一則不發布，其他筆記照常發布；被擋下的筆記記在 processing ledger 的 `dropped_findings`（議題 210）。
- `contrib/local-harness` 的 `agy-headless`：不再使用 `--mode plan`（agy 可能改回待核可的計畫，而不是要求的輸出），去除回覆外層的 Markdown fence，預設模型改為 `gemini-4-neon-high`（agy 已不接受原本的 `gemini-3.6-flash-high`）。
- 內建的 `agy` 蒸餾設定改用 `agy-headless` launcher 並預設停用；原本的 argv 一執行就失敗，`hippo doctor` 卻顯示可用（議題 212）。
- 筆記到期淡出改為採計期限內的所有讀取，不再只看最近 30 天；滿 360 天但期限內讀過的筆記會繼續推薦。搜尋排名加分仍只看 30 天（議題 226）。

### Changed

- 筆記的淡出期限由 90 天改為 360 天，並改由該專案最後一次開啟的日期往前推算；閒置專案的筆記不再因時間經過而淡出。先前因到期淡出的筆記，下一輪 dream 會以新規則重算，未到期者自動恢復；`wiki-moc.md` 的 Faceout 不再列出已恢復的筆記。
- 封存保留規則改為：判定沒有值得留的內容時，直接刪除這次的 session 文件與 fragment，不再封存；已寫成筆記的來源至少保留 365 天（原為 7 天），滿期也只列出，加 `--apply` 才刪。`archive/queue` 與筆記不受影響（議題 151）。
- 同步 project policy 1.0.17 → 1.0.20：只引用不關閉 issue 的 PR 改為警告，機密掃描改看 PR 內每個 commit；PR 標題、內文或 label 變動時會重跑檢查。

### Docs

- 1.0.2 的發版證據（不含於 `v1.0.2` tag）：readiness matrix 重綁到 candidate `f96223a` 並逐項重新取證，AR-11 列為 pending；新增 `reports/verify/release-1.0.2-closeout.md`，README 與 `docs/release-readiness.md` 改為已發布狀態，並說明 1.0.1 收回的原因。

## [1.0.2] - 2026-12-28

### Added
- 提問短清單改由 decision model 排序，BM25 改為沒設定或無法使用時的 fallback。端點、模型、token、允許專案與時限寫在 `~/.config/paulsha-hippo/decision-model.env`（0600，不進 repo），範例檔隨套件安裝；`hippo doctor` 顯示狀態但不顯示 token。
- 送出前掃描憑證、私有 IP、email、個人目錄路徑與私有字詞；每次嘗試寫一筆不含內文的收據到 `runtime/ledger/decision_model.jsonl`。
- task-memory 重排共用同一份端點、模型與 token；沒有 env 檔時仍可用 `TYPESAFE_API_KEY`。
- 新增 `custom-skills/hippo-decision-model` skill 與 `docs/decision-model.md`。

### Security
- decision model 的 HTTP 連線不跟隨轉址，避免 token 被帶到其他位址。

### Docs
- 拆分兩段過長的規格需求，`openspec validate --all --strict` 全數通過；規範內容不變。

## [1.0.1] - 2026-12-28

### Fixed
- task-memory 接受設定的記憶根目錄別名與實體路徑。讀取時仍逐層拒絕 knowledge 內部的符號連結。
- 補齊 OpenSpec 規格用途與缺漏的驗證情境。

### Added
- #96 離線匯入、重播與查詢歷史工程結果。正式來源最多為弱關聯，不會自動改權重。
- #148 在原有報表增加漏斗診斷，另提供凍結試驗比較器，分開評估檢索、呈現與工程效益。
- #181、#183 增加中文檢索離線比較。無解誤送增加，維持原詞路徑，暫停混合檢索。
- #182 提供短清單位元組限制及送達狀態追蹤，預設關閉。啟用前須另驗主機管線。
- #180 支援 Grok session 截取與筆記建議。

### Changed

- 整合 1.0.1 候選版（`296966d`）與 1.0.0：保留 1.0.0 的 dream 快取、依核心數縮放的忙碌門檻、實質摘要與讀後回報提示，並納入上列 1.0.1 功能。
- 1.0.0 的發版證據（不含於 `v1.0.0` tag）：readiness matrix 重綁到 candidate `896fed4` 並逐項重新取證，新增 `reports/verify/release-1.0.0-closeout.md`，README 與 `docs/release-readiness.md` 的版本狀態更正為 1.0.0 已發布；能力矩陣補上本版複查結果，copilot 收集端標為未重新驗證，grok 標為未證實。

## [1.0.0] - 2026-12-24

### Added

- #176 task-memory R75 重排序 shadow（`HIPPO_TASK_MEMORY_RERANK=shadow`）：只對 public paulsha-cortex 生效，正式輸出不變，另算 R75 並寫 shadow receipt；打開需 Paul 核准。
- task-memory R75 A/B（`HIPPO_TASK_MEMORY_RERANK=ab`）：task ID 固定分組；A 維持原輸出並背景量測，R75 同步套用重排序，失敗回退 A 並記錄實際交付 manifest 與 fallback receipt。
- #173 v5 Q0 結果：R75-slot-v1（JEV 連續分數重排序）在 60 題全新 cortex 題目上通過 qualification（ΔNDCG@3 ＋0.200、p90 2.4 s），見 `docs/h2-offline-baseline.md` 第 12 節。
- #173（決策紀錄 v5）H2 連續分數重排序 Q0 工具：R75-slot-v1（單題 Noul、不可送出候選位置不動、固定 top-3、逾時回退）、L 對照組（Codex gpt-6-luna@max）、`hippo h2 split|run|score --protocol v5`。
- #169 H2 第二輪（v4.1）結果：hidden 40 題判定 no-go，Hippo × JEV 相關性篩選結案（見 `docs/h2-offline-baseline.md` 第 10 節）。
- #169 C 問法 `rev3`（v4.1 dev 唯一一次修訂，試過不採用）：把本題要改的程式碼或流程的規格、契約、測試預期明寫進 yes；dev 上沒有比 rev2 好，hidden 沿用 rev2。
- #169（#148 H2 C 組第二輪，v4.1）：`hippo h2 split` 分層抽 dev／hidden；`h2 run`／`h2 score` 的 `--protocol v4.1`（C 問法 rev2、B 只報告、品質穩定門檻）；抽樣腳本可排除先前各輪題目並分批追加。
- #167（#148 H2 C 組）`hippo h2 run`／`hippo h2 score`：在凍結候選集上跑 A／B／C 離線 benchmark。
  - A：BM25 top-3；B：Claude 篩 0–3 則；C：JEV 逐則 yes／no，依 BM25 名次取前 3。
  - C 送出前以私有字詞清單再掃 payload；JEV key 只讀 environment。
  - 依 2026-09-27 決策紀錄 v4 計分並判定 go／no-go。
  - 第一輪 hidden 24 題判定 no-go（見 `docs/h2-offline-baseline.md` 第 8 節）。
- #164（#148 H2 C 組前置）`hippo h2 freeze`：H2 離線 benchmark 的凍結 as-of BM25 基準線。
  - as-of 檢索：只取 issue 建立前的 slice；
  - 純 bm25 top-12，A 組＝前 3；
  - 索引快照＋digest，可重現；
  - 送出前掃描：只取標題＋內文前 800 字元；私有字詞清單不進 repo。
- `scripts/h2_sample_tasks.py`：以固定 seed 與配額抽出 44 題 public issue task。
- `docs/h2-offline-baseline.md`：規則、格式、私有資料放置，以及 task 抽樣與 hidden 組成規則。
- Push shortlist 雜訊基準線與確定性收窄 shadow 量測（#158，#148 H1）：新增 `shortlist.push_shadow.*` 設定（預設關閉），開啟後 prompt hook 照舊注入，另把「`score = -bm25` 門檻＋最多 0–3 則」的收窄結果（收窄前後 note id、bm25、注入字元量）寫進獨立的 `runtime/ledger/push_shadow.jsonl`，注入內容逐位元不變、不呼叫 LLM、失敗與超時不影響注入、`hippo recall` 不記；新增 `hippo shortlist eval`（凍結 query 集上的 Precision@3／Noise@3／Relevant-missed@12／注入字元量，`--sweep` 校準門檻，逐位元可重現）與唯讀的 `hippo shortlist freeze`（沿 hook 同一條候選路徑、含同主題折疊，產生待標註骨架）；格式、指標與校準方式見 `docs/push-shadow-baseline.md`。
- Issue #151 store 佈局與 archive 回收：`memory_root`（解析 symlink 後）落在持續同步／被掃描樹（預設偵測 `.obsidian`／`.stfolder`／`.dropbox`，可用 `HIPPO_SYNC_MARKERS`／`HIPPO_SYNC_ROOTS` 設定）時，`hippo doctor` 警示（不改 exit code）、`hippo dream run` 啟動與 `hippo init` 對 stderr 警示。新增 `hippo archive gc`：以 processing ledger 為準回收已落成 knowledge（預設 `promoted`，可加 `--include-no-findings`）之 session 的 `archive/sessions`、`archive/fragments` 衍生副本；`archive/queue` raw capture 是 recovery／backfill 來源，一律保留。預設 dry-run 輸出統計與刪除清單、`--retention-days` 保留窗、冪等，`--apply` 需 dream lock 並逐檔核對 inode；未落成、parked、pending、無法歸因與被 knowledge provenance 引用者一律保留。遷移與回滾步驟見 `docs/storage-layout.md`。
- Hippo #155 task-memory production provider：新增 `hippo task-memory provide|fetch` JSON subprocess protocol，依 project registry 精確授權 repo，重用 MOC scoped search 與 #146 payload helper，產生 canonical SHA-256 manifest；note fetch 僅讀本次 manifest 綁定項目，並以 redacted bytes 驗 hash/version，不寫既有 Hippo usage ledger。契約與 Cortex adapter 接線見 `docs/task-memory-provider.md`。
- #146 正式規劃：通用 task memory payload、capability-aware delivery、tool-neutral evidence 與 Cortex host adapter 依賴（僅規劃，不代表 runtime 已完成）。
- 新增 repo-local `custom-skills/hippo-memory-kpi/`：唯讀產生 7/30 天 session→atomic note、note machine-valid/searchable、Agent offer→read→applied KPI，固定排除 observer/no-findings 污染並區分 Cortex source material、offer、read、applied 與 Codex 可觀測下限。
- Issue #136 knowledge 層衛生（provenance）：SessionEnd hook 補截 git commit/branch/dirty 快照，importer/atomizer 貫通六鍵 provenance（新增 `commit_source`/`branch`/`dirty`），新增一次性 migration `hippo knowledge backfill-provenance` 近似回填既有 slice 的 commit 與 cites，janitor 新增可選 `check_provenance_commit` 將 dangling commit 視為 `source_invalid`。
- Issue #136 knowledge 層衛生（show --agent）：新增 `hippo show --agent <slice_id>` 精簡 note 視圖（省約 70% token）並記 read 歸因；shortlist hint 依新設定 `shortlist.read_hint` 改建議 `hippo show --agent` 換取全文。
- Issue #136 knowledge 層衛生（supersedes）：新增 `paulsha_hippo/topic.py` 同主題判定與 `projects.yaml families:`；shortlist 依 `shortlist.collapse_same_topic` 同主題折疊只留最新；新增 `hippo knowledge link-supersedes` 一次性回填跨 session 同主題的 supersedes 連結（auto/review 分層；只有 auto 可 `--apply`，`--apply --tier review` 拒絕並 exit 2，模糊配對一律經報表勾選後 `--accept` 覆核）。
- Issue #136 knowledge 層衛生（episodic）：新增 session 狀態句分類器（`episodic_filter`），蒸餾時自動把純狀態陳述降層為 `memory_layer: episodic`（不進 MOC index、不刪檔）；新增一次性 migration `hippo knowledge mark-episodic` 降層既存 note（可 `--revert`）。
- Issue #136 knowledge 層衛生（follow-ups）：body 內 `path:line` 引用抽成 `cites` frontmatter；新增可行動語句 ledger（`followups.enabled`）與 `hippo followups list|verify|close|extract`，接入 dream verify、wakeup brief 與 KPI report。

### Changed

- 1.0.0 重新定版：repo owner 於 2026-12-24 決定移除從未發布 GitHub Release 的 `v1.0.0`（`f75ffa1a`）與 `v1.0.1`（`3837db1d`）tag，兩者的內容併入 1.0.0。16 個 release gate 全數通過後，才在受測的 candidate commit 打 `v1.0.0` 並發布。
- **不相容變更**：移除 `hippo syncback` 與 7 個一次性 `hippo knowledge` 指令（見 Removed）。仍需要時可從 commit `f1aac0d` 取回。
- 切段蒸餾恢復為每批只看自己的 fragments：附上其他批對照雖然減少遺漏與誤導，但盲評中的小錯、一次性內容與未解釋代號增加，不符合「評測不得退步」，因此退回。
- 蒸餾規則與 skillopt 評分標準恢復為先前版本：以原評分器在 skillopt 驗證集抽 36 件比較，平均分由 0.810 降為 0.748，超過 0.05 的雜訊範圍，不符合「評測不得退步」，因此退回。
- 設定檔載入改用欄位表與共用工具，移除永遠執行不到的重複檢查；`projects.yaml` 改以標準 YAML 解析，接受行尾註解與行內清單，壞檔記警告後略過。
- 推薦清單的一行說明改取第一句有內容的內文，不再停在「適用範圍」「事實」這類小標題，並限制在 160 字內。
- `hippo show --agent` 在內文後列出至多 3 則相關筆記，讓 agent 能順著往下讀。
- 效能文件補上新舊版在同一份資料的冷跑對照：整輪 CPU 約 108 倍、峰值記憶體少 66%。
- 建立 frontmatter 快取時略過用不到的 `distiller` 區塊，第一輪 dream 的解析時間約少一半；格式不符時仍完整解析。
- skillopt 可定期安全執行：每輪抽樣有上限（預設約 57 次外部呼叫）、進步超過 `min_gain` 才改寫、結果存到設定目錄不再被重裝蓋掉；`hippo install service --skillopt-weekly` 啟用每週排程。
- 排程 dream 的忙碌門檻改依核心數縮放（每核心 0.75，至少 4.0），多核主機不再因固定 4.0 常被整輪跳過；`hi`、`test`、`resume` 這類無內容 prompt 不再自動注入 shortlist。
- dream 維護 pass 不再每輪重複掃描整庫：同條件量測整輪 CPU 10,256 s → 32–95 s（依主機負載）、峰值記憶體 838 MB → 228 MB，筆記與索引輸出不變。修正同標題筆記第三版起不再接上取代鏈的問題。機器協定 prompt 不再自動注入 shortlist；`hippo show --agent` 尾端附 `mark-applied` 命令。量測與未達成項目見 `docs/dream-performance.md`。
- #185 公開 `paulsha-cortex` 的合格 task-memory 請求預設採用 JEV System One R75，保留 `off`、`shadow`、`ab` 及失敗回退。正式收據標記 `mode=r75`。修正 `fetch` 無法取得重排前第 4 至 12 名中已交付的切片。
- 版號 `0.1.2` → `1.0.0`（MAJOR bump，repo owner 於 2026-09-26 明確核可）：同步 `VERSION`、`pyproject.toml`、兩處 `__version__`、`scripts/build_release_artifact.py` 的 manifest 預設值與斷言真實版號的測試。1.0.0 為 release candidate，readiness gate 從 pending 起算，全數 attest 後才打 `v1.0.0` tag（見 `docs/release-readiness.md`）。
- `.cortex/work-items.yaml` 補登錄 12 個已交付 cortex work item 的 `github_issue` link（含 closeout 票 #153），清掉 cortex daemon 的 `missing_issue` 反覆觀測；不建 run、不派工。
- 0.1.2 的 post-tag 發版證據（本身不含於 `v0.1.2` tag，故記於此而非下面已定稿的 `[0.1.2]` 段）：`reports/verify/release-readiness-matrix.json` 由 `f5df394` 重綁至 candidate `ddeba3a3`（wheel `919d685d…`），依 `bind_candidate()` 漂移語意作廢全部既有 `passed` 後逐 gate 重新 attest，**16/16 passed**；`reports/verify/release-0.1.2-closeout.md` 新增追加批次段，涵蓋 `f5df394..ddeba3a3` 期間關閉的 10 個 issue，closing PR 的 merge commit 逐筆以 `git merge-base --is-ancestor` 驗證為 candidate 祖先。

### Removed

- 退役 `hippo syncback` 與 7 個一次性 `hippo knowledge` 指令：`rekey`、`bucket-report`、`retitle-untitled`、`normalize-tags`、`backfill-provenance`、`mark-episodic`、`link-supersedes`。既有筆記不受影響。

### Fixed

- dream 不再每輪固定回報 `partial`：已處理過的 inbox 文件被重複略過（警告與計數照留）、讀取 MOC 索引頁或 entity hub 而沒有 `slice_id`，都不再算異常。其他警告、跳過與缺 `slice_id` 的一般筆記仍為 `partial`。
- 從本機 worktree 再 clone 的 repo、以及無 remote 或已刪除的 `<repo>-worktrees/<x>`，改歸回所屬專案，不再以本機路徑或目錄名另開專案。
- 不再把 codex 注入每個 session 的 `AGENTS.md` 全文與環境資訊拿去蒸餾。同一份專案說明先前在每個 session 都會重新產生一批筆記，是重複筆記的主要來源；已在佇列中的 session 也會在切分時濾掉。
- 修 issue #117：worktree 與主 repo 解析成不同 project、knowledge bucket 碎裂（registry 只登記 roots 時 `<repo>-worktrees/<branch>` 落 raw remote 另開 bucket）。`resolve_project` 將 linked worktree 歸併為主 repo root 再比對 roots、目錄名 fallback 以主 repo root 命名，三種 worktree 慣例收斂到同一 slug；暫存根（預設系統暫存目錄，`HIPPO_EPHEMERAL_ROOTS` 可覆寫）下無 remote 的 checkout 歸 `_unknown`，不再產生 `checkout` 假 project（觸發時記 debug log）。importer discovery 對恰等於主 repo root 的 registered root 以現場探測 remote 補登 `remotes`（祖先 root／他 slug 已認領／payload-only 不補）。新增 `hippo registry backfill-remotes`（預設 dry-run，`--apply` 於 registry lock 內依當下檔案備份並輸出回復指令，同名備份已存在時加序號後綴、不互相覆寫，區分已寫入／已收斂／schema 拒寫，冪等）與唯讀 `hippo knowledge bucket-report`（bucket 合併去向、rekey dry-run 指令、`_unknown` 成因分類、目錄錯置的 relocation；不搬檔，實際合併屬 P2）。
- 修 issue #157 蒸餾鏈三段式浪費：(1) router 對 circuit 開啟的 profile 不再靜默略過，改留 `circuit_open after <category>` 的 `ineligible` 略過紀錄（不消耗 agent call、不佔 `max_attempts`、不改變真實失敗後的 park 分類），全部被略過時 `_failed/` 的 `error` 與 `attempts_detail` 逐一列出每個 profile 的原因；(2) 新增 `paulsha_hippo/agent_health.py`，確定性必敗（啟動 30 秒內 nonzero exit 且 stderr 開頭為 CLI 參數解析或憑證錯誤）寫入 `runtime/agents/profile-health.json` 指數退避（1 小時起、加倍、上限 24 小時），退避中以 `backoff <kind> until <UTC>` 略過；狀態依 task class 分開，dream／`hippo atomize`、title importer／`hippo retitle`、skillopt 共用，可能改變狀態的判斷一律在檔案鎖內重讀（取鎖最多 2 秒、逾時 fail-open），`hippo doctor` 顯示 `health[<task_class>]=backoff(...)`；(3) cg 必敗根因是 copilot CLI 1.0.88 把 `---` 開頭的 `-p` 值當旗標，launcher 改用 `--prompt=<值>`；(4) claude `invalid_output` 根因是 Claude Code 預設系統提示要求 Markdown 排版，claude profile argv 加 `--system-prompt <輸出契約>`（合成 session 實測 main argv 4/6 失敗 → 11/11 合法），parser 嚴格度不變。部署中的使用者 config 需另行同步 claude argv。
- 修 issue #141：四個 atomizer 測試繞過僅在 pytest 下才生效的 `_isolate_runtime_config` fixture（用 `python3 -m unittest` 等方式直接執行時會完全跳過 `conftest.py`），直接讀寫使用者真實 `~/.config/paulsha-hippo/config.yaml`（2026-08-25 生產事故：蓋成單一 fake-agent profile，31 筆 session parked，蒸餾靜默停擺一週）。新增共用 helper `tests/atomizer_config_testutil.py::isolated_atomizer_config()`，四個測試改用它在測試主體內自行隔離 `HIPPO_CONFIG_ROOT`；另新增 `tests/conftest.py` regression guard 比對真實 config 的 bytes 是否被任何測試動過。
- 修 issue #142：`_split_pass()` 對已有處理狀態的 session_key（`split`／`parked`，或 `promoted`／`no-findings` 且 inbox 內容 hash 未變）完全靜默跳過，重新派送已處理過的文件時 `slices: 0, skipped: 0, warnings: []`，外觀跟「inbox 空的」一樣，實際上文件被略過、原封不動留在 inbox。兩個 skip 分支補上具名 `warnings` 項目與獨立的 summary counter `skipped_already_processed`；跳過語意本身未變。
- lifecycle 詞彙表改為記憶平面與治理平面的聯集，修復與 `paulsha-cortex` 的跨平面對齊 FAIL：`lib/lifecycle/schema.PHASES` 新增 cortex 的首階段 `claim`，成為 `("claim", "research", "define", "plan", "build", "verify", "review", "ship")`。`claim`（cortex 的 work item 認領）與 `research`（本平面記憶 slice 的調查階段）語意不同、不可互相改名，故採聯集——既有 235 個 `phase: research` slice 零遷移即維持合法。`PHASES` 在本平面只做成員資格檢查與 gates 產生、不決定順序，擴充不改變既有行為，`current_phase` 預設仍為 `research`。三套套件之間維持零 import 依賴，相等性續由 paulshaclaw 的消費端對齊測試守。**本項於 0.1.2 凍結後才落地，不含於 `v0.1.2`，隨 0.1.3 發布。**

## [0.1.2] - 2026-08-08

### Added
- Entity hub 同步（#107）：新增 `moc/entity_hub.py` 維護 knowledge 層 `entities` 子目錄的 hub 頁，讓 linker 物化的 `[[EntityName]]` mentions 連結有持久解析目標——缺頁補 stub（`entity_kind: unclassified`＋反向連結清單）、既有頁只重刷反向連結段落（人工/agent 分類欄位保留；提及全消失刷成 0 篇不留死連結）、`alias_of` 歸戶 canonical、含 `#` 的 entity 於前綴頁維護 `## <錨點>` 段落（每輪整段重刷，slice 改名/新增 mentions 都進場）、外來檔一律拒寫；回報兩軌——`warnings` 只裝暫時性 I/O 失敗，結構性狀態記 `stats.structural` 不污染 dream clean 判定（#101 教訓）。`run_moc()` 接入（隨 dream hourly timer 自動執行），並新增 CLI `hippo knowledge entity-hubs（--dry-run|--apply）`：dry-run 有待辦、或 apply 有 I/O 失敗即 exit 1 供排程健檢。
- Prompt-time shortlist 新增 offer 早停機制：同一 `(tool, session_id)` 歷史 offer 事件數達
  `OFFER_STOP_AFTER_EVENTS`（8）門檻、且 session 從未出現讀取或 applied 訊號時，
  `build_shortlist_and_record` 提前回傳空字串，不再注入 shortlist、不記新 offered ledger
  事件。實測：9 次 offered→read 中 7 次發生在第 0-1 個 offer 事件、第 7 個事件之後零讀取，
  對長期不讀的 session 持續 offer 是純 context 污染；曾有讀取／applied 的 session 永不早停。
  事件計數搭在既有 offered ledger 掃描路徑上，無新增 ledger 掃描成本。`build_shortlist_and_
  record` 新增 `bypass_early_stop` 參數，`hippo recall`（使用者主動召回）傳 `True` 略過早停，
  自動 UserPromptSubmit hook 維持早停；`memory_usage.jsonl` 判讀改串流逐行讀，不整檔載入。
- `moc.search` 新增可注入 UTC `usage_now`／`usage_window_days` 的 usage-boost index metadata；預設窗口 30 天，`usage_boost = min(0.04, 0.01*log2(1+read_count))`，`base_score` 間距 > `0.04` 不被反轉。
- janitor retention base 改為 `max(captured_at, active_since_ts, valid last_read_at)`；future read 不得延長 TTL，`superseded`／`source_invalid` 優先序與 read 不 reactivation 維持不變。CLI usage/funnel 以 one-shot raw iterators 折疊 compact per-session/per-slice state，不再保留 ledger-wide raw row lists。
- `hippo usage funnel`：新增 session 層級漏斗報表，以收到非空記憶 brief 的 session 為分母，統計 offered → read → applied 的轉換率，並提供 per-tool 與被讀取 slice 的 top-N 特徵；支援 `--since`、`--json` 及既有／新版 offered ledger 格式（#18）。
- Issue #18 closeout：`docs/cross-cli-capability-matrix.md` 補齊 `hippo usage funnel --memory-root <path> --json` 契約文字，定義 `session citation`、`unique-slice coverage`、`offered-to-read conversion` 與 `applied`（非 read/citation proxy）四項語意；JSON 契約補上 `unique_slice_coverage`（`offered` / `read` / `read_rate`），並新增 installed CLI 黑箱覆核驗證四指標與新 coverage 欄位。
- `contrib/local-harness/`：地端 vLLM 專用 harness（#55）——`local-vllm` profile 的 direct API 引擎（guided decoding schema v1、`enable_thinking:false`、map-reduce 原子化、retry-with-repair、任務嗅探），含小模型版 atomize skill 與部署說明；不進 wheel、不被 package 引用，僅作版控與部署來源。全套 launcher 入版控（`contrib/local-harness/launchers/`）：`cg`＋`hippo-copilot-headless-core`（copilot 鏈路 zero-tool 防禦）、`agy-headless`（契約橋接）、`local-vllm`；直連引擎改讀專用最小 env `local-vllm.env`（`BASE_URL`＋`MODEL`，key 選填），附 `.tmpl`。直連 profile 改名 `co-gem` → `local-vllm`（消除「借 copilot 殼」歷史誤導）；薄殼移除——`harness.py` shebang 直執行，launcher 即 symlink。
- parked evidence（`runtime/queue/_failed/*.json`）新增 `attempts_detail`：逐一 external agent fallback 嘗試的 `profile_id`／`exit_code`／`duration_seconds`／`stderr_tail`（既有 secret-redaction 淨化＋≤2000 字元截斷）／`stdout_bytes`／`failure_kind`（`timeout`／`nonzero_exit`／`empty_output`／`invalid_output`／`decode_error`），讓 timeout、CLI 靜默失敗、rate limit、進程被殺不再無法區分；既有欄位皆不變。

### Changed
- 版號 `0.1.1` → `0.1.2`：`VERSION`、`pyproject.toml`、`paulsha_hippo.__version__`、`paulsha_hippo.importer.__version__`、`scripts/build_release_artifact.py` 的 manifest 預設值，以及四處斷言真實版號的測試（`test_build_info` 兩處＋其嵌入式 `_build.json` fixture、`test_cli` 的 `--version` 輸出、`test_ops` 產生的 systemd unit `HIPPO_BUILD_VERSION`、`tests/installed` 乾淨安裝的 version JSON）。`build_identity()` 對「執行期版號 ⟷ wheel 內嵌 `_build.json` 版號」的 fail-closed 比對，使該 fixture 也必須同步——版號一致性不是慣例而是執行期強制。
- candidate 自凍結點 `38ee2f2` 拉出，**不含 `96513bc`（#126 lifecycle 詞彙表聯集）**：該 commit 於凍結後落地且變更 `paulsha_hippo/lib/lifecycle/schema.py`，未包含在 AR-11 soak 所測的部署 build 內，故留待 0.1.3；下游 paulshaclaw 已以 commit SHA 直接 pin `96513bc`，不依賴本次 release 取得該修復。
- `docs/release-readiness.md` 補上 2026-08-07 current-state 交接段，既有內容標記為 history（此前文中敘述已落後於 matrix 本身，稱 `wheel_sha256` 為 `null` 而實際已綁 `b942feb2…`）。記錄三件原本只存在於 session 脈絡、對發版判讀有決定性影響的事實：**發版凍結生效**（`main` 凍於 `4d2b1f2`／#121，0.1.3 才收新 `code_paths` 變更）；**matrix binding 是刻意保留的 stale**（仍綁 `f5df394`，其後已落地 14 個 commit，依 `readiness.bind_candidate()` 漂移規則該檔 13 個 `passed` 已全數成 zombie evidence，rebind 延後到 soak 完成後一次付清）；**AR-11 soak 因換版自 `2026-08-07T05:00:05Z` 歸零重算 0/3**（`1299fa1` 在 08-04→08-06 窗口的 3/3 不可轉移）。另補記完整部署的四個獨立同步點（package／live config／`~/.local/bin/local-vllm`／`hippo install hooks`，後三者皆不被 `pipx install --force` 涵蓋）與 `02:00Z` partial 熱點的觀察判準。本次僅改文件，未動 readiness matrix。
- 0.1.2 candidate（`f5df394`）release gate 全面 attest：AR-02/03/04/06/07/08/09/10/12/13 與 IC-01/02 共 13 gate 轉 `passed`，逐項證據（wheel/manifest 雜湊、乾淨 venv 身分綁定、migration 三次 hash 一致、生產 timer 輪的完整降級鏈發布、86/86 與 80/80 測試家族、三客戶端 hook ledger、隔離 staged upgrade fail-closed、迷你 root recovery 全鏈＋live 唯讀 index census 1058/1058、policy/openspec/diff 驗證、batch closeout report）記入 readiness matrix；`wheel_sha256` 綁定 `b942feb2…`。餘 AR-05（codex provider quota，2026-08-05 重置後重跑）、AR-11（soak 1/3，自然累積）、AR-14（維護者暫緩）。新增 `reports/verify/release-0.1.2-closeout.md`（17 issue batch closeout，明列 issue 63 not-planned 例外與 3 個未歸檔 openspec change）。附帶捕獲 follow-up：`hippo search` 對現行索引報 `no such column: build`；`build_release_artifact.py` version 欄與 pyproject 脫鉤。
- 0.1.2 candidate 自 `2f3dc98…` 重綁至 `f5df39496de17c8b4fb3aa88dfa698b7c547aaf4`（維護者裁定，2026-07-30）：舊綁定因 #85／#88／#90／#91／#92／#93／#94 等 merge 漂移失效，依 `readiness.bind_candidate` 漂移語意作廢舊 AR-01 證據並重跑（CI Tests success `1700 passed, 4 skipped, 158 subtests in 105.69s`；本機非巢狀 sibling worktree 實跑一致）。AR-11 evidence 改寫為 PR #91 窗口語意：前一部署 build `76edb93` 於 2026-07-30 完成 3/3 soak（03:00Z／10:00Z／11:00Z，ledger 為證）屬該 build 之 attest 不可轉移；本 candidate 於 11:24Z 部署後依換版規則開新窗口，soak 0/3 重新累積，`rerun` 改為附 build 欄的窗口判定命令。
- `hippo usage funnel` 報表同時列出含噪音與排除噪音兩組數字；排除組依唯讀 fold 的 `processing.jsonl` 最終 `state=no-findings` 排除 session，預設以排除組作為主指標，可用 `--include-noise` 切換。主指標 read-through 只計「同一 `tool:session_id` 曾被 offer 的相同 slice 且在 offer 後發生的 read」；未經 offer 的直讀另列於 attribution 統計，不混入轉換率（#18）。
- Issue #18 closeout：同步並封存 `openspec/changes/archive/2026-07-26-issue-18-consumption-funnel-closeout` 的接受版 artifacts（`.openspec.yaml` / proposal / design / `stage2-memory-usage-telemetry/spec.md`）作為證據鏈一部；`test_usage_funnel_enforces_task8_contract_dimensions_and_installed_command` 加強為直接驗證 matrix 契約文本（含命令與四項指標）與現有指標數據，不僅驗證指標存在；因 workflow 版本判定（PR-aware R-09 缺漏）令 v6 候選遭誤標 `superseded`，補建對應 changelog.d 前置文件（`issue-18-luna-closeout-followup-v7`），確保 `session citation`／`unique-slice coverage`／`offered-to-read conversion`／`applied` 四項語意的交付紀錄完整。
- policy manifest 遷移為 `.project-policy.yml`，pin `paulsha-conventions` v1.0.14，並明列記憶政策的假 secret 測試 fixture（#48）。
- 完成 `v0.1.1` readiness evidence、三輪自然排程 soak、published-wheel smoke 與 Issue #34/#39 OpenSpec archive closeout。
- `reports/verify/release-readiness-matrix.json` 的 0.1.2 candidate 再由 `c147218…` 重綁至 `2f3dc981e6c283fbe3f85ccc9fbd7cb79c8ae809`（#75／#76／#78 三個 merge 後舊綁定已漂移）。依 `readiness.bind_candidate()` 的漂移語意作廢舊 `passed` 證據，AR-01 重新實跑並取得兩個獨立環境一致的數字（CI `1646 passed, 4 skipped, 154 subtests passed in 107.61s`；非巢狀 sibling worktree `1646 passed, 4 skipped, 154 subtests passed, 0 failed in 186.01s`）。AR-05 環境註記更新為「外部 CLI 已具備、僅缺本 candidate 的 probe 輸出」；AR-11 補記修復前後對照並修正 `rerun` 判定條件（改用 `split_sessions>0` + `slices>0`，因 `health.eligible` 實為產出 slice 數而非 ingress 指標）。
- `reports/verify/release-readiness-matrix.json` 由 v0.1.1 candidate 重綁至 0.1.2 candidate（main HEAD `c147218353bdc1e06f6a2f1cbc59a3a61130ceb6`），`wheel_sha256` 待建置故設為 `null`。16 個 gate 中僅 AR-01（全套測試）以候選 commit 的 CI 與本機乾淨環境實跑 attest 為 `passed`，其餘 15 個誠實改列 `pending` 並註明待補證據與重跑指令；`docs/release-readiness.md` 新增對應 0.1.2 小節，保留 0.1.1 歷史記載。

### Fixed
- 修 issue #101：LLM 產出的數字 tag（未引號 YAML int）通過 publication 卻被 MOC index 拒絕，造成 dream 每輪誤判 `partial`（sticky diagnostic 第五例）。生產實證：cg 蒸餾 70-slice 大 session 時，模型把 issue 編號輸出成未加引號的 tag `264`，寫入 YAML frontmatter 後被解析成 int；`moc/search.py::_tags_fts_text` 與 `moc/census.py::_census_tags_invalid` 對 `tags` 做嚴格 list[str] 驗證（刻意的最後防線，避免 #16 同類單一毒 slice 炸掉整批 `build_index`），一旦命中非字串元素就整個 slice 判 `invalid_frontmatter` 並排除、記路徑 warning，`build_index()` 回傳的 warning 使 orchestrator 的 `clean = not warnings` 每輪誤判 `partial`。資料已由主線程熱修，本次只補 code 層防線。`paulsha_hippo/atomizer/slice_frontmatter.py` 新增 `normalize_tags()`：`str` 保留原樣（`strip()` 後為空／純空白丟棄）；`bool`/`int`/`float` 以 `str()` 字串化保留；`None`／`dict`／嵌套 `list`/`tuple` 等非 scalar 丟棄；整體非 `list` 視為空 `list`；正規化後保序去重。`build_from_proposal()`（LLM 產出的 proposal → frontmatter 的唯一寫入路徑）改為 `"tags": normalize_tags(list(proposal.tags))`。盤點確認 `llm_promoter.py` 僅此一個建構 `SliceProposal` → frontmatter 的呼叫點，`retitle.py` 的 `frontmatter_io.update()` 不寫 `tags` 鍵，故未接上本次的正規化函式；另附帶發現 `moc/frontmatter_io.py::_scalar()` 對 list 內純數字字串不加引號的相關風險（任何後續 `frontmatter_io.update()` 呼叫都可能讓已正規化的字串 tag 重新被 YAML 誤判回 int），留待後續 issue 評估，本次未修改。MOC index 的嚴格驗證與 fail-soft warning 未變動。
- 修 issue #102：`moc/frontmatter_io.py::_scalar()` 對數字樣／布林樣／null 樣字串不加引號，`update()`/rewrite 往返會把已加引號的字串值剝回 YAML 原生型別——issue #101 的資料熱修（tag `264`（int）改成 `"264"`（str））因此存活不到一輪 dream cycle：janitor/moc pass 每輪對上千檔 frontmatter 呼叫 `update()` 更新無關欄位（如 title）時，經 `_scalar()` 重新序列化就把引號剝除，下一輪 MOC index 的嚴格 tags 驗證（`moc/search.py::_tags_fts_text`、`moc/census.py::_census_tags_invalid`）再度判 `invalid_frontmatter`，sticky partial 復發；資料層熱修對此 bug 無效，唯 code fix 能終結。`_scalar()` 新增 `_needs_quoting_for_type_fidelity()`：判準用實測不用清單——`yaml.safe_load(candidate)` 的型別 != `str` 即需引號，一網打盡數字樣（`264`/`1.5`/`1e3`）、布林樣（`true`/`no`/`off`）、null 樣（`null`/`~`）、空字串等所有 YAML 隱式型別轉換；只套用在真正的 `str` 值上，不影響既有對非字串值（如 datetime）的既有 escaping 行為。通用保真修復：不只 tags，`dump()`/`_emit()` 路徑下所有 list/scalar 欄位的字串值都受保護（數字樣 title/alias 同理免於型別漂移），引號形式沿用既有雙引號＋跳脫慣例（#139）。
- 修 issue #89：`FIXED_MAX_AGENT_CALLS=6` 未隨 #85 的 chain 時間預算縮放，7+ chunk session 即使時間充足也必在第 7 次呼叫撞牆而 park（生產實證 2026-07-31T02:00Z：`claude-code:916106a1` tier-1 因 `max_session_chunks: 6` ineligible，落到 `cg`／`local-vllm` 皆失敗後全滅 park，並重置 AR-11 soak 窗口）。新增 `agent_profiles.py::effective_max_agent_calls(chunk_count)`（比照 `session_deadline_seconds` 造型：`min(max(FIXED_MAX_AGENT_CALLS, chunk_count+2), FIXED_MAX_AGENT_CALLS_CAP)`，新增 `FIXED_MAX_AGENT_CALLS_CAP=20`——原定 `12` 會讓任何 ≥13-chunk session 零失敗也必撞牆，剛好摧毀本次修復要解的那批大 session，故上修為 `20`），只在 router 以未經修改的預設值建構時於 `run_session` 內縮放（顯式傳入 `6` 與省略走預設無法區分、刻意仍套用縮放——因為 `atomizer/config.py` 恆顯式傳值，sentinel 方案會讓生產失效；operator 要硬限需設 `5` 以下）；明確覆寫其他值（operator 部署上限／測試模擬小型共享預算）維持字面硬上限不縮放，跨 profile 累計語意（#86）不變。tier-1 `max_session_chunks` 由 `6` 提升為 `7`（`default_profiles()` 與出貨模板 `atomizer.yaml` 同步；live 部署設定不在本次範圍）。
- dream `--require-idle` 的 `--max-load` 預設由 `1.0` 放寬為 `4.0`：20 核機器上 1.0 等於只准 5% 總負載，實測近 5 天內有新進料的時段有 29% 因此被誤判忙碌而整輪跳過，恰與服務目的相反；cgroup 的 `CPUWeight=20`／`MemoryHigh=20%` 是第二層資源保護，不需 `--max-load` 單獨扛壓。`is_idle()` 函式參數預設維持 `1.0`，只調 CLI 層預設。system busy skip JSON 補上觀測值 `load`（1 分鐘 loadavg，取小數 2 位，量不到為 `null`），修補原本看不到觸發當下 load 的診斷盲區；新增 `paulsha_hippo/lib/idle.py::read_load1()`。
- tier-1 主力蒸餾 backend（`claude` profile）的 argv 移除 `--permission-mode plan`：plan mode 是「探索 → 設計 → 寫 plan → ExitPlanMode 請示」的核可工作流，與 hippo 要求的「直接輸出單一 JSON 文件」契約直接衝突，模型收到真實 atomization prompt 會回頭請示而非執行。實測：48 fragments／100,523 bytes 的 parked session 跑 atomize 得 563 bytes、exit 0、35.1s，parser 判 `agent output must be one JSON value without surrounding noise`；以真實 prompt 組裝邏輯重現得 606 bytes 逐字散文，整段不含任何 `{` 或 `[`，因此 parser 寬容化救不回來。同一 chunk、其餘 argv 完全不變、只移除該旗標：exit 0、244s、22,778 bytes 合法 schema-1 JSON。該旗標自 `7182c83`（#34/#39）起未曾變動，而 probe 因 payload 過小恆綠故 `hippo doctor` 看不出來。防寫入能力不受影響：真正禁用工具的是 `--tools ""`，`--safe-mode`／`--disable-slash-commands`／`--strict-mcp-config` 三個防禦旗標一律保留（#77）。
- Janitor 不再把合法的 remote-form rich project ID 誤判為 `raw-remote-key`，避免已採 hashed directory key 的 atom 讓 Dream 永久降為 `partial`。
- `moc.search.search()` 有 boost 時使用 `(adjusted_score, base_score, slice_id)` 穩定鍵，無有效 boost（含舊 schema fallback）則維持 legacy base-score one-key stable ordering。
- usage ledger（`offered.jsonl`／`memory_usage.jsonl`）改為 binary per-line UTF-8 streaming；metadata/open/read、decode 與單行 parse 錯誤 fail-soft 且不改寫 ledger，壞行不再吞掉周邊合法行。offered/read 的未來、窗口外時間與 `(unknown)` tool/session/slice identity 一律排除並記固定鍵 bounded diagnostics。
- 未經 offer 的「直讀」不再被 `collect_usage_reads()` 丟棄：直讀照常更新 janitor retention 的 `last_read_at`（避免實際被讀過的 slice 誤 decay），但不計入 `read_count`，故 search usage boost 與 `hippo usage funnel` read-through 主指標語意不變。`read_without_offered` 一併移出 `DIAG_KEYS`，改以獨立 bounded 的 `STAT_KEYS`（`direct_read`）計數——直讀是正常 agent 行為，不應觸發 janitor warning 而讓 `hippo dream run` 永久停在 `partial`。
- `contrib/local-harness`（#56 review）：harness.py「no model」錯誤訊息更正為 `HIPPO_LOCAL_VLLM_MODEL`（env 遷移殘留）；`--effort` 非法值改 fail-loud（不再默默 fallback 到 low 隱藏設定錯誤）；copilot-chain launcher 以受限 KEY=VALUE parser 取代 `source`（消除 tampered env file 的任意 shell 執行風險，僅保留 `$NAME`/`${NAME}` 受控展開）。
- redaction：`openai_key` / `anthropic_key` 規則 pattern 加前置 negative lookbehind `(?<![A-Za-z0-9])`，避免 `sk-` 出現在字串內部（最常見為 wiki-link slug 的 `ta`sk-`routing`）時整行被誤判 `[REDACTED LINE: openai_key]`，靜默劣化 task-* 記憶的 recall 品質（#57）。真憑證（前接空白/引號/`=`/行首）仍照抓。
- ledger 撕裂行（嵌入 NUL 位元組的 JSONL 行）不再讓 janitor 每輪回報壞行、使 `hippo dream run` 永久停在 `partial`。新增 `hippo doctor` 的 ledger 完整性檢查與 `hippo ledger repair`（預設 dry-run，`--apply` 才寫入）：可救回的行原地救回（先備份、同目錄 temp + fsync + 原子替換、只移除 NUL、其餘位元組逐一不變、冪等），不可救回的行原樣保留並記入 `runtime/ledger/<name>.jsonl.quarantine`，janitor 的壞行計數排除已隔離行（清單不可解析時 fail-closed）。
- dream health 的 `invalid_frontmatter` 不再把生成的 MOC 索引檔當成缺欄位的 slice。改以 frontmatter `memory_layer: moc` 判別而非檔名慣例；該指標先前恆等於 MOC 檔數而無法歸零。
- `hippo doctor --probe-profiles`／`--fix-backend` 的 smoke probe 改為要求單一 JSON 回覆，驗證條件比照 atomize 既有的嚴格解析（`llm_output.parse_single_json_value`）——不再只驗「exit 0 + 非空」，修正與真實 atomize 結果反相關的誤判（守 JSON 契約但 prompt 未觸發 JSON 的 backend 誤判 FAIL；能回話但不守契約的 backend 誤判 ✓）。
- dream 執行期間、其他 agent 對同一 memory root 的併發 ledger 寫入不再被 janitor 誤判為 `future_event`、令整輪降為 `partial`。`dream/orchestrator.py` 以單一 `now` 釘住整輪並先跑 atomize（已知的 rglob 效能問題可讓單輪耗時 10+ 分鐘），janitor 隨後沿用同一個 run-start 的 `now` 判斷 usage ledger 事件是否「來自未來」；任何在 run 起點之後、janitor 實際讀檔之前寫入的 offered/read 事件（例如 prompt-time hook 每次送出提示都會寫一筆 offered）因此被誤記為時鐘偏移。實測一輪 `now=07:03:27Z`、atomize 跑 13 分鐘的 run 中，`offered.jsonl` 於 07:05–07:16 間新增 4 筆同期 session 事件，其中 2 筆落入 janitor 讀檔前即造成 `usage ledger diagnostics: {'future_event': 2}` warning，使該輪整體降為 `partial`。`janitor.scanner.run_scan` 新增 keyword-only 參數 `usage_now: str | None = None`：usage ledger（offered/read）診斷改以此為時間基準，預設為 janitor 實際執行當下的牆鐘時間（而非 run 起點的 `now`）；`now` 既有的 TTL/decay/reactivation 判定與 lifecycle 事件 ts 記錄完全不受影響，dream CLI／`hippo janitor scan` 呼叫端不需改動即得到修復。此為「良性狀態被當錯誤訊號釘死 dream」反模式的第三個實例（前兩例：#64 ledger 撕裂行、#67 `read_without_offered` 直讀）。
- `window_older`（offered/read 事件的 ts 早於 30 天分析窗口）不再被 `collect_usage_reads()` 歸類為 diagnostic。`offered.jsonl`／`memory_usage.jsonl` 是 append-only ledger，事件隨真實時間推進而老化出窗是必然結果而非缺陷；實測自 2026-07-29T09:00Z 起每輪 dream 的唯一 warning 即為 `window_older`（10→15 單調增長），使每輪皆被誤判為 `partial`。`window_older` 移出 `DIAG_KEYS`，改記入與 `direct_read`（#67）同樣 bounded 的 `STAT_KEYS`；計數本身與可觀測性不變，只是分類改變，janitor 不再據此產生 warning。此為「良性狀態被當錯誤訊號釘死 dream」反模式的第四例（前三例：#64 ledger 撕裂行、#67 `direct_read`、#71 `future_event`）。
- `ExternalAgentRouter.run_session()`（issue #86，#80 Task 3）不再是全有全無：某 profile 在第 k 個 chunk 失敗時，`0..k-1` 已通過 `_validate_response` 的輸出連同「產出它們的 profile」一併保留，下一個 eligible profile 只從第一個未驗證的 chunk 續跑，frozen prompt 序列與逐一驗證不變。實測案例：3-chunk session 中 profile A 完成 chunk 0、1 後於 chunk 2 失敗，過去 profile B 會收到 `['c0','c1','c2']` 整批重跑；claude 大 session 單 chunk 實測 190–244s，一次失敗即丟掉數百秒已完成的合法產出。新增 `router.chunk_provenance`（每個 chunk 的產出 profile_id／tier／elapsed_seconds），多於一個 profile 貢獻時 session 層 `fallback_reason` 仍為既有的 `degraded-success`；session 級 `AgentRunResult.profile_id` 維持「完成 session 的 profile」，但 slice 的 `distiller` 欄位另外攜帶 `chunk_provenance`，故混合 profile 完成的 session 不會被誤記成單一 profile 產出。`CachingAgentClient.run_session()` 同步改為每個 chunk 驗證通過即落地該 chunk 的 cache envelope（不再等整個 session 成功），envelope 歸屬實際產出該 chunk 的 profile，不同 profile 的同一 chunk 不互相污染；完整 session 的一次性 replay 仍只認單一 profile 全命中，混合 profile 的完整 replay 視為 miss（刻意最小範圍：只要求 per-chunk 落地與隔離，不含混合 replay 最佳化）。`FIXED_TIMEOUT_SECONDS`／`FALLBACK_ON`／`FIXED_MAX_AGENT_CALLS` 不變；session 預算與 agent-call 計數仍跨 profile 連續累計，不因續跑重置；全數耗盡時仍拋 `AgentRunError`、pipeline 仍 park 一次、`attempts_detail` 的 `failure_kind` 分類不變，快取落地不等於發布，parked session 不產生 slice。

- `paulsha_hippo/atomizer/slice_frontmatter.py`（#86 review BLOCKING）：`render()` 寫出 `distiller` 區塊時用的是寫死欄位白名單，這份清單漏收 `chunk_provenance`，於是混合 profile session 的逐 chunk 產出記錄在寫檔當下被靜默丟棄——持久化到磁碟的 slice `distiller.profile_id` 因此仍只讀成「完成 session 的單一 profile」，正是設計文件明文禁止的「distiller.profile_id 說謊」情境。用一段直接呼叫 `render()` 再餵回 `frontmatter_io.read()` 的往返腳本可重現：`chunk_provenance` 完全不出現在輸出文字裡。白名單補上 `chunk_provenance`（沿用既有 `attempts` 的 JSON array 序列化風格）；新增 `tests/test_distillation_provenance.py::test_chunk_provenance_round_trips_through_atom_frontmatter` 做完整 render → `frontmatter_io.read()` 往返斷言，不再只驗記憶體內的 `last_provenance` 字典。
- `paulsha_hippo/atomizer/agent_exec.py` `CachingAgentClient.run_session()`（#86 review BLOCKING）：先前只在 `self._inner.run_session()` 整個 session 成功回傳後才落地每個 chunk 的 cache envelope；一旦該次呼叫最終仍全數耗盡（`AgentRunError`），已驗證前綴一律不落地，與 changelog／design doc 宣稱的「每個 chunk 驗證通過即落地、不再等整個 session 成功」矛盾，`run_session()` 自身舊 docstring（「without persisting partial chunks」）反而更貼近實際行為。實測：2-profile、2-chunk 情境，`first` 驗證通過 chunk-0 後兩個 profile 都在 chunk-1 失敗，修復前 `tmp_path` 下 cache 檔案數為 0。`ExternalAgentRouter.run_session()` 新增 keyword-only `on_chunk_validated` callback，於每個 chunk 通過 `_validate_response` 的當下同步觸發（成功或最終耗盡皆會先觸發到已驗證的 chunk 才可能失敗）；`CachingAgentClient` 傳入此 callback 立即落地該 chunk 的 envelope，不再等待整個 session 的回傳值。耗盡語意不變：`AgentRunError` 仍原樣拋出、pipeline 仍 park、`attempts_detail` 分類不變、快取落地不等於發布，parked session 依舊不產生 slice。`run_session()` docstring 同步更正以反映實際行為。新增 `tests/test_external_agent_profiles.py::test_session_cache_lands_validated_chunk_even_when_session_later_exhausts` 驗證耗盡情境下已驗證的 chunk-0 仍落地、未驗證的 chunk-1 不落地。
- `paulsha_hippo/atomizer/llm_promoter.py` `LLMPromoter._run_session()`（#86 review BLOCKING）：session 全數耗盡時（`AgentRunError`），例外在 `promote()` 走到 `self._last_chunk_cache_keys = tuple(chunk_cache_keys)` 之前就被包成 `PromoteError` 往外拋，`_last_chunk_cache_keys` 因此永遠停留在 `__init__` 的空 tuple 預設值；`_park_session` 的呼叫端 `_handle_promote_failure`（`pipeline.py`）叫的 `promoter.clear_last_chunk_caches()` 於是變成 no-op，姊妹呼叫 `clear_cache_for_fragments()` 清的又是不同雜湊命名空間（`_bound_cache_key_for_fragments`，只用作 title-repair namespace／retry sidecar 識別），兩者從不重疊，導致 `on_chunk_validated` 已落地的 per-chunk cache envelope 在 session 進 parked 後永久殘留——違反 `_park_session` 自身文件化的「進 parked 即淘汰 LLM output cache＋retry sidecar」不變式。既有 park 相關測試全部用假的 `ScriptedAgentClient`（非 `ExternalAgentRouter`），完全沒測到這個互動。實測：2-profile、2-chunk 情境，`first` 驗證通過 chunk-0、兩個 profile 都在 chunk-1 耗盡，直接呼叫真正的 `promote()` 再依 `_handle_promote_failure` 的呼叫順序清除，修復前 cache 目錄下仍留 1 個 chunk-0 的 envelope 檔案。修法：`CachingAgentClient.run_session()` 內用一個區域 list 追蹤 `on_chunk_validated` 已落地的 key，`self._inner.run_session()` 拋例外時把這份清單寫回 `self.last_cache_keys` 再重新拋出；`LLMPromoter._run_session()` 的例外分支據此把同一份 key 補寫進 `self._last_chunk_cache_keys`，讓後續的 `clear_last_chunk_caches()` 真的清得到。耗盡語意不變：`AgentRunError` 仍原樣拋出、pipeline 仍 park 一次、`attempts_detail` 分類不變、快取落地不等於發布，parked session 依舊不產生 slice。新增 `tests/test_llm_promoter.py::LLMPromoterTests::test_park_path_clears_landed_chunk_cache_after_real_router_exhaustion`，以真實 `ExternalAgentRouter` + `CachingAgentClient`（非 scripted fake）重現並驗證修復後 cache 目錄清空。

### Security
- `agent_profiles._validate_argv` 新增 permission-mode 守門（空白與 `=` 兩種寫法皆檢查、值大小寫不敏感）：`--permission-mode plan` 因與單一 JSON 回覆契約衝突而拒絕，`--permission-mode bypassPermissions` 則是既有禁令 `--dangerously-skip-permissions` 的旗標值寫法，一併拒絕。此缺陷之所以能潛伏近整個 release cycle，正是因為 argv 層沒有任何不變量攔得住「宣告了與輸出契約矛盾的 permission mode」的 profile；operator 自訂 config 同樣受此規則保護。另新增出貨模板漂移守門，`atomizer.yaml` 的每個 profile argv 必須與 `agent_profiles.default_profiles()` 逐 token 相同——同一條命令存在兩份 repo 內副本，只修其中一份就等於照樣出貨帶病的設定。
- `agent_profiles.sanitize_stderr` 補上 redaction-先於-截斷（Codex 複驗 BLOCKING）：先前「先截斷（500 字元）才交給下游 `processing.sanitize_error_text` 做 secret redaction」的順序，會在 secret（如 GitHub PAT）跨越截斷邊界時把 token 腰斬成低於 redaction 規則最小長度的殘片，令比對失配、殘片明文落入 `runtime/queue/_failed/*.json`；現在 `sanitize_stderr` 在自身截斷之前就先套用同一份 baseline secret redaction，同時修好共用此函式的 `distiller.attempts` frontmatter 路徑同型風險。

## [0.1.1] - 2026-07-22

### Added
- #39 最終架構取代本節較早期的 backend 描述：runtime 僅接受 canonical external CLI profiles；Hippo 不再提供 `openai-compatible`／HTTP provider client，不讀取或轉送 API-key/OAuth/provider URL/credential env。舊名詞只保留在 migration 拒絕與歷史說明中。
- Issue #34/#39 release-candidate implementation：external headless profile router、canonical atom title/project/provenance、publication recovery、quarantine/health、ownership-manifest force install 與 hash-bound artifact upgrade runner。Live service/recovery/soak/publish/consumer evidence 仍待候選 wheel 綁定後執行。
- dream `--require-idle` 增加記憶體 headroom 閘，新增 `--min-avail-mem-pct`（預設 20%）並在低記憶體時輸出 `skipped: "low memory"` 與 `avail_pct`。
- `hippo dream supervise` 偵測 systemd dream timer 已接管時會讓位，避免與 timer 雙跑。
- 索引 coverage 六欄報表（`scanned / invalid_frontmatter / pool_excluded(by reason) / noise_excluded(by reason) / eligible / indexed`）：`build_index()` 回傳、隨索引寫入 `retrieval.db` 的 `coverage` 表（權威來源，與索引成對原子發布）並派生 `runtime/indexes/retrieval.coverage.json`；`dream run` 輸出新增 `index_coverage`。
- `hippo index verify`：三方對賬（獨立 filesystem census × coverage 報表 × index DB 反查），驗證強不變量 `indexed IDs == eligible IDs`；供 runtime 恢復序列驗證使用。DB 反查驗到實際提供搜尋結果的兩張表（slice_meta ↔ slices_fts slice_id multiset 一對一 + FTS integrity-check）——FTS 缺行／幽靈行／重複行而 metadata 完整時不再 false green。
- Project registry（#14）：importer ingest 後將已解析的 project mapping（slug/roots/remotes）寫入 generated 檔 `paulsha/project-hippo.yaml`——schema_version 1、deterministic 輸出（排序去重、逐 byte 可重現）、remote 正規化去 credential、worktree 歸併主 repo root（slug 與 roots 同源——linked worktree 的 discovery slug 以主 repo root 重新推導）、discovery 寫入 gate（僅 slug 由 remote 正規化派生才寫入，且驗證逐 remote 套用——僅個別通過驗證的 remote 落盤，payload 夾帶的不相干 remote 不得搭便車；dir-name/basename fallback slug 一律 skip 並記 debug log——杜絕 remoteless worktree 矛盾 mapping 汙染主 repo 歸屬、與已刪 cwd／git 逾時下垃圾 slug 掛真 remote 的自我強化污染；path 形 repo 欄位不入 remotes）、temp+atomic replace+固定名 lock、寫入端 slug 驗證與 reader 丟棄邊界對齊（全空白 slug 拒收 `ValueError`——否則落盤後 reader 解析時靜默丟棄、下一筆任意 discovery 重繪即無聲永久抹除該 entry）、schema_version 前向防護（既有檔版本高於 producer 支援時拒寫不降級，避免混版部署刪除新版欄位）、opt-in `project_registry.auto_write`（預設 off）、fail-open；讀取端（resolve_project 預設載入）union-read legacy `projects.yaml` 與新檔（非破壞過渡）；檔案契約文件 `docs/project-registry-contract.md` 由 producer contract test 逐 byte 錨定。
- `hippo requeue <session-key>|--all-parked`：parked session 回 `split` 重走 promote（ledger 記 `requeued_from`／`requeue_reason`）。
- `hippo doctor --fix-backend`：冪等遷移既有 atomizer override 的裸 backend 命令為絕對路徑（先備份 `.bak`）；隱含 live smoke probe 驗證遷移結果（spec §4.1「實際喚起 backend 一次」）。
- `hippo doctor --probe-live`（或 env `HIPPO_DOCTOR_LIVE_PROBE=1`）：對 configured backend 實際送一次 bounded smoke prompt（真實喚起、60s timeout、可能產生 API 成本）；未帶時裸 doctor 僅做解析級檢查。
- `paulsha_hippo/dream/lock.py`：global dream lock（`dream_lock_path`／`acquire_dream_lock`），PR-C doctor 引用同一路徑。
- `paulsha_hippo/ops.py`：`resolve_backend_argv` + `BackendUnavailableError`（PR-D preset registry 重用）。
- `hippo locks cleanup-legacy --memory-root <root> [--apply]`：legacy per-session lock 檔一次性清理；預設 dry-run，apply 受三層安全閘保護——(1) 路徑閘：`runtime/locks` 逐層 `O_NOFOLLOW` 驗證＋dir_fd 相對列舉／unlink，locks 為 symlink 時拒絕（`unsafe_locks_dir`），杜絕經 symlink 刪到 memory_root 外部檔案；(2) 進程閘：`/proc` 掃描回傳 `scan_ok`，掃描失敗（proc 無法列舉、非 Linux、hidepid 的 EACCES）或偵測到其他 hippo 進程即拒絕（fail-closed，不把空清單當已淨空）；(3) 名稱閘：正向辨識歷史 per-session 命名（由 idempotency key 公式反推）才歸 legacy，未知命名 `.lock` 一律歸 `unknown`、保留並拒絕 --apply。通過後逐檔 flock 探測跳過 busy。僅供恢復序列維護窗口使用（#19）
- `hippo recall`：跨 CLI consumer API——以 prompt 檢索任務相關 shortlist 並記 `offered`（含 `--tool` 歸因），供無 prompt-time hook 的平台顯式呼叫（#17）。
- `hippo usage mark-applied`：applied 顯式訊號（agent structured acknowledgement）——ledger 事件 `{"kind":"applied","session_id","slice_id","tool","ts"}`；寫入前反查 `offered.jsonl` 做參照完整性驗證（無對應 offer 即拒寫，防偽造事件污染漏斗遙測）；shortlist 尾行注入回報指引（#18）。
- `hippo usage` 報表新增 per-tool `offered / read / applied` 分列；`applied` 無訊號時顯示 `n/a`，不做內容 substring 猜測（#18）。
- codex SessionStart 改注入顯式 recall 指引（不假裝 orientation 等同 task retrieval）；跨 CLI 能力矩陣（官方文件＋本機 probe 實測）落 `docs/cross-cli-capability-matrix.md`（#17）。
- copilot prompt-time 消費全鏈接線（#17）：首輪 probe 誤用不存在的 `userPromptSubmit` key，以官方 `userPromptSubmitted` 復測 FIRED＋additionalContext 注入實測後，新增 `copilot_user_prompt_submit.py`（prompt-time shortlist）與 `copilot_post_tool_use.py`（`postToolUse(view)` read attribution，view 過濾在腳本內做、目錄 view 不記事件），install.sh 以官方事件 key 佈線；copilot session-start 還原預設提示（自動 shortlist 已接線）；矩陣 copilot 總評升 `full`，live 漏斗（offered→read→applied）兩平台實證。
- Backend preset registry（`paulsha_hippo/backends.py`，契約 7）：`claude/codex/copilot-headless` 三個實測 argv presets（custom-argv 機制包裝、機制零新增）＋`gemini-headless`（僅 rc=41 觀察、無 round-trip 實證——spec §8 不猜 argv，候選 argv 降記錄）／`antigravity-headless`（命令契約未確認）標 unavailable；`hippo init --backend` 選單由 registry 驅動（unavailable 顯示不可選）、寫入時 argv[0] 絕對路徑化（fail-closed 不落半套 config）；`hippo doctor` 新增 per-preset probe 報告（service-effective 環境）——裸 doctor 解析級（`shutil.which`，不喚起 backend），`--probe-live`／`--fix-backend`／`HIPPO_DOCTOR_LIVE_PROBE=1` 才逐 preset 實跑 `<exe> --version`（暴露 node-shebang 類 service PATH 故障），與 configured-backend probe 共用同一 opt-in 閘門；probe 目標吐非 UTF-8 位元組（跑錯 binary／crash dump／locale 錯亂）時 fail-closed 判 FAIL、不讓 `UnicodeDecodeError` 逸出崩潰整支 doctor。
- `hippo dream supervise` 保留 `--once`／`--max-load`／`--promoter` 前台單輪驗收；移除可繞過 canonical external-agent router 的 `--agent-command`（#10／#39）。
- 測試矩陣：mock 情境 ×4（散文包 JSON／截斷／non-zero／timeout）、真 external CLI 蒸餾 smoke（顯式 live gate，probe 失敗誠實 skip）、fallback/cache/provenance contract tests，以及 supervise 無 systemd E2E。
- 新增 `docs/backend-matrix.md`（preset argv 契約／probe／前置條件／實測狀態／unavailable 升級前提與 gemini rc=41 證據）；README backend 段同步（R-18）。

### Changed
- Issue #34 原子化資料保全：importer 分離 title/full outcomes 並以 capture+semantic hash 去重；Gemma 以 32K 為最低支援地端 context，並維持固定 12K input、2K output、48 KiB argv 與 zero-tool bounded chunks；只有明確 `no_findings` 可零 slice 結案，`promoted` 必須至少一個 accepted slice。
- 新增 hash-pinned `hippo recovery plan|apply|resume|rollback`、staged publication journal 與可驗證 wheel clean-install CI gate；recovery 預設每批 5 sessions，不自動重播既有 promoted sessions 或改寫舊 JSONL。
- Canonical LLM response 改為整份 fail-closed、known source project 固定歸屬，parked evidence 不再保存模型 stdout 原文；晚到且有 timestamp 證據的舊 capture 不覆蓋較新的 canonical inbox。
- wheel 建置移除受版控的 stale `build/lib` mirror 並改用隔離 forced build base；installed hooks 直接使用目前 wheel/pipx interpreter，clean-install CI 會實跑 hooks 與 doctor，避免 CLI/module 混版。
- Recovery plan 會把 verified transcript 凍結到 transaction root，重抽與 apply/resume 只驗 snapshot hash；外部 live transcript 後續追加不再讓已規劃 manifest drift，legacy capture ID 仍以原始 archive bytes 衍生。
- Installed hooks 會顯式傳遞目前 wheel/pipx interpreter，SessionEnd 與 wakeup background importer 在沒有 legacy nested hook venv 時仍可自動 ingest queue。
- Recovery transaction root 改由 code/config/registry/source pins 與 batch size 共同定址，避免相同 source census 的新 candidate 覆寫或誤用既有 manifest/snapshots/journal。
- dream systemd timer 排程改為 `OnCalendar=hourly`，並保留 `Persistent=true`。
- dream systemd service 新增 `CPUWeight=20`、`MemoryHigh=20%`、`MemoryMax=30%`、`TasksMax=256` 的可攜 cgroup 資源上限，且不設 `CPUQuota`。
- importer per-session lock 改為固定 64 個 hash-sharded locks（`lock_shard_{h:02x}.lock`，`h = crc32(safe_key(key)) % 64`）：`runtime/locks/` 檔案數收斂為常數上界，碰撞只降低並行度、不影響互斥正確性（#19）
- `hippo doctor` 新增 runtime 健康報告：global dream lock（`runtime/locks/dream.lock`）持鎖狀態＋dream/supervise 進程清單（PID/start time/cmdline/cwd），標記非 canonical 實例（interpreter-mismatch／cwd-missing／cwd-temp-worktree）；只報告，不自動 kill（#19）

### Fixed
- Importer 會引用 YAML 中以冒號結尾或接 flow delimiter 的 scalar，避免 fallback session title 讓 inbox frontmatter 無法解析並在每輪 Dream 重複隔離。
- Atomizer 以合法的 non-`_unknown` source project 作為歸屬 authority，即使 generated registry 尚未列出該 project 也不再降級成 `_unknown`；LLM proposal 必須與其宣告的 source fragments 有可驗證文字錨點，atomization skill 與 canonical response contract 已同步，output-contract／agent-instruction 汙染會使整份 response fail-closed，不再發布成知識 atom。
- Atomizer distillation provenance 未顯式傳入 build 時，改讀取與 CLI／Dream 相同的 embedded/env build identity，不再於已安裝 wheel 的 promoted atom 與 processing ledger 留下 `build_commit: unknown`。
- Recovery planning 可用 `--source-manifest` 沿用既有 manifest 的精確 frozen source set，再以目前 candidate 重建 pins/planned artifacts；避免 live archive 持續新增或更新中的 session 擴張既定 recovery scope 並永久觸發 target drift，authority manifest 變動則 fail closed。
- Dream 的 run-level publication reconciliation 改只要求本輪 produced 且 retrieval-eligible 的 atoms 進入 metadata/FTS；`review` 等刻意 pool-excluded 產物另以 `produced_excluded` 計數，不再誤報遺失並把健康輪次降成 `partial`，獨立 index reconciliation 失敗仍會 fail-visible。
- `install service` 生成的 systemd unit：`ExecStart` 綁定當前 interpreter（`sys.executable`），修正 pipx / venv 隔離安裝下寫死 `/usr/bin/env python3`（全域 python）import 不到 `paulsha_hippo`、導致 dream service 一觸發即 `exit 1`（ModuleNotFoundError）的問題。
- `slugify()`/`target_name()` 檔名以 UTF-8 byte 上限（NAME_MAX 255）截斷且落在 code-point 邊界，`--<slice_id>.md` 尾段永不截斷——超長 LLM title 不再於 MOC reconcile rename 觸發 `ENAMETOOLONG` 中止整輪、導致 reindex 從未執行（#16 根因）。
- MOC naming/linker 對單一壞 slice fail-soft：記 warning 跳過該 slice，不中止整輪 MOC pass。
- `build_index()` 改 temp DB + atomic replace，廢除「先 unlink 現有 DB」：建索引中途失敗時舊索引完整保留。
- `build_index()` 並發安全：全程持 `runtime/locks/index-rebuild.lock`（阻塞式 flock）序列化所有 index writer（dream／rekey／retitle 任意呼叫路徑），temp DB 與 coverage 落盤改用 per-invocation 唯一暫存路徑——交錯的並發重建不再可能把對方未完成的索引發布成正式版。
- `build_index()` 發布視窗收口：coverage 併入同一顆 temp DB（`coverage` 表），與索引由**單次** `os.replace` 原子發布——coverage 寫入失敗（如 ENOSPC）或程序在兩步間終止，不再留下「新 DB＋舊/缺 coverage」的半發布狀態，失敗時舊索引與舊 coverage 完整保留；`retrieval.coverage.json` 改為發布成功後的派生輸出（衍生失敗僅記 warning，不推翻已發布索引），`hippo index verify` 改以 DB 內 coverage 為權威來源（無 coverage 表的舊版 DB 退回讀派生 JSON）。
- `build_index()` 對磁碟上重複 `slice_id`（naming dedup fail-soft 跳過後的殘留態）fail-soft：掃描迴圈先到先贏去重，後到者歸 `pool_excluded[duplicate-slice-id-on-disk]` 並記 warning——不再讓 `slice_meta` PK 的 `IntegrityError` 炸掉整批重建、連健康無關 slices 都退回舊索引；census 對賬鏡像同一規則（分佈對齊），`duplicate slice_id on disk` 仍由 `hippo index verify` 顯性回報。
- census 三方對賬的 fate/eligible 身份改以自身 line-based 獨立解析（`CensusEntry.slice_id/memory_layer`）為基準，並逐檔與 `fio.read` 交叉比對、任何 identity divergence 記入 problems——與 build_index 共用的 parser 誤判磁碟 ID（合法 YAML tag/anchor 如 `!!str sl-x`、或 parser bug）時，eligible 端與 DB 端不再拿到同一個錯 ID 而 false green（spec §3.2 防同源自證）。
- `build_index()` row 正規化嚴格驗證 `tags` 型別（必須為 list[str]；缺欄/null 視為空）＋逐檔分類全程包 per-slice 例外邊界：合法 YAML 的 `tags: [1]` 之類錯型歸 `invalid_frontmatter` 記路徑 warning、非預期分類例外亦只犧牲該檔——不再讓單一毒 slice 的 `TypeError` 炸掉整批重建、健康 slices 不發布或持續供應 stale index；census 雙寫同一 tags 型別規則（分佈對齊）。
- Project registry（#14）YAML quoting：`render_registry` 原樣插值動態值（slug／roots／remotes／aliases），含 `#`、`: `、`[]` 等合法字元的值（如 `/tmp/team #1/widget`）會被標準 YAML parser 誤讀（截斷成註解、巢狀 mapping、flow list）——獨立 consumer（cortex）靜默掉專案或拿錯路徑。修正：動態值一律輸出 double-quoted scalar（僅 escape `\` 與 `"`；stdlib-only），`parse_registry` 同步支援 quoted 形（unquote＋unescape、quote-aware inline list）並容忍 legacy plain 形；fixture／契約文件同步（表層格式調整、標準 YAML 語義不變，依契約 §7 不 bump schema_version）；新增 PyYAML oracle contract tests（僅測試側依賴）錨定特殊字元讀回原值。
- 原子化失敗鏈（#15）：promote 失敗三分類（`backend_unavailable`／`transient`／`invalid_output`），session 進 `parked` 顯性終態（記 category／attempts／cache_key／bounded error）；重試超限即淘汰毒快取與 retry sidecar（保留 split fragments），失敗證據落 `runtime/queue/_failed/`；反轉「毒快取保留」既有測試為「超限即淘汰」。
- atomize 初始化失敗邊界（#15 review＋Codex 複驗）：atomizer config 載入／promoter 建構抽為 dream 與直呼 `hippo atomize` 共用邊界（`prepare_pipeline_inputs`／`park_init_failure`）——初始化失敗分類 `backend_unavailable`、eligible split sessions 立即 park（含證據）；dream 路徑由 dream ledger 記 error record，直呼 `hippo atomize` 以結構化 JSON 錯誤收斂（exit 1），不再 traceback 逃逸、session 卡在 split 且 `_failed/` 無證據（spec「config 無效立即 parked」不分入口）；janitor config 失敗同樣入 pass 隔離邊界。park 時從磁碟殘留反推並清除該 session「所有」LLM cache／retry sidecar 變體，證據記真實 cache_key／attempts（spec §3.1「進 parked 即淘汰」對每條進入路徑無條件成立）——requeue 後不再繼承過期 retry 計數而提前重新 park。
- doctor external-agent probe：service-effective PATH 下對 enabled Dream profiles 以 stdin 送 bounded smoke prompt；timeout、non-zero、空輸出、exec/decode 故障一律 fail-closed。裸 doctor 僅解析，`--probe-profiles` 才實際喚起全部 enabled profiles。
- doctor/runtime child env 使用同一固定 non-secret allowlist，不繼承 shell 或 systemd manager credential；API-key/OAuth 登入生命週期完全留給外部 CLI/launcher。無 systemd user bus 時只標示近似 PATH，不冒充 service-effective 證據。
- requeue fragment gate 強化（#15 Codex 複驗 B2）：`hippo requeue` 提交 split「之前」的 fragment 閘不再只 glob 檔名＋讀 1 char——該淺檢會誤放行壞檔／截斷／frontmatter 屬於別 session 的 fragment，使 parked session 送回 split 後永久卡非終態（pipeline `_read_fragment` 讀不出、每輪只警告維持 split），或把別 session 的內容錯 promote；閘改沿用 pipeline 同一套 `_read_fragment()`（杜絕平行解析同源漂移）解析 frontmatter、要求必要欄位（project／source_session）且 source_agent／source_session 與目標 session 相符，至少一個有效 fragment 才放行，否則維持 parked、計入 skipped（reason 由 `no-fragments` 改為 `no-valid-fragments`）、CLI 回非零 exit 並於 stderr 說明。gate 攔截的例外集另補 `TypeError`——frontmatter 欄位型別壞掉（如 `fragment_index` 為 null／非純量令 `_read_fragment` 的 `int(...)` 拋 TypeError、非數字字串拋 ValueError）與「讀不了」一視同仁不計、落入同一 `no-valid-fragments` skip 路徑；先前只攔 `(OSError, UnicodeError, ValueError)`，TypeError 會逃出整個 `requeue()`／CLI handler 使 `hippo requeue` 對整批目標未捕捉 crash（`--all-parked` 下排序在前的壞檔會連坐拖垮其他本可正常 requeue 的健康 session）。
- requeue parked→split 原子轉移（#15 Codex 複驗 blocking）：`hippo requeue` 不再以「進入時的 fold 快照」驗證後就直接 `append_state`——該 read-check-write 有 race：快照後另一 writer 若已 promote/park，較晚 ts 的 stale append 仍會在 fold 中勝出、把已 promote 的 session 錯誤復活成 split；而 fold 依事件 ts（非追加順序）定最新狀態，帶較舊 `--now` 的呼叫會 append 一筆不會勝出的 split、回報成功（requeued）但實際仍 parked（false-success）。新增 `processing.transition_state_atomic`：整段 read-check-write 持同一把 `LOCK_EX`，一律以「持鎖重讀後 fold」為準——目前狀態須 ∈ expected（否則拒絕、reason 回目前狀態）、`now` 不得早於該 session 最新事件 ts（否則拒絕 `stale-timestamp`），通過才 append 並「再次重讀 fold」確認勝出狀態確為 split 才回報成功；任何拒絕分支都不寫入、計入 skipped。補併發 writer（快照後 promote）與較舊 `--now` 的回歸測試。
- `hippo init` 先驗證 external CLI preset 與 canonical profiles，再以暫存檔＋`os.replace` 原子提交；失敗不建立或改寫 canonical config，legacy override 僅作 migration/retirement 輸入，不再是 runtime source。
- `hippo init` 交易併發／rollback 硬化（#15 Codex high）：落地交易的「存在性檢查→stage→commit→rollback」全程改由同一把 `fcntl.flock`（固定鎖檔 `<hippo_config_root>/.init.lock`）保護，並行 init 互斥——杜絕兩者各自 TOCTOU 通過存在性檢查後互相覆寫。rollback 不再盲刪已 commit 路徑，改為每個 commit 落地當下記 `(st_dev, st_ino)` 指紋、rollback 重 `stat` 指紋相符才 `unlink`——第二次 commit（override）失敗時，若並行 writer 已在本交易 commit 後把同路徑替換成自己的有效 config，指紋不符即不刪，避免誤刪對方有效設定、留下 config/override 不一致（只還原本交易新建且未被替換者，而非盲刪）。補「並行 init（兩進程 fork）＋第二次 commit 失敗」與 inode 佐證「不誤刪並行交易有效 config」的回歸測試。
- dream lock errno 分辨（#15 review）：`acquire_dream_lock` 只把 contention（`BlockingIOError`／`EAGAIN`／`EACCES`）視為「another process」，`ENOLCK`／`EIO` 等其餘 OSError 上拋讓 dream 非零收場，鎖層故障不再偽裝成功吞掉 backlog。
- dream singleton（#19）：`dream run` 入口以 `<memory_root>/runtime/locks/dream.lock` 全域 nonblocking flock 整輪持有，取不到鎖記 log 後 skip（exit 0），杜絕並發競寫。
- dream orchestrator 錯誤可見性（#19）：pass 失敗保存 bounded 錯誤訊息（≤500 字元、去敏）與 errno，不再只存 exception 類別名。
- backend 絕對路徑（#10 最小修復）：`hippo init` 產生 atomizer override 時 argv[0] 經 `resolve_backend_argv` 絕對路徑化（systemd 環境無 NVM PATH 也找得到）；`hippo doctor` 以 service-effective PATH probe 蒸餾 backend。

### Security
- parked／dream ledger 去敏升級（#15 review）：`sanitize_error_text`、`_failed` 證據（`error`／`last_output_excerpt`）與 dream record warnings 落盤前套用 policy 既有 secret redaction（GitHub PAT／Bearer／OpenAI・Anthropic／AWS key／JWT 等），且 redaction 先於截斷；redaction 機制失效時 fail-closed 以 placeholder 取代——credential 不落任何持久化副本。
- 持久化 scrub 不可被 override 弱化（#15 Codex 複驗）：`redact_secret_text` 改以 `load_policy(override_path=None)` 載入 immutable baseline 規則——使用者 `policy.override.yaml` 的 `disable_rules`／`disable_rules_for_session` 只影響蒸餾管線，不再能停用持久化出口的強制去敏（先前 `disable_rules: [github_pat]` 會讓 PAT 原文落 `_failed/*.json`／processing.jsonl／dream.jsonl）；補 sanitize＋三持久化出口的全域停用情境回歸測試。
- 文件漂移：`hippo usage` 實際同時讀 `offered.jsonl` 與 `memory_usage.jsonl`，openspec telemetry spec 誤稱「僅讀 memory_usage.jsonl」——以實作為準修正（含 `psc memory`→`hippo`、`paulshaclaw/memory/usage.py`→`paulsha_hippo/usage.py` 命名殘留）（#18）。
- `hippo recall --tool` 路徑逃逸（#17）：tool 未經驗證即嵌入 offered map 檔名（僅 session_id 有 sanitize），`--tool ../../outside` 會組出 `runtime/wakeup/../../…` 落點，後續原子 replace 可在程序權限內於 memory root 之外建立／覆寫檔案。修正：tool 一律驗證為 path-safe token（`[A-Za-z0-9][A-Za-z0-9._-]*`；拒路徑分隔符、`:`、`..` 與前導 `.`）——recall 於 argparse 層 exit 2 拒絕、shortlist pipeline 對非法 tool fail-closed（不注入、不記 offered）、`_offered_map_path` 加第二層防護（resolve 後 parent 必須仍為 `runtime/wakeup`）；補 traversal 迴歸測試（構點／pipeline／CLI 三層）。
- per-session offered map 並發安全（#17）：`_record_offered` 原以無鎖 read-modify-write 更新 map、且所有 writer 共用同一固定 `.tmp` 路徑——Copilot / Claude prompt hook 與顯式 recall 對同一 (tool, session_id) 重疊執行時更新互相覆蓋（丟 slice）、或 replace 因對方已移走 tmp 而失敗，post-tool hook 依此 map 判斷 offered，真實讀取被誤記 `offered:false` 污染漏斗歸因（offered ledger 為 append-only 不受影響）。修正：全程持 per-session flock（鎖檔固定命名、與 map 同目錄，持鎖進程死亡由 kernel 自動釋放）序列化「讀取→合併→原子替換」，暫存檔改 per-writer 唯一（pid＋隨機後綴）、replace 仍原子，stdlib-only；補兩個並發回歸測試（雙 writer 同 session 同步起跑：兩組 slices 全保留、無 `.tmp` 殘留）。
- recall 完整管線併發安全（#17）：上一輪只把 `_record_offered` 內 map 的 read-modify-write 併入 per-session flock，但 `build_shortlist_and_record` 的 `seen` 讀取與 hits 去重篩選仍在任何鎖之外——兩個進程對同一 (tool, session_id) 併發跑完整管線時各自讀到空 seen、都回傳非空 shortlist、都向 `offered.jsonl` 追加同一 slice（重複曝光＋offered_count 膨脹）。修正：把「重讀 seen → claim hits → redact → ledger append → map commit」整段併入同一把 per-session flock（只讀的 search 留在鎖外），維持 stdlib-only／writer-unique tmp／原子 replace；`_record_offered` 拆為 `_session_lock`／`_append_offered_ledger`／`_commit_offered_map` 供管線與直接呼叫端共用同一把鎖。補完整管線併發回歸測試（雙進程 Barrier 同步跑 `build_shortlist_and_record`、相同 prompt／重疊 hits → 恰一次非空回傳、`offered.jsonl` 對該 slice 僅一筆、後續 read 判定 `offered:true`）。
- recall shortlist 送達 vs. offered 記帳的全有或全無（#17）：`build_shortlist_and_record` 原在 `_publish_offered`（offered ledger fsync＝不可逆 commit point）之後才算 applied-hint（`_applied_hint` → `hippo_invocation` → `Path.exists()` stat `hooks/.venv/bin/python`）；該 stat 遇 `PermissionError`(EACCES)／NFS `ESTALE`/`EIO` 等（皆不在 `Path.exists()` 內部吞掉的 errno `{ENOENT,ENOTDIR,EBADF,ELOOP}` 之列）會原樣拋，被函式最外層 `except` 吞成 `''`——agent／`hippo recall` 收到空 shortlist，但該 slice 已記入 `offered.jsonl`／per-session map，`_load_offered_ids` 之後永久去重、slice 再也不進 shortlist（違反新管線「既不永久遺漏也不重複送達」不變量）。修正：hint 計算前移到 commit point 之前（`_applied_hint` 只需 root/tool/session_id、不依賴 publish 回傳）——失敗時尚未 publish、乾淨 fail-closed 可重試（slice 未被判 seen）；commit point 之後僅剩兩個既有 str 串接（不會拋）。補兩個迴歸測試（hint 失敗時 offered ledger／map 皆未落檔、無 `.tmp` 殘留；還原後同 session/tool/prompt 重試照常送達、恰一筆 offered）。
- 跨 CLI 能力矩陣誠實下修（#17，docs）：codex 的「顯式 recall」與「總評」原標 `supported`／`recall-capable`，但兩者都建立在矩陣自身標為 `inconclusive` 的 session-start 指引送達之上（headless probe 因 permission denied 未證實 fire），且無已實測替代送達管道證據——下修為 `inconclusive`（`hippo recall` CLI 可執行 ≠ 端到端 recall 能力成立），附升級條件（真實 codex host 證明 `SessionStart` FIRED 且 additionalContext 實際進入模型）。
- offered 發布原子性與 crash-consistency（#17）：`build_shortlist_and_record` 與 `_record_offered` 對 per-session map（tmp＋原子 replace 可回復）與**跨 session 共用**的 append-only offered ledger 雙寫，兩種排序都會單邊發布——(1) 先 append ledger 才 commit map：map commit 失敗時外層 fail-closed 回 ''（agent 收不到 shortlist）但 ledger 已記該 offered 事件，膨脹 offered/never-read 並讓 `hippo usage mark-applied` 參照驗證接受從未送達的 slice；(2) 反過來先 commit map 才 append ledger：程序在兩步間被 SIGKILL／hook timeout 強制終止或主機中斷時（不可捕捉，rollback 不觸發），map 已標記 slice 為 seen 但 ledger 無事件 → 重啟後該 slice 永久被去重、不再送達（違反全有或全無；前輪只修可捕捉例外路徑）。修正採「offered ledger 為單一真值＋commit point、per-session map 為 ledger 的可重建 cache」統一於 `_publish_offered`：先 append ledger 並 `fsync` 落盤（durable commit point，失敗即 raise、map 完全未動、相同輸入可乾淨重試），後更新 map cache（失敗降為 best-effort、記 warning 不 fail-closed，避免重現 offered-but-undelivered 膨脹）——硬中止只落在「ledger 有、map 無」安全側。新增 `_reconcile_offered_map`（claim 去重前於同一把 per-session flock 內以 ledger 補齊 map 缺漏 slice、幂等）與 ledger-authoritative `_load_offered_ids`（map sl_id ∪ ledger sl_id），使去重判定與 post-tool 讀取端皆回到 ledger 可重建的真值——既不永久遺漏、也不重複送達；移除不再需要的 map snapshot/rollback 機制。補硬中止回歸測試（fork 子程序於 ledger `fsync` 落盤後、map 更新前 `os._exit` 模擬 SIGKILL → ledger 有事件、map 尚缺該 slice、`_load_offered_ids` 仍判 offered、reconcile 重建 map、下一輪管線去重不重複 append）與 ledger-only 狀態 reconcile 幂等測試，並將雙寫失敗測試改對齊 ledger-first 語意（ledger 失敗不發布任何產物／map cache 失敗仍保 ledger 真值），stdlib-only；另將 `_reconcile_offered_map` 的 map 補寫同降為 best-effort（補寫失敗僅 log_warn、不 raise，比照 `_publish_offered`）——ledger 為單一真值、`_load_offered_ids` 已無條件聯集 ledger sl_id，去重正確性不依賴這次快取健化，故 reconcile 期間持續性的儲存層故障（磁碟滿／權限）不再使整輪 claim/redact/publish fail-closed 而吞掉全新、從未 offer 過的命中 slice；補該情境回歸測試（ledger 有 offered、map 未反映＋持續性 map 補寫失敗下，全新命中 slice 仍正常送達 shortlist）。
- 跨 CLI 能力矩陣補明交付邊界（#17，docs，回應 Codex review [high]）：明確切分 codex recall 路徑的 fixture 級驗收（`hippo recall --tool codex` → shortlist＋`offered.jsonl` tool 歸因，由 `tests/test_recall_cli.py` deterministic 錨定、CI 常駐）已達成、與 codex live SessionStart orientation 送達仍未證實（headless permission denied）；本分支不宣稱 codex 端到端送達完成、不以 codex 端到端為由帶 `Closes #17`，交付面僅含已測的 tool-agnostic `hippo recall` consumer API，並附不變的升級條件（真實 codex host 證明 `SessionStart` FIRED 且 additionalContext 進入模型）。
- offered map 檔名編碼單射化（#17）：per-session offered map 舊以 `{tool}__{sanitize_id(session_id)}.offered.json` 命名，非單射——`_TOOL_TOKEN_RE` 允許 tool 含 `_`、`sanitize_id` 又把 `/`／`\`／`:` 全折成 `__`，故 `(tool="a", session="b__c")` 與 `(tool="a__b", session="c")` 撞同一檔，`session` 為 `a/b`／`a:b`／`a\b`／`a__b` 者亦互撞。`hippo recall --tool/--session-id` 為本 PR 新增的外部入口，巧合或惡意的 (tool, session) 可命中他人 session/tool 的 offered map → 跨 session/tool offered 汙染（連帶污染 post-tool read-attribution 與 `mark-applied` 參照驗證）。修正：收斂為共用單一構點 `_wakeup_common.offered_map_path`，tool 與 session_id 各自 percent-encode（安全直通集 `[A-Za-z0-9.-]`、刻意排除 `_`）後以 `__` 銜接——編碼後兩欄位皆不含 `_`，`__` 遂為無歧義分隔符，(tool, session_id)→檔名單射；shortlist writer（`_offered_map_path`）與 claude／copilot 兩個 post-tool reader 過去各自獨立構檔名，一併改用此單一構點，杜絕 writer 寫 `%XX`／reader 找舊 `__` 的靜默錯配。無特殊字元的常見 (tool, session)（tool 無 `_`、session 為 UUID）檔名與舊制逐 byte 相容、既有 cache 不孤兒化，僅曾撞名/含特殊字元者改名並由 offered ledger（單一真值）reconcile 重建。補撞名／sanitize-family／相容性／單一構點單元迴歸，與 special-char session 端到端 read-attribution 迴歸（writer↔reader 檔名一致 → offered=True）。

## [0.1.0] - 2026-07-07

### Added
- #125 Phase 1 code 遷入：paulshaclaw `memory/**`（31k LOC、872 tests 綠）平移為 `paulsha_hippo/**`；`lifecycle` → `lib/lifecycle`、`idle` → `lib/idle`；hippo CLI 樹去 `memory` 前綴（`hippo atomize|dream|janitor|replay|bundle|search|wakeup|syncback|knowledge`）；`paths.py` 單一權威 resolver（`HIPPO_*` > `PSC_*` deprecated 警告 > config.yaml > `~/.agents/memory`）；stage2 12 份 capability specs、integration check、gemma4 wrapper（scripts/ + examples/）隨遷
- 隨遷主 repo `tests/` 下漏網的 memory 測試：policy 三件（boundary/redaction/lint/cli，54 tests）與 #218 hooks 截取自足回歸 2 件
- quickstart 面：`hippo init`（backend preset 寫入 atomizer override）、`hippo doctor`（雙 root FAIL 健檢）、`hippo install hooks|service`（systemd 偵測＋`dream supervise` fallback）、`hippo dream supervise`（前景常駐）；蒸餾三檔位——`claude-headless`（零 key）、`openai-compatible`（stdlib http-runner）、`custom-argv`（既有 agent_exec）
- repo 骨架：conventions 引擎 1.0.12（pin 5829015）+ `tier: shareable`（R-21 deident gate day-1）、package 0.1.0 與 `hippo --version` 入口、版號一致性測試、`paulsha_hippo.lib` import 隔離護欄、骨架期 README
- `paulsha_hippo.lib.session_readers`：`read_codex_rollout`/`read_copilot_history` 升格 lib API（hippo importer + paulshaclaw bro hook 兩使用者；adapters.base 保留 re-export）

### Fixed
- Installed hooks 現在以有效的 `HIPPO_HOOK_PYTHON` 為 importer／recall authority；legacy nested hook venv 只在未設定候選 interpreter 時 fallback，避免新 hooks 啟動舊套件造成 split-surface。
- Copilot CLI sessionEnd importer 現在會對 `events.jsonl` 尚未 flush 的實機時序做短且 bounded 的重讀，避免 prompt-mode 真 session 被過早判成 `empty-skip`。
- #7 遞迴自捕捉：agent_exec 對蒸餾子程序注入 `HIPPO_SELF_SESSION=1`，5 個 capture hook（session_end×3／precompact×2）讀到即早退（layer 1）；importer 對 prompt 內容即 atomize skill 調用文本者 `self-skip`（layer 2）
- #8 空 session 汙染：importer 對無 prompt/無 touched files/summary 空或佔位/turn≤1 的 session `empty-skip`，不寫 inbox、不入蒸餾佇列
- wheel/pipx 情境 `hippo install hooks`：repo_root 無 pyproject 時 importer venv 改複製已解包套件（原 pip install -e 必失敗）；sample yaml 隨包（config-samples/）
- wheel 安裝缺非 .py 資產（hooks install.sh／dream systemd 範本／atomizer.yaml／skills）——補 package-data 宣告；fresh-install E2E 驗證抓到
