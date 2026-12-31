# 跨 CLI 消費能力矩陣（capability matrix）

> 實查日期：2026-07-11（copilot prompt-time 於同日以官方事件 key 復測，推翻先前錯誤 key 的判定，見證據區）。
> grok 欄於 2026-10-16 依本機 user guide 補上。SessionStart 的 `systemMessage` 尚未做 MEMO-TOKEN 送達 probe，消費總評維持 inconclusive。
> probe 腳本：`tests/cross_cli_probe_check.sh`；證據為當日本機輸出（路徑已以 `<tmp>` / `<repo>` / `~` 去識別）。
> 判定規則：`supported` = 官方文件列出該事件 **且** 本機 probe FIRED；僅其一 = `inconclusive`（保守處理，等同不支援，不接線）。
> `read attribution` 依 Task 1 Step 3 僅以官方文件判定（不強求 fire 實測）；copilot 另有 live 實測（見漏斗實證區）。

## `hippo usage funnel` 作業面契約

- 已安裝 surface：`hippo usage funnel --memory-root <path> --json`
- session citation：session 是否在有 `offered` 後接到可歸因 `read`，可追蹤 session-level 漏斗命中率。
- unique-slice coverage：在 offered 的 slice 中，最終有可歸因 read 的 distinct slice 數（session 無關總量）。
- offered-to-read conversion：offer sessions 中，至少有 1 次可歸因 read 的比例。
- applied：`hippo usage mark-applied` 寫入的 `kind:"applied"` 明確是 explicit acknowledgement，不可當作 read/citation proxy（not a read or citation proxy）；有沒有 read 不會改寫已定義的 citation 與 conversion。
- `--json` 是契約化輸出；`offered/read/applied` 是 runtime state，live counts are runtime state，文檔不得以 live counts 固定（not fixed）為 source contract。

## usage feedback 對 retrieval / janitor 的影響

- `read` 由讀檔工具，或帶 `--tool`／`--session-id` 的 `hippo show` 產生。同一
  `(tool, logical session, slice_id)` 先有合法 `offered` 才計入 read_count；沒有先行
  `offered` 的直接讀取不計次，但會延長保留期限。session citation 是由此
  attribution 派生的 session-level 指標。`applied` 仍只是 agent 的顯式
  acknowledgement，不是 read，也不是 citation proxy。
- retrieval index rebuild 預設只聚合最近 30 天的合法 read（筆記到期淡出的判斷不受此限）；operator 或
  測試可對 build 注入 UTC `usage_now` 與 `usage_window_days`，以相同
  clock/window 重現同一份 index metadata。
- ranking 使用
  `base_score = bm25 - 0.1 * link_weight`、
  `usage_boost = min(0.04, 0.01 * log2(1 + read_count))`、
  `adjusted_score = base_score - usage_boost`。boost 上限 0.04，因此不會反轉
  `base_score` 差距大於 0.04 的結果；沒有有效 read 時沿用 legacy stable
  ordering。
- janitor 的 TTL base 是
  `max(captured_at, active_since_ts, valid last_read_at)`，由該專案最後一次
  開啟的日期往前推算 360 天，閒置專案的筆記不會淡出；read 只延長 active
  slice 的 retention，不會復活 decayed slice，也不能蓋過
  `superseded` / definite `source_invalid`。janitor 採計所有過去的合法 read，
  未來時間的 read 不算；30 天窗口只用於搜尋加分。
- ledger 解析採 binary per-line UTF-8 fail-soft：單一壞行、metadata/open/read
  I/O 錯誤只增加固定鍵的 bounded diagnostics，其他合法行仍會處理；
  scanner 只在 counter 大於零時輸出一則彙整 warning。ledger 全程唯讀。

## 1.0.4 複查（2026-12-31，build `8c1ead1`）

- **claude-code**：真實 session 走完收集到索引，以及推薦 → 讀取 → 採用回報。
- **codex**：2 個真實 session 走完收集到索引。
- **copilot-cli**：本版未重新驗證，狀態沿用 1.0.2 之前的紀錄。
- **grok**：收集端未證實，不宣稱支援。

## 1.0.3 複查（2026-12-30，build `200f0ae`）

- **claude-code**：真實 session 走完收集到索引，以及推薦 → 讀取 → 採用回報。
- **codex**：2 個真實 session 走完收集到索引，共 15 則筆記可搜尋到。
- **copilot-cli**：本版未重新驗證，狀態沿用下節。
- **grok**：收集端未證實，不宣稱支援。

## 1.0.2 複查（2026-12-28，build `f96223a`）

- **claude-code**：真實 session 走完推薦 → 讀取 → 採用，短清單由 decision model 排序；收集端以部署後的真實 session 走完收集 → 蒸餾 → 發布 → 索引 → 搜尋。
- **codex**：收集端以一次部署後的真實唯讀 session 走完全鏈。自動推薦的送達沒有重新 probe，總評維持 `inconclusive`。
- **copilot-cli**：本版未重新驗證。這台主機的匯入帳本中，最近一次有內容的收集為 2026-11-26；下節 1.0.0 所記的 2026-12-05 在帳本中查無對應紀錄。
- **grok**：沒有新的驗證，收集與消費仍未證實。

## 1.0.0 複查（2026-12-24，build `896fed4`）

- **claude-code**：以已安裝的 hooks 與真實 CLI 重跑推薦 → 讀取 → 採用，三段同一 session；收集端以部署後的真實 session 走完收集 → 蒸餾 → 發布 → 索引。
- **codex**：收集端以 7 個真實 session 走完全鏈。自動推薦的送達沒有重新 probe，總評維持 `inconclusive`。
- **copilot-cli**：以真實 CLI `1.0.120`（`--model auto`）重跑推薦 → 讀取 → 採用，通過。收集端本版未重新驗證，最近一次真實收集為 2026-12-05。
- **grok**：正式環境的 247 次收集都是空的（`empty-skip`），沒有產生過筆記。收集與消費皆未證實。
- 重跑 `tests/cross_cli_live_check.sh` 時，若 checkout 位於 `/tmp` 等暫存目錄，需設 `HIPPO_EPHEMERAL_ROOTS=""`，否則測試專案會歸為 `_unknown` 而不推薦。

| 能力 | claude-code | codex | copilot-cli | grok |
|---|---|---|---|---|
| session-start 注入 | supported（SessionStart，既有佈署） | inconclusive（文件列 `SessionStart`；headless probe 對照組未 fire） | supported（文件列 `sessionStart`/`SessionStart`；probe FIRED） | inconclusive（文件列 `SessionStart`，只讀頂層 `systemMessage`；本機未做 MEMO-TOKEN 送達 probe） |
| prompt-time shortlist（自動） | supported（UserPromptSubmit，既有佈署） | inconclusive（文件列 `UserPromptSubmit`；headless probe 未能 fire） | supported（文件列 `userPromptSubmitted`；官方 key probe FIRED＋additionalContext 注入實測；已接線 `copilot_user_prompt_submit.py`） | not-supported（`UserPromptSubmit` 的 `additionalContext` 會被丟棄；不接 prompt-time injector） |
| read attribution | supported（PostToolUse(Read)，既有佈署） | not-supported（`PostToolUse` 僅涵蓋 Bash / `apply_patch` / MCP；非 `Read` 等價） | supported（`postToolUse` payload 實測 `toolName:"view"`＝Read file contents；已接線 `copilot_post_tool_use.py`，view 過濾在腳本內做） | supported（文件判定：`PostToolUse` stdout 會被讀取並可能取代工具輸出，故 `grok_post_tool_use.py` 只記帳、不印 JSON；matcher `read_file\|hashline_read`。無 live probe） |
| 顯式 recall（`hippo recall`） | supported | inconclusive（`hippo recall` CLI 可執行，但 agent 需靠 session-start 指引注入才會呼叫——該送達管道本機未實測，見 session-start 列與證據區） | supported（CLI 可用；自動 shortlist 接線後 session-start 還原預設提示） | inconclusive（有 shell，`hippo recall` 可執行；SessionStart `systemMessage` 是否進模型未實測，不升 recall-capable） |
| applied 顯式訊號（`hippo usage mark-applied`） | supported（PR-F，含實證） | 介面可用（無平台注入實證） | supported（PR-F，含實證——live 漏斗 applied OK） | 介面可用（無平台注入實證） |
| 總評 | full | inconclusive | full | inconclusive |

> 總評語意：`full`＝自動 shortlist＋read attribution 全鏈；`recall-capable`＝無 prompt-time hook，
> 但 agent 可依 session-start 指引顯式呼叫 `hippo recall`（**須先實證 session-start 指引確有送達模型**）；
> `produce-only`＝連 recall 都不可行（該平台 agent 無 shell 工具）；`inconclusive`＝端到端 recall 能力未實測、
> 保守不宣稱。**不假裝 SessionStart orientation 等同 task retrieval。**
>
> **codex 為何 `inconclusive`（不宣稱 recall-capable）**：`hippo recall` CLI 本身在 codex 可執行（有 shell），
> 但要成為可用的 recall 能力，agent 得先被 session-start 指引注入告知去呼叫它。而 codex 的 session-start
> 送達本機 probe 未 fire（見 session-start 列與證據區，headless 因 permission denied 未證實），亦無已實測的
> 替代送達管道證據——送達未證實則整條 recall 鏈未證實。待真實 codex host 證明 SessionStart FIRED 且
> additionalContext 實際進入模型後，再升為 `recall-capable`。此處以誠實為準，不因 CLI 可跑就宣稱能力成立。
>
> **交付邊界（#17 codex，回應 Codex review [high]）**：本分支**不宣稱** codex 端到端送達成立，
> 亦**不以 codex 端到端為由帶 `Closes #17`**——如上，codex 的 orientation 送達（SessionStart）本機未證實
> （headless permission denied）。為免把「未證實的 live 送達」與「已證實的 recall 路徑」混為一談，交付面切分如下：
>
> 1. **spec §3.6 fixture 級驗收（recall 路徑）已達成、且為 deterministic 實測**：
>    `tests/test_recall_cli.py::test_recall_prints_shortlist_and_records_offered_with_tool` 以
>    `hippo recall --tool codex` 驅動整條「檢索 → shortlist → `offered.jsonl` 記帳」，斷言
>    `offered` 事件 `tool == "codex"`、`session_id` 正確、per-session map（`codex__<sid>.offered.json`）
>    對齊——即 spec 驗收所述「codex session fixture 經 recall 路徑取得 shortlist 且 offered.jsonl 記錄
>    正確 tool」。此段不依賴任何 live host，CI 常駐。
> 2. **已測的送達管道＝tool-agnostic recall consumer API**：`hippo recall`（凡有 shell 的平台皆可呼叫）
>    是送達無關的消費入口——agent 一旦以任務 prompt 呼叫即取得 shortlist 並落 offered；此段已 fixture 實證
>    （見上）。codex 有 shell，故此管道對 codex **可用且已測**。**未**證實的僅剩「如何在 codex 端讓 agent
>    知道去呼叫 recall」這層 orientation 送達（SessionStart hook 注入指引），此層維持 `inconclusive`，故
>    codex 總評保守維持 `inconclusive`（不因 recall CLI 已測就上修端到端）。
> 3. **升級條件（不變）**：於真實 codex host 證明 `SessionStart` FIRED 且注入的 additionalContext 確進入
>    模型 context（比照 copilot 證據區 MEMO-TOKEN 行為級驗證）→ 屆時 codex 端到端方成立、`Closes #17` 方
>    涵蓋 codex 端到端；在此之前 codex 端到端列為未完成、僅交付上述已測的 recall consumer API。

## 證據

### codex
- CLI 版本：`codex-cli 0.144.1`
- 官方文件依據：
  - `openai/codex` `README.md` 的 Docs 區塊指向 Codex 官方文件；repo `docs/config.md` 的 `## Lifecycle hooks` 明列 hooks 為正式設定面。
  - `https://learn.chatgpt.com/docs/hooks`（由 `https://developers.openai.com/codex/hooks` / `https://platform.openai.com/docs/codex/hooks` 轉址）列出事件：`PreToolUse`、`PermissionRequest`、`PostToolUse`、`PreCompact`、`PostCompact`、`SessionStart`、`UserPromptSubmit`、`SubagentStart`、`SubagentStop`、`Stop`。
  - `openai/codex` repo `codex-rs/hooks/src/lib.rs` 的 `HOOK_EVENT_NAMES` 與官方 hooks 頁一致；同頁另述 `PostToolUse`「runs after supported tools produce output, including Bash, apply_patch, and MCP tool calls」且「doesn’t intercept ... other non-shell, non-MCP tool calls」，因此不等價於 `PostToolUse(Read)`。
  - 本機 `codex --help`、`codex exec --help` 已擷取；help 另列 `--dangerously-bypass-hook-trust`，與 hooks trust gate 行為一致。
- probe 輸出（去識別）：

```text
=== codex version: codex-cli 0.144.1 ===
codex
ok
tokens used
5,546
ok
[probe] codex SessionStart（對照）: INCONCLUSIVE（對照組也沒 fire → harness/auth/trust 問題，未能實測）
[probe] codex prompt-time hook: INCONCLUSIVE（對照組也沒 fire → harness/auth/trust 問題，未能實測）
```

- follow-up：依 Step 2 註記補做 headless trust/approval 排除 rerun（`codex exec --dangerously-bypass-hook-trust`；再加 `--ask-for-approval never`）仍回 `Permission denied and could not request permission from user`，故最終維持 `inconclusive`。
- **顯式 recall／總評判定（誠實下修）**：`hippo recall` CLI 在 codex 可執行（有 shell），但「agent 會去呼叫 recall」建立在 session-start 指引注入實際送達模型之上——而該送達正是本表上一項標為 `inconclusive`（headless probe 因 permission denied 未 fire）、且無已實測的替代送達管道證據。送達未證實 → 端到端 recall 鏈未證實，故「顯式 recall」與「總評」皆下修為 `inconclusive`（不以 CLI 可跑即宣稱 recall-capable）。**升級條件**：於真實 codex host 證明 `SessionStart` FIRED 且注入的 additionalContext 確進入模型 context（比照 copilot 證據區的 MEMO-TOKEN 行為級驗證），或補一條已實測的替代送達管道證據——屆時再升 `recall-capable`。

### copilot-cli
- CLI 版本：`GitHub Copilot CLI 1.0.70`
- 官方文件依據：
  - `https://docs.github.com/en/copilot/reference/hooks-reference` 說明 `~/.copilot/hooks/*.json`（或 `COPILOT_HOME/hooks/`）hook 設定，並明列事件：`sessionStart`、`sessionEnd`、`userPromptSubmitted`、`preToolUse`、`postToolUse`、`postToolUseFailure`、`permissionRequest`、`preCompact`、`subagentStart`、`subagentStop`、`agentStop`、`errorOccurred`、`notification`。
  - 同頁 payload 區段以 `userPromptSubmitted` / `UserPromptSubmit` 為 prompt 事件名。
  - 同頁 `postToolUse` 區段明列 `Matcher: Optional regex tested against toolName`；`Tool names for hook matching` 表列 `view` = `Read file contents`，故具備 read attribution 所需的事件與工具名稱可辨識性。
  - 本機 `copilot --help` 已擷取；事件 key 以官方 hooks reference 為準。
- **判定勘誤（2026-07-11 復測）**：本 task 首輪 probe 依 plan 草稿使用 `userPromptSubmit`——該 key 不在官方事件表，NOT-FIRED 只證明「不存在的 key 不會 fire」，不構成 prompt-time 不支援的證據（對照組 fire 僅證明 harness 有載入設定）。已將 probe 改為官方 key `userPromptSubmitted` 復測 → FIRED；首輪 NOT-FIRED 判定作廢。
- probe 輸出（去識別；官方 key 復測）：

```text
=== copilot version: GitHub Copilot CLI 1.0.70. ===

Changes    +0 -0
Requests   0 Premium (18s)
Tokens     ↑ 57.3k (27.6k cached) • ↓ 289 (261 reasoning)
Resume     copilot --resume=7714748b-bfba-4966-8904-068ba7de9c31
[probe] copilot sessionStart（對照）: FIRED（支援）
[probe] copilot prompt-time hook: FIRED（支援）
[probe] done — 將上列輸出（已去識別）貼入 docs/cross-cli-capability-matrix.md 證據區
```

- payload schema 實測（`userPromptSubmitted` / `postToolUse` hook stdin 原文捕捉，2026-07-11）：

```text
userPromptSubmitted| {"sessionId":"d44d38f8-...","timestamp":1783716620220,"cwd":"<tmp>/work","prompt":"read the file note.md ..."}
postToolUse        | {"sessionId":"d44d38f8-...","timestamp":...,"cwd":"<tmp>/work","toolName":"view","toolArgs":"{\"path\":\"<tmp>/work/note.md\",\"view_range\":[1,5]}","toolResult":{"resultType":"success","textResultForLlm":"..."}}
```

  （注意 `toolArgs` 是 JSON 字串；adapter 需二次解析。）
- additionalContext 注入實測（2026-07-11）：`userPromptSubmitted` hook stdout 輸出
  `{"additionalContext": "MEMO-TOKEN: zebra-quantum-42"}`，headless prompt 詢問 context 中的
  MEMO-TOKEN，模型回覆 `zebra-quantum-42` → 證明 prompt-time hook 輸出確實進入模型 context
  （非僅 fire）。同一鏈的行為級證據見下方 live 漏斗（shortlist 注入後 agent 直接 view 清單路徑）。

### claude-code（既有佈署，列作基線）
- UserPromptSubmit / PostToolUse(Read) 由 `paulsha_hippo/hooks/install.sh` 佈署（Step 4 / matcher="Read"）。
- 真實 adapter E2E 證據見下方「offered → read → applied 實證」（Task 8 產出時附）。

### grok
- 文件依據：本機 Grok user guide `10-hooks.md`。`SessionStart` 只讀頂層 `systemMessage`。`UserPromptSubmit` 的 `additionalContext` 不採用，所以不安裝 prompt-time injector。`SessionEnd` 帶 `subagentType`；`Stop` 的 exit 2 會讓 agent 繼續工作，因此截取只用 `SessionEnd` 與 `PreCompact`。`PostToolUse` 的 stdout 會被讀取，並可能取代模型看到的工具輸出，所以 `grok_post_tool_use.py` 只寫 ledger、stdout 保持空白。matcher 為 `read_file|hashline_read`。
- 全域 hook 檔是 `~/.grok/hooks/paulsha-memory.json`，由 `install.sh` 整檔覆寫。不寫 `managedBy`、`if`、`args`：多出來的欄位會讓 handler 被跳過。
- 送達：尚未跑 MEMO-TOKEN probe。session-start 與顯式 recall 維持 inconclusive。Grok 有 shell，`hippo recall` CLI 本身可用；缺的是「模型有沒有看到 systemMessage」。
- session ingest 是另一條生產者路徑：`SessionEnd`／`PreCompact` 加上 `importer/adapters/grok.py`，以 fixture 測 `chat_history.jsonl`（略過 `synthetic_reason`，寫入路徑只取 `write`／`search_replace`／`hashline_edit`）。這不證明消費送達。

## offered → read → applied 實證（Task 8 已完成，含 copilot 接線同鏈復驗）

- 執行日期：`2026-07-11`（claude 初證＋copilot 接線後兩平台同腳本復驗）
- hermetic 證據：`tests/test_cross_cli_funnel_integration.py`（claude＋copilot 兩條 adapter 鏈）已納入 `tests.yml`，常駐保護 hook wiring。
- live 補充證據：`bash tests/cross_cli_live_check.sh`（兩平台各自）
  - `offered（平台注入）OK`
  - `offered→read 同 session 綁定 OK`
  - `negative control OK（offered 行數 1 → 1，不變）`
  - `applied 實證 OK`

claude：

```text
offered| {"ts": "2026-07-10T20:12:49.017332+00:00", "session_id": "8d631067-2ac9-428e-a42e-fadde17e49de", "tool": "claude-code", "project": "proj", "offered": [{"sl_id": "sl-e2e0000000000001", "path": "<tmp>/memory/knowledge/proj/serialwrap.md"}]}
usage  | {"ts": "2026-07-10T20:12:54.883605+00:00", "session_id": "8d631067-2ac9-428e-a42e-fadde17e49de", "tool": "claude-code", "project": "proj", "sl_id": "sl-e2e0000000000001", "path": "<tmp>/memory/knowledge/proj/serialwrap.md", "source": "read", "offered": true}
usage  | {"kind": "applied", "session_id": "8d631067-2ac9-428e-a42e-fadde17e49de", "slice_id": "sl-e2e0000000000001", "tool": "claude-code", "ts": "2026-07-10T20:13:03.158621+00:00"}
```

copilot（`userPromptSubmitted` 注入 → `postToolUse(view)` 歸因 → agent 依尾行指引 mark-applied；
注入成功時 session 42s／未注入對照跑 3-5 分鐘盲找，行為差異即注入的第二重證據）：

```text
offered| {"ts": "2026-07-10T21:40:12.113806+00:00", "session_id": "9736b20a-c9ba-4ce5-89a1-edcbb1f70d8c", "tool": "copilot-cli", "project": "proj-cp", "offered": [{"sl_id": "sl-e2e0000000000002", "path": "<tmp>/memory-cp/knowledge/proj-cp/serialwrap.md"}]}
usage  | {"ts": "2026-07-10T21:40:36.776516+00:00", "session_id": "9736b20a-c9ba-4ce5-89a1-edcbb1f70d8c", "tool": "copilot-cli", "project": "proj-cp", "sl_id": "sl-e2e0000000000002", "path": "<tmp>/memory-cp/knowledge/proj-cp/serialwrap.md", "source": "read", "offered": true}
usage  | {"kind": "applied", "session_id": "9736b20a-c9ba-4ce5-89a1-edcbb1f70d8c", "slice_id": "sl-e2e0000000000002", "tool": "copilot-cli", "ts": "2026-07-10T21:40:40.336291+00:00"}
```
