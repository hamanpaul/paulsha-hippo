# 離線檢索試驗工具

此工具只處理呼叫端明確傳入的快照、題目及 A/A-prime/B 候選；不讀取 ledger、私人記憶、網路或系統時鐘。所有輸入應為已授權的合成資料或另經核准的離線資料。

## API

`build_cjk_snapshot(memory_root)` 將既有 `retrieval.db` 複製到隔離的 `retrieval.cjk-experiment.db`，附加 `cjk-bigram-v1` 文件欄與版本/coverage/compiler digest，再以同目錄原子替換發布。重建不寫回來源 DB。呼叫 `search_experiment(memory_root, raw, project=..., revision="cjk-bigram-v1")` 會回傳原詞路、衍生路與融合候選。缺索引會明確要求 A-prime fallback；版本、coverage 或索引錯誤會回傳 degradation reason。舊 `search()` 不讀取實驗索引。

```python
from pathlib import Path
from paulsha_hippo.moc.search import build_cjk_snapshot, search_experiment

root = Path("/tmp/synthetic-memory")
build_cjk_snapshot(root)
result = search_experiment(root, "序列埠 更新失敗", project="demo",
                           revision="cjk-bigram-v1")
print(result["degradation_reason"], result["candidates"])
```

`freeze_trial(snapshot, tasks, arms)` 輸入 JSON 相容物件。snapshot 每列必須有 `slice_id`, `project`, `source_id`, `captured_at`, `active`, `authorized`。task 必須有 `task_id`, `project`, `source_id`, `as_of`, `solvable`；arms 為 A、A-prime、B，每題提供候選 ID 與最終交付 ID。未授權、非 active、缺時間/來源、截止點後、跨 project、自題及同來源項目會被排除。候選及交付分別固定為 12/3，排序依輸入順序。

標註表 `blind_table` 只有 task ID 與隨機外觀但可重播的 blind ID；不包含分組、分數、排名或筆記內容。外部標註者以 blind ID 對應 `applicable`、`irrelevant`、`harmful`、`insufficient`；將 labels 字典交給 `score_trial(frozen, labels, policy)`。缺標、insufficient、空標註池或保留集未達 policy 的有解/無解題數時，判定為 `undetermined`。Precision@3 與 Noise@3 以交付總數合併計算，整組無交付時為 null。

```python
from paulsha_hippo.retrieval_trial import freeze_trial, score_trial

frozen = freeze_trial(snapshot, tasks, {"A": a, "A-prime": aprime, "B": b})
report = score_trial(frozen, labels,
                     {"required_solvable": 100, "required_unsolvable": 40})
```

此版本提供可重播的凍結和基本聚合指標；它不替標註者裁決證據、不推導歷史 boost、不宣稱外部組包或盲標完成。生產 #182 組包差異須由呼叫端把實際 packer 的 `accepted_ids` 作為 `delivered` 傳入。所有未提供的證據維持未定。
