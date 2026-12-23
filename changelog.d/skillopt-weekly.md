---
type: change
---
- `hippo skillopt run` 以前會對 inbox 全部 fragment 逐筆呼叫外部模型（實測約 8.5 萬筆，等於十多萬次）。現在每輪依 ISO 週抽樣，新增設定 `val_sample`（12）、`train_sample`（8）、`reference_sample`（3），單次失敗重試一次。
- 新增 `min_gain`（0.05）：平均分數進步超過此幅度才改寫 skill，避免評分波動造成漂移。
- 改寫結果存到 `~/.config/paulsha-hippo/skills/`，不再寫進套件目錄；出貨版 skill 更新時改寫版自動失效。
- 新增 `hippo install service --skillopt-weekly`：安裝並啟用每週日 04:30 的 timer，預設不安裝。執行失敗時 `skillopt run` 回傳 1，並列出失敗階段與例外型別。
