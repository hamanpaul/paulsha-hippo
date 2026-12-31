---
name: hippo-decision-model
description: Use when configuring, enabling, disabling, switching, or troubleshooting the decision model that ranks Hippo's per-prompt memory shortlist — decision-model.env, HIPPO_DECISION_MODEL_* keys, model or token changes, or a shortlist that keeps falling back to BM25.
compatibility: Requires paulsha-hippo 1.0.2 or later.
---

# Hippo Decision Model

decision model 是短清單的主要排序；BM25 是 fallback，只在沒設定或用不了時使用。

## 規則

- 模型、端點與 token 只寫在 `~/.config/paulsha-hippo/decision-model.env`（權限 0600）。不要寫進 repo、`config.yaml`、issue、commit 或對話。
- 不要印出 token。確認有沒有設定時用 `hippo doctor`，不要 `cat` 這個檔案。
- 啟用後，提問與候選筆記會送到該服務。`HIPPO_DECISION_MODEL_PROJECTS` 要列哪些專案由使用者決定，不要自行改成 `*`。

## 設定

1. 從套件內的 `config-samples/decision-model.sample.env` 複製到上述路徑，並 `chmod 600`。
2. 必填 `HIPPO_DECISION_MODEL_URL`、`HIPPO_DECISION_MODEL`、`HIPPO_DECISION_MODEL_TOKEN`，再填 `HIPPO_DECISION_MODEL_PROJECTS`。請使用者自己填 token。
3. 執行 `hippo doctor`，確認 `decision model` 那一行顯示預期的模型與專案。

下一次提問就會生效，不必重啟。停用：設 `HIPPO_DECISION_MODEL=off`。

## 換模型

改 URL、模型名稱與 token。服務必須相容 System One 的請求與回應格式，見 repo 的 `docs/decision-model.md`；不相容時會自動回退。

## 排查

看 `<memory_root>/runtime/ledger/decision_model.jsonl` 最後幾筆的 `status` 與 `reason`：

| 現象 | 處理 |
|---|---|
| 沒有收據 | `hippo doctor` 會寫原因；候選不超過 3 則時本來就不呼叫 |
| `env-file-permissions` | `chmod 600` |
| `out-of-scope` | 專案不在允許清單，問使用者要不要加 |
| `blocked`、`notes-blocked` | 命中憑證、個人目錄路徑、私有 IP、email 或私有字詞；不要為了送出而放寬規則 |
| `deny-terms-unreadable` | 私有字詞清單的路徑讀不到，或檔案是空的 |
| `notes-unreadable` | 筆記檔讀不到；檢查索引路徑是否屬於目前的 `memory_root`（`hippo index verify`） |
| `timeout` | 看 `wall_ms`，必要時調高 `HIPPO_DECISION_MODEL_TIMEOUT_SECONDS`（上限 8） |
| `transport`、`invalid_output` | 檢查端點、token 是否有效，以及回應格式 |

`status: applied` 只代表排序有套用，不代表筆記被採用；採用率用 `hippo-memory-kpi` skill 量。
