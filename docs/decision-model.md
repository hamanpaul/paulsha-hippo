# Decision model：短清單排序

設定 decision model 後，每次提問的短清單由模型排序。BM25 是 fallback：沒設定、不能送出、逾時或失敗時，結果與沒有 decision model 時相同。

## 設定

設定檔是 `~/.config/paulsha-hippo/decision-model.env`，權限必須是 0600，否則不採用。範例檔隨套件安裝：

```bash
SAMPLE=$(python3 -c 'import paulsha_hippo, pathlib; print(pathlib.Path(paulsha_hippo.__file__).parent / "config-samples/decision-model.sample.env")')
install -m 600 "$SAMPLE" ~/.config/paulsha-hippo/decision-model.env
```

pipx 安裝時，請用該 venv 的 `python`。

| 鍵 | 說明 |
|---|---|
| `HIPPO_DECISION_MODEL_URL` | 端點，必填。須為 https，本機位址可用 http |
| `HIPPO_DECISION_MODEL` | 模型名稱，必填。`off` 代表停用 |
| `HIPPO_DECISION_MODEL_TOKEN` | 以 `Authorization: Bearer` 送出，必填 |
| `HIPPO_DECISION_MODEL_PROJECTS` | 允許送出的專案，逗號分隔，`*` 代表全部。未設定時不送出 |
| `HIPPO_DECISION_MODEL_DENY_TERMS` | 選填，私有字詞清單路徑。有設定但讀不到時不送出 |
| `HIPPO_DECISION_MODEL_TIMEOUT_SECONDS` | 選填，預設 2，上限 8（prompt hook 的時限是 10 秒） |

同名的環境變數優先於檔案，設為空字串也算覆寫。`hippo doctor` 會顯示目前的模型、主機與允許專案，或沒有使用的原因，不顯示 token。

task-memory 的重排也使用這份端點、模型與 token；設定無效時它同樣回退，不會改用 `TYPESAFE_API_KEY`。它的專案範圍、字詞清單與開關仍依 [task-memory-provider](task-memory-provider.md)。

## 更換模型

改 URL、模型名稱與 token 即可。服務必須接受與 System One 相同的格式：

- 請求：`{"model", "state": {"query_excerpt", "candidate_passage"}, "questions": {"relevant": …}}`，每則候選一個請求。
- 回應：`{"answers": {"relevant": {"noul": 0 到 1 的分數}}}`。

格式不同的服務會回退到 BM25，收據的原因是 `invalid_output` 或 `transport`。換模型後請先看幾筆收據再判斷效果。

## 送出的內容

- 送出：遮蔽後的提問（最多 4,000 字元），以及最多 12 則候選筆記的標題與前 800 字元。
- 不送出：命中憑證、私有 IP、email、個人目錄路徑（`/home`、`/Users`、`/root`、`/mnt/<磁碟>`）或私有字詞的內容。提問命中時整次不送；筆記命中時只略過該則，並留在原名次。
- 候選不超過 3 則，或這個 session 已停止推薦時，不會連線。

## 收據

每次嘗試都會在 `runtime/ledger/decision_model.jsonl` 寫一筆：`status`（`applied`／`fallback`）、`reason`、重排前後的前三名、分數、token 數與耗時。不含提問、筆記內文或 token。

常見原因：`out-of-scope`、`blocked`、`notes-blocked`、`notes-unreadable`、`deny-terms-unreadable`、`timeout`、`transport`、`invalid_output`。

啟用時，push shadow 量到的處理時間會包含模型等待時間，可能超過它的時間上限而不記錄。
