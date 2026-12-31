# 離線工程結果匯入與歸因

Hippo 可匯入經操作者授權的 cortex/engineering-outcome/v1 JSONL 快照。此功能不連線 Cortex/Thala、不讀取工作目錄或私有資料庫，也不改記憶權重、生命週期或 KPI。正式來源沒有強信任來源，因此歷史結果最多提供 partial 關聯。只有程式測試直接注入的合成 verifier 才能產生標記為 synthetic 的 bound 提案；CLI 不接受信任覆寫。

## 指令

先由獨立管道取得檔案 SHA-256，再明確指定檔案、授權 repo 及 Hippo memory root：

    sha256sum outcomes.jsonl
    hippo outcome import --file outcomes.jsonl --sha256 <64-hex-sha256> --repo owner/project --memory-root ~/.agents/memory
    hippo outcome replay --file outcomes.jsonl --sha256 <64-hex-sha256> --repo owner/project --memory-root ~/.agents/memory --from-line 1 --to-line 20
    hippo outcome replay --file outcomes.jsonl --sha256 <64-hex-sha256> --repo owner/project --memory-root ~/.agents/memory --id outcome-0123456789abcdefabcd
    hippo outcome show --memory-root ~/.agents/memory --repo owner/project

Replay 必須選單一 outcome ID 或有界行號範圍。每次讀取都重新驗證整份快照摘要；重播不接受不同檔案內容。JSONL 壞行會以輸入摘要、行號和原因碼隔離，不保存原文。來源、事件、隔離結果及連續匯入 checkpoint 存於 runtime/ledger/outcome-binding.sqlite3；匯入各階段以 SQLite 交易提交，失敗可安全重試。

## JSONL 與補件 API

每行必須是 producer v1 物件。最小形狀如下；欄位型別、ID 格式與允許值仍以驗證器為準：

```json
{"schema":"cortex/engineering-outcome/v1","schema_version":1,"outcome_id":"outcome-0123456789abcdefabcd","emitted_at":"2026-12-15T12:00:00Z","repo":"owner/project","work_id":"work-1","workflow_run_id":"workflow-0123456789abcdefabcd","jobs":[{"job_id":"job-1","card":null,"persona":"builder","workflow_phase":"build"}],"candidate":{"commit":"0123456789abcdef0123456789abcdef01234567"},"verification":{"result":"pass"},"review":{"result":"pass"},"outcome":"shipped","execution_provenance":{"worktree_root":null,"time_window":{"started_at":"2026-12-15T11:00:00Z","observed_at":"2026-12-15T12:00:00Z"},"session_refs":["weak-session-name"],"correlation_confidence":"weak"},"slice_id":null,"supersedes_outcome_id":null,"reason_code":null}
```

操作者可透過 Python API 附上弱證據供重新評估；只會保存證據摘要和安全提案，不保存補件原文。正式環境沒有可信任來源清單或 verifier，補件不能產生 bound：

```python
from paulsha_hippo.outcome_store import OutcomeStore

store = OutcomeStore("/path/to/memory-root")
store.import_file("outcomes.jsonl", expected_sha256="<64-hex-sha256>", repo="owner/project",
                  evidence_supplements={"outcome-0123456789abcdefabcd": {
                      "session_id": "weak-session-name", "task_id": "task-1"}})
# 同一快照追加新補件時，用 replay(..., outcome_id=..., evidence_supplements=...)
```

補件接受一個 JSON object 或 object 陣列；陣列會按 canonical SHA-256 排序並去重後形成重評事件鍵。相同補件重送或只改排列不會新增事件。不可用 evidence 欄位自稱 trusted、synthetic 或授權；只有測試直接注入、與固定 fixture 完整比對的 verifier 可產生 synthetic bound。CLI 和正式 DB 匯入路徑永遠不注入 verifier。例：

```python
store.replay("outcomes.jsonl", expected_sha256="<64-hex-sha256>", repo="owner/project",
             outcome_id="outcome-0123456789abcdefabcd",
             evidence_supplements={"outcome-0123456789abcdefabcd": [
                 {"session_id": "weak-session-name", "task_id": "task-1"},
                 {"job_id": "job-1", "attempt": 1},
             ]})
```

補件原文不入庫；禁止在補件放置原始對話、秘密或筆記本文。若後繼先於前件匯入，會留在 pending；前件到達後需以原檔、原 SHA 明確 replay 後繼才可生效。多層後繼須逐層 replay。rolled_back 必須帶有效前件；自指、循環、內容衝突或分叉會暫停受影響鏈。

show 使用唯讀 SQLite 連線，列出有效來源、衝突、隔離和事件歷史。相同 (schema, repo, outcome_id) 的正規化內容摘要不同時，所有版本均從有效清單排除；相同內容以不同 JSON key 順序送入則視為重複。此資料庫與既有使用及生命週期 ledger 分離。
