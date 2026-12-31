# 凍結採用試驗比較器

這是離線比較工具，目前沒有任何現場資料。

`custom-skills/hippo-memory-kpi/scripts/compare_adoption.py` 只讀一份凍結 JSON，輸出穩定排序的 JSON。它不呼叫 recall、不碰 ledger，也不會補造事件。範例與測試資料都是合成資料；repo 不存放私人記憶或 host 回執。

## 輸入格式

頂層含 `assignments`、`events`、`blind_reviews`、`preregistered` 四個陣列／物件。

- Assignment 必須有 `task_id`、`cluster_id`、`arm`（control/treatment 或 off/on）；可有 `stratum`、`session_id`、`paired_id`、`retry`。assignment 是 ITT 母體。重試沿用第一筆初始指派，孤立 retry 以 CLI exit 2 拒絕。
- Event 使用 task、非空 `tool`、非空 `session_id`、candidate、type、ts；read 還須有明確 `source`（hook、manual_recall、task_provider）。缺 tool/session 的事件仍列入觀測，但不能補成 strict adoption。offer/read/applied 必須同 candidate、tool、session 且時間嚴格遞增。跨工具或 session 不可拼接；相等時間戳不成立。
- 每筆盲審包含 `task_id`、`verdict`（correct/incorrect/severe_misuse/unknown）、`acceptance_improved`、`manual_approval_required`、`manual_approval_obtained`（布林），以及獨立量測的非負有限數 `cost`、`rescue_minutes`、`wait_minutes`、`extra_usage`、`repeat_failures`。缺少欄位不能以採用率推定；重複審查同 task 以 exit 2 拒絕，避免覆蓋先前嚴重錯用。
- 預註冊必須明列 `primary`、`minimum_effect`、`minimum_clusters_per_arm_stratum`、`power_required_clusters`、`bootstrap_replicates`、`seed`、`alpha`、`stratum_weights`、`version`、`fixed_conditions`、`end_time`、`cost_limit`、`rescue_minutes_limit`、`repeat_failure_limit` 與 `assignment_manifest`。工程 `blind_correct` 終點還必須提供 `engineering_evidence`；每筆須有 source_version、applicable_conditions、action、acceptance_result。採用／呈現比較可缺該鏈，但會留在未定狀態，不會被視為通過工程證據護欄。manifest 必須逐列等於初始 assignment 的 task、arm、cluster、stratum、session、pair 欄位；試驗輸入不符時拒絕。推論固定 seed=148、bootstrap=10000、雙側 alpha=.05；每層每組至少 max(30, power_required_clusters) 個獨立連通群。權重完整涵蓋所有層且總和為 1。格式或登記錯誤以 CLI exit 2 拒絕。

一個可程式化產生的完整正例見 `tests/test_adoption_comparison.py::base`，它程式化產生完整 manifest、預註冊與證據鏈；同檔 `run()` 寫入暫存 JSON 後實際執行 CLI。`test_adoption_endpoint_can_support_a_real_positive_trial` 移除 control 組事件，保持原 assignment 分母，驗證合法正向輸入可回報 improved。缺 power 的拒絕例見 `test_missing_preregistration_cannot_claim_improvement`。這些樣本均為合成資料。

## 分組、分母與判讀

同 task 的重試不增加分母，也不能改組。Declared cluster 與共享 session（跨工具同樣視為共享）形成傳遞連通的獨立群；跨組或跨 stratum 即污染。事件標記 cross_arm_contamination、cross_project_read/access、unauthorized_read/access、unauthorized_export，以及嚴重錯用都要求 stop。零推薦、工具失聯、失敗與無回報仍在初始指派分母中。工程 off/on 盲評與 control/treatment 採用分開統計，off 無推薦分母，其 strict rate 為 null。

Retry assignment 的 session 關係按該 task 的初始 arm 納入污染與連通群檢查，即使該次 retry 沒有事件也不例外。完整 pair 若與未配對任務共享 declared cluster，未配對任務併入該 pair 的重抽單位，不會額外增加群數。control/treatment 與 off/on 的獨立驗收改善差分別計算；沒有一層同時具有兩組指派時該比較回報 `null`，不以另一比較的驗收差代填。

主要終點可選 adoption（control/treatment strict task adoption）、presentation（共用舊候選與預算的 control/treatment 盲評正確使用率）或 blind_correct（隔離成對 off/on 的盲評正確使用率）。presentation 不要求 off/on 工程分母或假的配對；摘要直接解題可由盲審判為正確，但不會補作 strict read/applied。adoption 比較另要求 strict 採用任務數實際增加；比例因分母不等而增加、strict 數持平時不能 improved。presentation 亦要求 treatment 的盲評正確任務數高於 control；即使兩組比例因分母不同而拉開，只要正確任務數沒有增加就維持 undetermined。工程主要終點要求每個 off/on 任務各屬唯一、同層完整 pair；不完整或缺 `paired_id` 的資料只能描述。完整 pairs 若被同一連通群組相連，合併成一個重抽單位，避免把共享 session 或 cluster 當獨立樣本。工程收益另須同時有完整 pair 與獨立驗收鏈；至少有可追查來源版本、適用條件、行動與驗收結果。盲審驗收、成本、救援、等待、額外用量及重複失敗使用獨立欄位，報表按 arm 列出觀測數與各項合計；驗收改善差以預註冊 strata weights 計算比率差。主要組缺獨立盲審或 verdict 全為 unknown 只能描述；處置組驗收沒有改善，或成本、救援、重複失敗超過登記門檻或必要人工批准未取得，不能宣稱 improved。

每層缺證界限沿用預註冊 strata weights，完整保留所有 assignment。bootstrap 以獨立群重抽；完整配對以整對重抽，不完整 pair 照常留在 ITT 群。只有群數及檢力足夠、主要差異 95% 區間下界大於零、點估計達 minimum_effect、最壞缺證界限仍大於零且所有獨立護欄通過，才回報 improved；否則為 undetermined。污染或安全事件為 stop。

## 重播

```sh
python3 custom-skills/hippo-memory-kpi/scripts/compare_adoption.py frozen-trial.json > comparison.json
python3 -m pytest tests/test_adoption_comparison.py tests/test_usage_funnel.py -q
```

正式登記應在開跑前鎖定最小實用差、歷史變異、stratum weights、群組結構模擬的 80% power 群數、結束時間、版本、固定條件、成本與安全門檻。比較器不會由結果倒推檢力，不會把 7 天與 30 天聯集當獨立試驗。尚無授權 snapshot、獨立觀測稽核或實際工作驗收時，現場結論維持未定；不宣稱 host 送達、模型改善或擴大注入。

### 產生並重播完整合成 fixture

以下直接使用測試內的 fixture builder；它包含 64 個指派任務、事件、盲審、凍結 assignment manifest、完整預註冊與工程證據鏈，並透過正式 CLI 輸出 JSON：

```sh
python3 -c 'import json,runpy; d=runpy.run_path("tests/test_adoption_comparison.py")["base"](); open("/tmp/hippo-trial.json","w").write(json.dumps(d))'
python3 custom-skills/hippo-memory-kpi/scripts/compare_adoption.py /tmp/hippo-trial.json > /tmp/hippo-comparison.json
```

此完整資料會得到未定（control/treatment strict 相同）；測試 `test_adoption_endpoint_can_support_a_real_positive_trial` 對同一 fixture 移除 control 事件後，以不變的 assignment 分母走出正向路徑。另以 `_engineering_fixture` 轉成 control/treatment 並登記 `primary="presentation"`，展示共用候選呈現的獨立盲評路徑；三種路徑都透過真實 CLI 驗證。這些資料只用於工具驗證，不是現場證據。
