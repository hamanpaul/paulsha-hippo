# 離線檢索試驗工具

試驗結果為 no-go，見 [hybrid-trial](hybrid-trial.md)。

模組只處理明確傳入的合成快照、題目、候選及標籤；不讀取 ledger、私人記憶、網路或系統時鐘。禁止將未授權資料放入 fixture。現行 `h2_offline` 凍結格式與 task memory provider 不由本工具讀寫。

## 建立隔離 CJK 索引

先用合成 Markdown 呼叫既有 `build_index(root, {})`，再執行 `build_cjk_snapshot(root)`。它將來源索引複製到 `runtime/indexes/retrieval.cjk-experiment.db`，附加版本化 CJK 表並以同目錄原子替換發布；失敗不替換既有實驗快照。`search_experiment(root, raw, project=..., revision="cjk-bigram-v1")` 回傳 original、derived、candidates 和 degradation reason；需明確記錄 A-prime fallback。舊 `search()` 不讀此衍生表。

```python
from pathlib import Path
from paulsha_hippo.moc.search import build_cjk_snapshot, search_experiment

root = Path("/tmp/synthetic-memory")
build_cjk_snapshot(root)
run = search_experiment(root, "序列埠 更新失敗", project="demo")
assert run["degradation_reason"] is None
print(run["original"], run["derived"], run["candidates"])
```

## 對 #182 組包

`pack_deliveries(rows, allowed_root=...)` 將候選資料交給 `retrieval.pack_shortlist_detailed`，使用實際 path 安全檢查、預算、呈現及採用/裁列結果。每列需提供 `slice_id`, `path` (位於 allowed root), `title` 與 packer 所需摘要欄位。回傳 `delivered`、`drop_reasons`、wire 大小及 rendered context；freeze 時應將 delivered ID 傳給對應 arm。

```python
from paulsha_hippo.retrieval_trial import pack_deliveries, replay_task, cost_table

packed = pack_deliveries(candidate_rows, allowed_root="/tmp/synthetic-memory",
                         header="合成任務", hint="依證據作答")
arm = {"candidates": [r["slice_id"] for r in candidate_rows],
       "delivered": packed["delivered"]}

replayed = replay_task(root, task, documents, frozen_a_ids,
                       allowed_root=str(root), boost_mode="unboosted")
costs = cost_table(index_bytes=experiment_db.stat().st_size,
                   build_seconds=build_elapsed, query_seconds=measured_queries)
```

## 凍結與盲標

snapshot 每列需有 `slice_id`, `project`, `source_id`, timezone-aware `captured_at`, `active`, `authorized`。task 欄位為 `task_id`, `project`, `source_id`, timezone-aware `as_of`, `solvable`, `language`；可選 `generic_overlap`。arms 必須恰含 `A`, `A-prime`, `B`，每題各有有序 `candidates` 和 `delivered`。候選先依時間、授權、active、project、自題、來源和 derived_from 過濾，穩定去重後截為 12，交付由此候選截為 3。`independent_positives={task_id: [slice_id, ...]}` 可將獨立核對正例納入盲池但不會加入 arm 排名。

```python
from paulsha_hippo.retrieval_trial import freeze_trial, score_trial

frozen = freeze_trial(snapshot, tasks, {"A": a, "A-prime": aprime, "B": b},
                      independent_positives={"synthetic-1": ["known-positive"]})
blind_table = frozen["blind_table"]      # 標註者只拿這份及盲 ID
private_key = frozen["unblinded_key"]    # 保管於評分端，不提供標註者
report = score_trial(frozen, labels, {
    "required_solvable": 100, "required_unsolvable": 40,
    "required_zh": 40, "required_mixed": 40, "required_latin": 20,
    "required_generic_unsolvable": 20, "minimum_hit_gain": 5,
})
```

標註值限 `applicable`, `irrelevant`, `harmful`, `insufficient`。缺標、證據不足、保留集分層不足或任一 arm 全組零送出時 decision 為 `undetermined`。輸出含每題結果、 pooled Precision@3/Noise@3、每題平均 Pool Recall@12、分層數、正確空回、危害數、逐題勝負、門檻和凍結雜湊。只有完整保留集且全部門檻通過才回 `pass`；有完整證據但門檻未通過回 `fail`。標註與計時資料分開保存，絕不把本輪排名用來改標籤或調參。

`replay_task` 以同一索引重播凍結 A、現行 A-prime 與 B，再對三路實際執行 #182 組包；以 `boost_mode="unboosted"` 和 `"boosted"` 各跑一次。計時用 `cost_table` 獨立輸出，不納入候選雜湊。逐題縮池敏感度需由呼叫端提供各自獨立建好的合成索引根目錄再重播，不可把其 IDF 與 global 結果合併。

本介面不推導不可還原的歷史 active/boost，也不宣稱已完成 100/40 題人工雙標、裁決或真實場域比較。任何缺證均維持未定；實際留存集須先按題族、來源、近重複與工作切分，再由獨立人員標註。
