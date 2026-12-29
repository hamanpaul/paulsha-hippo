# 跨電腦共用筆記 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 每台電腦把可推薦的筆記單向複製到共用資料夾，其他電腦提問、搜尋、`hippo show` 時用得到。

**Architecture:** 新模組 `paulsha_hippo/shared_knowledge.py` 負責設定判定、複製、混合索引與找檔案。`search()` 加一個預設關閉的 `shared` 參數，只有推薦清單與指定專案的 `hippo search` 會打開；其他呼叫端不變。

**Tech Stack:** Python 3 標準函式庫、SQLite FTS5、PyYAML、pytest。

**Spec:** `docs/superpowers/specs/2026-12-29-shared-knowledge-design.md`

## Global Constraints

- 設定鍵 `shared_knowledge`（`config.yaml` 頂層），預設不設定；不設定時行為與現在相同。
- 只寫 `<shared_knowledge>/<本機主機名>/`，只讀其他子資料夾。
- 檔名固定 `<slice_id>.md`，只處理符合 `sl-[0-9a-f]{16}` 的 id。現有 `is_valid_slice_id` 會接受 `README`，不可用來決定刪哪些檔。
- 設定只對「設定檔指定或預設」的 `memory_root` 生效，不看 `HIPPO_MEMORY_ROOT`。
- `moc` 階段只要有警告，該輪 dream 就是 `partial`。本機自己的問題（設定無效、資料夾不存在、複製或建索引失敗）才發警告；別台檔案的問題只計數。
- 混合索引有任何問題都退回本機索引，不可讓推薦消失。
- task-memory、`hippo index verify`、離線評測、`bounded_delivery` 只用本機索引。
- 文件與測試不得出現真實主機名、私人路徑或公司名稱；憑證字串以相加組成。

## Review Focus

- 以環境變數指向記憶複本跑 dream：不得動到正式的共用資料夾（Task 1）。
- 自己的子資料夾裡有使用者放的 `README.md`：清理時不得刪除（Task 2）。
- 同步到一半的空檔、衝突副本、兩台 id 相同：略過該檔，其他筆記照常可用（Task 3）。
- 混合索引損壞或比本機索引舊：推薦與未設定時相同（Task 3）。
- 共用筆記建索引後才被撤下：略過後仍補滿推薦筆數（Task 3）。

## File Structure

| 檔案 | 責任 |
|---|---|
| `paulsha_hippo/shared_knowledge.py`（新增） | 設定判定、複製出去、混合索引、找共用檔案 |
| `paulsha_hippo/runtime_flags.py`、`paths.py` | 讀設定值；提供不看環境變數的 `memory_root` |
| `paulsha_hippo/moc/search.py` | 抽出建表與讀檔的共用函式；`search(shared=)` |
| `paulsha_hippo/moc/runner.py` | 本機索引建好後呼叫 `sync` |
| `hooks/_shortlist_common.py`、`moc/cli.py`、`show.py`、`usage_read.py`、`decision_model.py`、`task_memory_provider.py`、`wakeup/builder.py` | 各自的讀取端 |
| `tests/test_shared_knowledge.py`（新增） | 本功能全部測試 |

---

### Task 1: 設定判定

**Files:** Create `paulsha_hippo/shared_knowledge.py`；Modify `paulsha_hippo/runtime_flags.py`、`paulsha_hippo/paths.py`；Test `tests/test_shared_knowledge.py`

**Interfaces — Produces:**
- `runtime_flags.HygieneFlags.shared_knowledge: str = ""`
- `paths.configured_memory_root() -> Path`：設定檔的值，否則 `agents_path("memory")`；`paths.memory_root()` 改為「環境變數，否則這個」。
- `shared_knowledge.locate(memory_root: Path) -> tuple[Path | None, str]`：（解析後的共用資料夾, 警告）。沒設定或 `memory_root` 不是設定的那個 → `(None, "")`；資料夾不存在、主機名不能當資料夾名、互相包含 → `(None, 原因)`。
- `shared_knowledge.shared_root(memory_root: Path) -> Path | None`
- `shared_knowledge.host_name() -> str`：`socket.gethostname()`，測試以 monkeypatch 取代。

- [ ] **Step 1:** 寫失敗測試。fixture `env` 建立 `tmp/memory`、`tmp/vault/shared`，把 `memory_root:` 與 `shared_knowledge:` 附加到測試設定檔，`host_name` 設為 `host-a`：
  - `test_disabled_by_default`：沒有設定鍵 → `(None, "")`
  - `test_enabled_through_symlinked_memory_root`：以指向 `tmp/memory` 的 symlink 呼叫 → 仍回傳資料夾
  - `test_other_memory_root_is_ignored`：`HIPPO_MEMORY_ROOT` 指向複本並以複本呼叫 → `(None, "")`
  - `test_missing_folder_warns`
  - `test_overlap_is_refused`：參數化「共用在 memory 內、memory 在共用內、共用在 `knowledge` 的 symlink 目標內、自己的子資料夾是指向 `knowledge` 的 symlink」→ `None` 且有警告
  - `test_atomizer_config_accepts_the_key`：`atomizer.config.load_config` 可載入含此鍵的設定檔
- [ ] **Step 2:** `pytest tests/test_shared_knowledge.py -q` → 因模組不存在而失敗
- [ ] **Step 3:** 實作上列介面
- [ ] **Step 4:** 同一指令通過，加跑 `tests/test_runtime_flags.py tests/test_paths*.py`
- [ ] **Step 5:** Commit `feat(shared): 新增共用資料夾設定與安全判定`

### Task 2: 複製出去

**Files:** Modify `paulsha_hippo/shared_knowledge.py`；Test 同上

**Interfaces — Consumes:** Task 1。**Produces:** `export_notes(memory_root: Path, root: Path) -> dict[str, int]`，鍵為 `exported`（目前應有的檔數）、`written`、`removed`。來源是 `retrieval.db` 中 `active = 1` 的列。

- [ ] **Step 1:** 寫失敗測試（以真正的 `run_moc`／`build_index` 建索引）：
  - `test_export_copies_only_recommendable_notes`：可推薦的內容逐位元組相同、檔名為 `<slice_id>.md`；淡出的不複製
  - `test_export_leaves_unchanged_files_alone`：第二次執行 `written == 0`，`st_mtime_ns` 不變
  - `test_export_removes_withdrawn_notes_only`：不再可推薦的移除；自己資料夾裡的 `README.md` 保留
  - `test_export_never_touches_other_hosts`：`host-b/` 的檔名、內容、`st_mtime_ns` 不變
- [ ] **Step 2:** 執行，確認因函式不存在而失敗
- [ ] **Step 3:** 實作。暫存檔名 `.<slice_id>.md.tmp`，同資料夾 `replace`；不逐檔 `fsync`，因為副本可重建，下一輪會比對內容補正
- [ ] **Step 4:** 測試通過
- [ ] **Step 5:** Commit `feat(shared): 可推薦筆記單向複製到本機子資料夾`

### Task 3: 混合索引與搜尋

**Files:** Modify `paulsha_hippo/shared_knowledge.py`、`paulsha_hippo/moc/search.py`；Test 同上

**Interfaces — Produces:**
- `search.create_slice_tables(conn) -> None`、`search.load_note(path: Path) -> tuple[dict, str]`：由 `_build_index_locked` 抽出，行為不變
- `search.search(memory_root, query, *, project, limit, include_decayed, shared: bool = False)`
- `shared_knowledge.index_path(memory_root) -> Path`：`runtime/indexes/shared.db`
- `shared_knowledge.repo_key(project: str) -> str`：最後一段、`casefold()`
- `shared_knowledge.build_index(memory_root, root) -> dict[str, int]`，鍵 `notes`、`skipped`、`projects`
- `shared_knowledge.query_target(memory_root, project) -> tuple[Path, str, Path] | None`：（索引, 專案鍵, 共用資料夾）；不可用時 `None`
- `shared_knowledge.sync(memory_root) -> tuple[dict[str, int], list[str]]`：持 `search._index_write_lock` 依序執行複製與建索引，任何例外都轉成一則警告

決定：
- 先讀其他子資料夾（依主機名、檔名排序），略過 symlink、檔名不合格式、讀不到、frontmatter 的 `slice_id` 與檔名不同、`tags` 錯型、沒有專案的檔案；id 重複時本機優先，其次先到先得。
- 再 `ATTACH` 本機索引，把有共用筆記的專案的所有列（含已淡出）複製進來，專案改為 `repo_key`，其他欄位照抄。
- 共用列：`active = 1`、`link_weight = len(related)`、`read_count = 0`，路徑用解析後的絕對路徑。
- `query_target` 要求混合索引的 `st_mtime_ns` 不小於本機索引，且含有該專案。
- `search(shared=True)` 沿排序逐筆取，共用檔案不存在就跳過，湊滿 `limit` 即停，不對全部命中做 `stat`。混合查詢丟出 `SearchIndexError` 或 `sqlite3.Error` 時改查本機。

- [ ] **Step 1:** 寫失敗測試：
  - `test_shared_note_is_found_across_project_names`：`host-b` 的 `git.example/Team/Widget` 筆記，以本機專案 `widget` 查得到；`shared=False` 查不到
  - `test_unshared_project_ranks_identically`：沒有共用筆記的專案，`shared=True` 與 `False` 結果相同
  - `test_bad_shared_files_are_skipped`：空檔、`<id> 1.md`、id 不符、symlink、tags 錯型 → `skipped` 計數，好的那則仍查得到
  - `test_duplicate_id_prefers_local`：結果只有一則且路徑在 `knowledge/`
  - `test_withdrawn_file_is_skipped_and_limit_still_filled`
  - `test_falls_back_to_local_index`：參數化「損壞、比本機索引舊、不存在、設定已移除」→ 與 `shared=False` 相同
  - `test_local_index_is_untouched`：`sync` 前後 `retrieval.db` 位元組相同
- [ ] **Step 2:** 執行，確認失敗原因是功能不存在
- [ ] **Step 3:** 實作
- [ ] **Step 4:** 測試通過，加跑 `tests/test_moc_search.py tests/test_search_index_coverage.py tests/test_moc_runner.py`
- [ ] **Step 5:** Commit `feat(shared): 另建混合索引並支援跨專案名稱搜尋`

### Task 4: 接到 dream

**Files:** Modify `paulsha_hippo/moc/runner.py`；Test 同上

**Interfaces — Consumes:** `sync`。**Produces:** `run_moc` 結果多一個 `shared` 鍵（未設定時不出現），警告併入 `warnings`。

- [ ] **Step 1:** 寫失敗測試：
  - `test_run_moc_exports_and_reports`
  - `test_run_moc_without_setting_is_unchanged`：結果沒有 `shared`，也沒有 `shared.db`
  - `test_failed_local_index_keeps_exported_copies`：`search.build_index` 丟例外 → 已複製的檔案都在
  - `test_other_hosts_bad_files_do_not_warn`：`warnings` 為空
- [ ] **Step 2–4:** 失敗 → 只在 `indexed` 為真時呼叫 `sync` → 通過
- [ ] **Step 5:** Commit `feat(shared): dream 建完本機索引後同步共用筆記`

### Task 5: 讀取端

**Files:** Modify `hooks/_shortlist_common.py`、`moc/cli.py`、`show.py`、`usage_read.py`、`task_memory_provider.py`、`decision_model.py`、`wakeup/builder.py`；Test 同上

**Interfaces — Produces:**
- `shared_knowledge.find_note(memory_root, slice_id) -> Path | None`：依主機名排序找其他子資料夾的 `<slice_id>.md`
- `shared_knowledge.root_of(memory_root, path: Path) -> Path | None`：`path` 是共用資料夾裡的合格筆記時回傳共用資料夾
- `shared_knowledge.count_notes(memory_root, project) -> int`：混合索引中該專案可推薦的筆數
- `task_memory_provider._read_note(memory_root, hit, *, shared_root: Path | None = None)`：只有 `decision_model` 傳入；機密遮蔽與大小上限沿用同一份

- [ ] **Step 1:** 寫失敗測試：
  - `test_shortlist_offers_shared_note`、`test_bounded_delivery_stays_local`
  - `test_search_command_uses_shared_only_with_project`
  - `test_show_reads_shared_note_and_records_read`：`hippo show <id> --agent --tool … --session-id …` 印出內容，`memory_usage.jsonl` 多一筆且 `offered` 為真
  - `test_show_prefers_local_note`
  - `test_post_tool_read_of_shared_file_is_recorded`；共用資料夾以外的檔案不記
  - `test_rerank_request_contains_shared_note`：送出的請求含共用筆記標題；命中 `deny_terms` 的共用筆記不送出
  - `test_task_memory_refuses_shared_path`：不傳 `shared_root` 時仍為 `scope-mismatch`
  - `test_orientation_appears_for_shared_only_project`；本機已有筆記時文字不變
- [ ] **Step 2–4:** 失敗 → 實作 → 通過，加跑既有的 shortlist、show、decision_model、task_memory、wakeup 測試
- [ ] **Step 5:** Commit `feat(shared): 推薦、搜尋、show、重排與開場指引支援共用筆記`

### Task 6: 文件、規格與整體驗證

**Files:** Modify `docs/storage-layout.md`、`README.md`、`openspec/specs/stage2-memory-prompt-retrieval/spec.md`、`CHANGELOG.md`、`paulsha_hippo/atomizer/atomizer.yaml`（註解範例）；Create `changelog.d/222-shared-knowledge.md`

- [ ] **Step 1:** 規格新增 Requirement「跨電腦共用筆記」（每則不超過 500 字元）；`storage-layout.md` 寫設定、取消步驟、已知限制
- [ ] **Step 2:** 完整 pytest、OpenSpec 驗證、`policy_check` 1.0.20 全過
- [ ] **Step 3:** 用正式筆記的暫存複本模擬兩台，量一輪 `sync` 與單次推薦的時間；不碰正式資料
- [ ] **Step 4:** 由沒看過過程的審查者檢查整個分支，修正後開 PR（`Closes #222`）。合併由使用者決定

## 不在這個 PR

- 議題 225、226 各自開小 PR。225 也會改 `build_orientation`，在本 PR 合併後才動工，避免衝突。
- 共用筆記用 `show --agent` 時沒有「相關筆記」清單，因為那份清單只查本機索引；寫入已知限制。
