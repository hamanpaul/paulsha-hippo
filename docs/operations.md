# 維運

以下指令的 `<root>` 是記憶庫位置，預設 `~/.agents/memory`。

## 健檢

- `hippo doctor`：檢查路徑、hooks、服務、蒸餾 backend、dream 程序與 lock。只報告，不會自動結束程序。
- `hippo doctor --probe-live`：實際呼叫一次蒸餾 backend，可能產生費用。
- `hippo doctor --fix-backend`：把設定檔裡的裸命令改寫成絕對路徑，寫入前先備份。
- `hippo dream status --memory-root <root>`：最近一輪 dream 的結果與待處理數量。

## dream 沒有執行

- **開機後沒有自動啟動（WSL 常見）**：執行 `loginctl enable-linger $USER`。
- **沒有 systemd**：用 `hippo dream supervise` 在前景執行；`--once` 只跑一輪。
- **`skipped: dream lock held by another process`**：已有另一個 dream 在執行，同一時間只允許一個，這輪略過。
- **`skipped: system busy`**：系統負載超過門檻，下一輪再試。

## 蒸餾失敗

backend 無法使用或重試次數用完時，session 會停在 `parked`，證據在 `<root>/runtime/queue/_failed/`。修復原因後重新排入：

```bash
hippo requeue <session-key> --memory-root <root>
hippo requeue --all-parked --memory-root <root>
```

同一個 session 只有部分筆記的標題修正後仍然空泛時，只有那幾則不發布。明細在 processing ledger 該 session 的 `dropped_findings`，最近一輪的數量在 `hippo dream status` 的 `last_run.passes.atomize.title_dropped`。

## 遮蔽規則

自訂規則放在 `~/.config/paulshaclaw/policy.override.yaml`，匯入與讀取共用同一份：

| 欄位 | 用途 |
|---|---|
| `append_regex_rules` | 新增規則 |
| `disable_rules` | 停用內建規則 |
| `disable_rules_for_session` | 只對某個 session 停用；鍵為 `<tool>:<session_id>` |

修改後從下一個 session 起生效。可先確認結果，輸出的 `override_path` 是實際載入的檔案；這個指令需要另外安裝 [gitleaks](https://github.com/gitleaks/gitleaks)，最低版本 v8.3.0（更早的版本沒有命中時不寫報告，會被判定為檢查失敗）。匯入時不使用 gitleaks，只有 gitleaks 標出的內容實際上不會遮蔽：

```bash
hippo dry-run-policy <session-id> --payload-file <檔案>
```

- **規則寫錯或檔案損壞**：importer 不會寫入 inbox，payload 留在 `<root>/runtime/queue/`，錯誤記在 `<root>/log/hooks.log`。修好後不會自動重試，要逐一重跑：

  ```bash
  python -m paulsha_hippo.importer.cli ingest --queue-item <檔案> --memory-root <root>
  ```

- **路徑或專案名稱命中規則**：session 只保留已登錄的專案名稱；未登錄，或專案名稱與 git remote 本身命中規則時，記為 `_unknown`。
- **不會遮蔽的地方**：`<root>/archive/queue/` 的原始 payload 和 project registry。

## 成效統計

- `hippo usage funnel --memory-root <root>`：以 session 為單位的推薦 → 讀取 → 採用。
- `custom-skills/hippo-memory-kpi/`：7／30 天的唯讀稽核，另含 session 到筆記的轉換與 follow-up 數量。它不呼叫 `hippo recall`，不會影響統計的分母。

## 清理

- `hippo archive gc --memory-root <root>`：回收已寫成筆記且滿 365 天的封存副本，預設只列出，加 `--apply` 才刪除。保留規則見[記憶庫佈局](storage-layout.md)。
- `hippo locks cleanup-legacy --memory-root <root>`：清除舊版留下的 per-session lock，預設只列出。只在沒有 dream 或 importer 執行時使用。
- `hippo recovery plan`：匯入中斷時的分批修復，參數見 `--help`。
